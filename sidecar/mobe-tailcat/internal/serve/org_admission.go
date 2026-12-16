package serve

import (
	"context"
	"encoding/json"
	"strconv"
	"strings"
	"sync"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/engine"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
)

type admissionDescriptionReply struct {
	V           int              `json:"v"`
	Op          string           `json:"op"`
	RequestID   string           `json:"requestId"`
	Description *json.RawMessage `json:"description"`
}

type admissionDescriptionBroker struct {
	mu      sync.Mutex
	nextID  uint64
	pending map[string]chan json.RawMessage
	writer  *proto.Writer
	workers sync.WaitGroup
	reads   chan struct{}
	ctx     context.Context
	cancel  context.CancelFunc
}

func (b *admissionDescriptionBroker) dispatchRoster(ctx context.Context, eng *engine.Engine, command proto.Command) bool {
	if command.Op != "dm-roster" {
		return false
	}
	if b.reads == nil {
		b.ctx, b.cancel = context.WithCancel(ctx)
		b.reads = make(chan struct{}, 16)
	}
	select {
	case b.reads <- struct{}{}:
		b.workers.Add(1)
		go func() {
			defer b.workers.Done()
			defer func() { <-b.reads }()
			_ = handle(b.ctx, eng, command, b.writer)
		}()
	default:
		_ = b.writer.Write(proto.Event{V: proto.Version, Event: "error", RequestID: command.RequestID,
			Op: command.Op, Code: "MEMBERSHIP_LIMIT_EXCEEDED", Message: "Membership operation failed."})
	}
	return true
}

func (b *admissionDescriptionBroker) stop() {
	if b.cancel != nil {
		b.cancel()
		b.workers.Wait()
	}
}

func (b *admissionDescriptionBroker) read(ctx context.Context, params membership.AdmissionRead, sender membership.Sender) (json.RawMessage, error) {
	b.mu.Lock()
	if len(b.pending) >= 16 {
		b.mu.Unlock()
		return nil, &membership.Error{Value: "MEMBERSHIP_LIMIT_EXCEEDED"}
	}
	b.nextID++
	id := strconv.FormatUint(b.nextID, 10)
	event := "org-admission-read"
	if params.Query != nil {
		event, id = "dm-roster-read", "dm-"+id
	}
	result := make(chan json.RawMessage, 1)
	b.pending[id] = result
	b.mu.Unlock()
	defer func() {
		b.mu.Lock()
		delete(b.pending, id)
		b.mu.Unlock()
	}()
	var data []byte
	if params.Query == nil {
		data, _ = json.Marshal(struct {
			membership.AdmissionFetchParams
			Requester string `json:"requester"`
		}{params.AdmissionFetchParams, sender.Owner})
	} else {
		data, _ = json.Marshal(struct {
			membership.AdmissionFetchParams
			Requester string                    `json:"requesterDeviceId"`
			Query     *membership.DMRosterQuery `json:"query"`
		}{params.AdmissionFetchParams, sender.DeviceID, params.Query})
	}
	if len(data) > membership.MaxFrame-1024 {
		return nil, &membership.Error{Value: "MEMBERSHIP_LIMIT_EXCEEDED"}
	}
	err := b.writer.Write(proto.Event{V: proto.Version, Event: event, RequestID: id, Data: data})
	if err == nil {
		select {
		case raw := <-result:
			if len(raw) != 0 && raw[0] == '{' {
				return raw, nil
			}
		case <-ctx.Done():
		}
	}
	return nil, &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
}

func (b *admissionDescriptionBroker) consume(line []byte) bool {
	var header struct {
		Op string `json:"op"`
	}
	if json.Unmarshal(line, &header) != nil || (header.Op != "org-admission-description" && header.Op != "dm-roster-description") {
		return false
	}
	var reply admissionDescriptionReply
	if membership.DecodeFields(line, &reply) != nil || reply.V != proto.Version ||
		(reply.Op == "dm-roster-description") != strings.HasPrefix(reply.RequestID, "dm-") {
		return true
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if pending := b.pending[reply.RequestID]; pending != nil {
		delete(b.pending, reply.RequestID)
		var raw json.RawMessage
		if reply.Description != nil {
			raw = *reply.Description
		}
		pending <- raw
	}
	return true
}
