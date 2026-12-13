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

type memberAdmitReply struct {
	V         int    `json:"v"`
	Op        string `json:"op"`
	RequestID string `json:"requestId"`
	Code      string `json:"code"`
}

type memberAdmitOutcome struct {
	err error
}

type memberAdmitBroker struct {
	mu       sync.Mutex
	nextID   uint64
	pending  map[string]chan memberAdmitOutcome
	writer   *proto.Writer
	closed   chan struct{}
	isClosed bool
}

func newMemberAdmitBroker(writer *proto.Writer) *memberAdmitBroker {
	return &memberAdmitBroker{
		pending: make(map[string]chan memberAdmitOutcome),
		writer:  writer,
		closed:  make(chan struct{}),
	}
}

func (b *memberAdmitBroker) close() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.isClosed {
		b.isClosed = true
		close(b.closed)
	}
}

func (b *memberAdmitBroker) admit(ctx context.Context, params membership.MemberAdmitParams) error {
	b.mu.Lock()
	if b.isClosed {
		b.mu.Unlock()
		return &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
	}
	if len(b.pending) >= 16 {
		b.mu.Unlock()
		return &membership.Error{Value: "MEMBERSHIP_LIMIT_EXCEEDED"}
	}
	b.nextID++
	id := "admit-" + strconv.FormatUint(b.nextID, 10)
	result := make(chan memberAdmitOutcome, 1)
	b.pending[id] = result
	b.mu.Unlock()
	defer func() {
		b.mu.Lock()
		delete(b.pending, id)
		b.mu.Unlock()
	}()
	data, _ := json.Marshal(params)
	if err := b.writer.Write(proto.Event{V: proto.Version, Event: "org-member-admit", RequestID: id, Data: data}); err != nil {
		return &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
	}
	select {
	case outcome := <-result:
		return outcome.err
	case <-b.closed:
		return &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
	case <-ctx.Done():
		return &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
	}
}

func (b *memberAdmitBroker) consume(line []byte) bool {
	var header struct {
		Op        string `json:"op"`
		RequestID string `json:"requestId"`
	}
	if json.Unmarshal(line, &header) != nil || header.Op != "org-member-admitted" {
		return false
	}
	var reply memberAdmitReply
	outcome := memberAdmitOutcome{err: &membership.Error{Value: "AUTHORITY_UNREACHABLE"}}
	targetID := header.RequestID
	if membership.DecodeFields(line, &reply) == nil && reply.V == proto.Version && membership.ID(reply.RequestID, 128) {
		targetID = reply.RequestID
		if reply.Code == "" {
			outcome.err = nil
		} else if membership.ValidErrorCode(reply.Code) {
			outcome.err = &membership.Error{Value: reply.Code}
		}
	}
	if targetID == "" {
		return true
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if pending := b.pending[targetID]; pending != nil {
		delete(b.pending, targetID)
		pending <- outcome
	}
	return true
}
