// The stdio operations of the local daemon and the frames between two devices.
//
// A frame between devices is one line of JSON. The first frame has the shape of every
// other control request but version 3, so a sidecar without this exchange answers it
// with its own version 2 and PEER_UPGRADE_REQUIRED. That version decides that a peer
// cannot answer; no other reply does.
//
// The names of the operations are literals where they are sent and compared, so that
// scripts/ci/check_orgfs_layering.py sees which network actions this package has.
//
// Lists go in pages that fit one frame. next is the device of the last row when more
// rows follow, as in invite-decisions. A page leaves room for a full chain of changes. It
// always holds at least one row, and the largest row fits. A row larger than that is
// invalid and never in a list.
package rosterexchange

import (
	"bufio"
	"encoding/json"
	"errors"
	"io"
	"net"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

const (
	Version       = 3
	legacyVersion = 2

	challengeEvent = "roster-challenge"
	digestEvent    = "roster-digest"
	removedEvent   = "roster-removed"
	pageEvent      = "roster-page"
	acceptedEvent  = "roster-accepted"
	errorEvent     = "error"

	frameLimit = 1 << 20
	pageLimit  = frameLimit - 128<<10
)

type PutParams struct {
	TailnetID string `json:"tailnetId"`
	Rows      []Row  `json:"rows"`
	Signer    string `json:"signer,omitempty"`
	Changes   []Row  `json:"changes,omitempty"`
}

type Refusal struct {
	Index  int    `json:"index"`
	Reason string `json:"reason"`
}

type PutResult struct {
	TailnetID string    `json:"tailnetId"`
	Digest    string    `json:"digest"`
	Refused   []Refusal `json:"refused"`
}

type GetParams struct {
	TailnetID string `json:"tailnetId"`
	After     string `json:"after,omitempty"`
}

type GetResult struct {
	TailnetID string  `json:"tailnetId"`
	Signer    *string `json:"signer"`
	Offered   *string `json:"offered"`
	Digest    string  `json:"digest"`
	Rows      []Row   `json:"rows"`
	Next      string  `json:"next"`
}

func ValidResult(op string, data []byte) bool {
	if op == "signed-roster-put" {
		return strictjson.Exact(data, &PutResult{}) == nil
	}
	return strictjson.Exact(data, &GetResult{}) == nil
}

var reasons = map[error]string{
	signedroster.ErrInvalid: "invalid", signedroster.ErrOrg: "org",
	signedroster.ErrSigner: "signer", signedroster.ErrSignature: "signature",
}

func (x *Exchange) Local(op string, params []byte) (json.RawMessage, error) {
	if op == "signed-roster-get" {
		return x.read(params)
	}
	var p PutParams
	if strictjson.Exact(params, &p) != nil {
		return nil, errRequest
	}
	org, open := x.host.Org(p.TailnetID)
	if !open {
		return nil, errOrg
	}
	refused, err := x.submit(p, org)
	if err != nil {
		return nil, err
	}
	l, _ := x.store.get(p.TailnetID)
	out := PutResult{TailnetID: p.TailnetID, Digest: l.digest(), Refused: []Refusal{}}
	for i, err := range refused {
		if err != nil {
			out.Refused = append(out.Refused, Refusal{i, reasons[err]})
		}
	}
	return json.Marshal(out)
}

func (x *Exchange) read(params []byte) (json.RawMessage, error) {
	var p GetParams
	if strictjson.Exact(params, &p) != nil {
		return nil, errRequest
	}
	if x.Damaged() {
		return nil, errStore
	}
	if _, open := x.host.Org(p.TailnetID); !open {
		return nil, errOrg
	}
	l, _ := x.store.get(p.TailnetID)
	rows := fill(l.entries(), p.After, nil)
	return json.Marshal(GetResult{p.TailnetID, optional(l.signer), optional(l.offered), l.digest(), rows.Rows, rows.Next})
}

type page struct {
	Rows      []Row             `json:"rows"`
	Addresses map[string]string `json:"addresses"`
	Next      string            `json:"next"`
}

type pushed struct {
	Rows      []Row             `json:"rows"`
	Addresses map[string]string `json:"addresses"`
	Next      string            `json:"next"`
	Changes   []Row             `json:"changes"`
}

type entry struct {
	device string
	active bool
	row    Row
}

func (l list) entries() []entry {
	out := []entry{}
	for _, s := range l.rows.Rows() {
		f, _ := signedroster.Decode(s.Raw)
		out = append(out, entry{f.Device, f.State == signedroster.StateActive, Row(s)})
	}
	return out
}

func fill(entries []entry, after string, addresses map[string]string) page {
	out := page{Rows: []Row{}, Addresses: map[string]string{}}
	size, last := 0, ""
	for _, e := range entries {
		if e.device <= after {
			continue
		}
		address := ""
		if e.active {
			address = addresses[e.device]
		}
		cost, _ := json.Marshal([]any{e.row, e.device, address})
		if len(out.Rows) > 0 && size+len(cost) > pageLimit {
			out.Next = last
			break
		}
		size, last = size+len(cost), e.device
		out.Rows = append(out.Rows, e.row)
		if address != "" {
			out.Addresses[e.device] = address
		}
	}
	return out
}

type request struct {
	V         int             `json:"v"`
	Op        string          `json:"op"`
	RequestID string          `json:"requestId"`
	Params    json.RawMessage `json:"params"`
}

type reply struct {
	V         int             `json:"v"`
	Event     string          `json:"event"`
	RequestID string          `json:"requestId"`
	Op        string          `json:"op"`
	Data      json.RawMessage `json:"data,omitempty"`
	Code      string          `json:"code,omitempty"`
	Message   string          `json:"message,omitempty"`
}

type hello struct {
	TailnetID string `json:"tailnetId"`
	DeviceID  string `json:"deviceId"`
	Row       *Row   `json:"row,omitempty"`
}

type challenge struct {
	Nonce []byte `json:"nonce"`
}

type proof struct {
	Answer []byte `json:"answer"`
}

type pull struct {
	After string `json:"after"`
}

type digest struct {
	Digest  string  `json:"digest"`
	Signer  *string `json:"signer"`
	Changes []Row   `json:"changes"`
}

type removed struct {
	Row Row `json:"row"`
}

type link struct {
	conn   net.Conn
	reader *bufio.Reader
	id     string
}

func newLink(conn net.Conn, id string) *link {
	return &link{conn, bufio.NewReader(conn), id}
}

func (l *link) read(v any) error {
	var line []byte
	for {
		part, err := l.reader.ReadSlice('\n')
		line = append(line, part...)
		if len(line) > frameLimit {
			return errRequest
		}
		if err == nil {
			return strictjson.Exact(line, v)
		}
		if !errors.Is(err, bufio.ErrBufferFull) {
			return io.ErrUnexpectedEOF
		}
	}
}

func (l *link) ask(r request, params any) error {
	data, err := json.Marshal(params)
	if err != nil {
		return err
	}
	r.V, r.RequestID, r.Params = Version, l.id, data
	return json.NewEncoder(l.conn).Encode(r)
}

func (r request) holds(id string, params any) bool {
	return r.V == Version && r.RequestID == id && strictjson.Exact(r.Params, params) == nil
}

func (l *link) tell(event string, data any) error {
	out := reply{V: Version, Event: event, RequestID: l.id, Op: "roster-exchange"}
	if data != nil {
		encoded, err := json.Marshal(data)
		if err != nil {
			return err
		}
		out.Data = encoded
	}
	return json.NewEncoder(l.conn).Encode(out)
}

func (l *link) refuse() {
	_ = json.NewEncoder(l.conn).Encode(reply{V: Version, Event: errorEvent, RequestID: l.id, Op: "roster-exchange", Code: string(errRefused)})
}

func (l *link) answer() (reply, error) {
	var r reply
	if err := l.read(&r); err != nil {
		return r, err
	}
	if r.RequestID != l.id || r.Op != "roster-exchange" {
		return r, errRequest
	}
	return r, nil
}

func (r reply) is(event string, data any) error {
	if r.V != Version || r.Event != event || strictjson.Exact(r.Data, data) != nil {
		return errRequest
	}
	return nil
}
