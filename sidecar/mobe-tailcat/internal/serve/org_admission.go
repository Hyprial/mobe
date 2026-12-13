package serve

import (
	"context"
	"encoding/json"
	"strconv"
	"sync"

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
}

func (b *admissionDescriptionBroker) read(ctx context.Context, params membership.AdmissionFetchParams, sender membership.Sender) (json.RawMessage, error) {
	b.mu.Lock()
	if len(b.pending) >= 16 {
		b.mu.Unlock()
		return nil, &membership.Error{Value: "MEMBERSHIP_LIMIT_EXCEEDED"}
	}
	b.nextID++
	id := strconv.FormatUint(b.nextID, 10)
	result := make(chan json.RawMessage, 1)
	b.pending[id] = result
	b.mu.Unlock()
	defer func() {
		b.mu.Lock()
		delete(b.pending, id)
		b.mu.Unlock()
	}()
	data, _ := json.Marshal(struct {
		membership.AdmissionFetchParams
		Requester string `json:"requester"`
	}{params, sender.Owner})
	err := b.writer.Write(proto.Event{V: proto.Version, Event: "org-admission-read", RequestID: id, Data: data})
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
	if json.Unmarshal(line, &header) != nil || header.Op != "org-admission-description" {
		return false
	}
	var reply admissionDescriptionReply
	if membership.DecodeFields(line, &reply) != nil || reply.V != proto.Version {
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
