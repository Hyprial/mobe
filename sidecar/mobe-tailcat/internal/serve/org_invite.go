package serve

import (
	"context"
	"encoding/json"
	"strconv"
	"sync"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
)

const orgInviteEvent = "org-invite-redeem"
const orgInviteReplyOp = "org-invite-redeem-result"

type orgInviteReply struct {
	V         int              `json:"v"`
	Op        string           `json:"op"`
	RequestID string           `json:"requestId"`
	Result    *json.RawMessage `json:"result"`
}

type orgInviteBroker struct {
	ctx     context.Context
	writer  *proto.Writer
	mu      sync.Mutex
	nextID  uint64
	pending map[string]chan *json.RawMessage
}

func (b *orgInviteBroker) request(ctx context.Context, call membership.OrgInviteCallback) (membership.OrgInviteCallbackResult, error) {
	var response membership.OrgInviteCallbackResult
	if ctx.Err() != nil || b.ctx.Err() != nil {
		return response, &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
	}
	b.mu.Lock()
	if len(b.pending) >= 16 {
		b.mu.Unlock()
		return response, &membership.Error{Value: "MEMBERSHIP_LIMIT_EXCEEDED"}
	}
	b.nextID++
	id := "uid-" + strconv.FormatUint(b.nextID, 10)
	result := make(chan *json.RawMessage, 1)
	b.pending[id] = result
	b.mu.Unlock()
	defer func() {
		b.mu.Lock()
		delete(b.pending, id)
		b.mu.Unlock()
	}()
	data, err := json.Marshal(call)
	if err != nil || len(data) > membership.MaxFrame-256 || b.writer.Write(proto.Event{V: proto.Version, Event: orgInviteEvent, RequestID: id, Data: data}) != nil {
		return response, &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
	}
	select {
	case raw := <-result:
		if raw != nil {
			switch call.Phase {
			case "authorize":
				if membership.DecodeFields(*raw, &response.Subject) == nil {
					return response, nil
				}
			case "commit":
				var committed struct {
					Committed bool `json:"committed"`
				}
				if membership.DecodeFields(*raw, &committed) == nil && committed.Committed {
					response.Committed = true
					return response, nil
				}
			}
		}
	case <-ctx.Done():
	case <-b.ctx.Done():
	}
	return membership.OrgInviteCallbackResult{}, &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
}

func (b *orgInviteBroker) consume(line []byte) bool {
	var header struct {
		Op string `json:"op"`
	}
	if json.Unmarshal(line, &header) != nil || header.Op != orgInviteReplyOp {
		return false
	}
	var reply orgInviteReply
	if membership.DecodeFields(line, &reply) != nil || reply.V != proto.Version {
		return true
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if pending := b.pending[reply.RequestID]; pending != nil {
		delete(b.pending, reply.RequestID)
		pending <- reply.Result
	}
	return true
}
