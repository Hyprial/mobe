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
// invalid and never in a list. One connection carries at most mostFrames frames and
// mostBytes bytes, both ways together and with the first frame. That is more than twice a
// list of 1024 rows of the largest size.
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
	voidLimit  = 16 << 10
	mostFrames = 512
	mostBytes  = 256 << 20
)

type PutParams struct {
	TailnetID string `json:"tailnetId"`
	Rows      []Row  `json:"rows"`
	Signer    string `json:"signer,omitempty"`
	Changes   []Row  `json:"changes,omitempty"`
	First     bool   `json:"first,omitempty"`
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

type Held struct {
	Device   string `json:"deviceId"`
	SignedBy string `json:"signedBy"`
}

type GetResult struct {
	TailnetID string   `json:"tailnetId"`
	Signer    *string  `json:"signer"`
	Offered   *string  `json:"offered"`
	Digest    string   `json:"digest"`
	Rows      []Row    `json:"rows"`
	Next      string   `json:"next"`
	Source    string   `json:"source,omitempty"`
	Changes   []Row    `json:"changes,omitempty"`
	Waiting   bool     `json:"waiting,omitempty"`
	Voided    []string `json:"voided,omitempty"`
	Held      []Held   `json:"held,omitempty"`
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
	if x.off {
		return nil, errOrg
	}
	if op == "signed-roster-get" {
		return x.read(params)
	}
	var p PutParams
	if strictjson.Exact(params, &p) != nil {
		return nil, errRequest
	}
	turn := x.store.turn()
	org, open := x.host.Org(p.TailnetID)
	if !open {
		return nil, errOrg
	}
	refused, err := x.submit(p, org, turn)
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
	_, known := x.store.get(p.TailnetID)
	l, damaged, _ := x.store.look(p.TailnetID)
	if damaged {
		return nil, errStore
	}
	org, open := x.host.Org(p.TailnetID)
	if !open {
		return nil, errOrg
	}
	if org.waits(l) {
		return nil, errStore
	}
	rows := fill(l.entries(), p.After, nil)
	out := GetResult{TailnetID: p.TailnetID, Signer: optional(l.signer), Offered: optional(l.offered), Digest: l.digest(), Rows: rows.Rows, Next: rows.Next}
	if l.self, l.managers = org.Self.Device, org.Managers; p.After == "" {
		out.Voided = devices(l.redo())
		for _, row := range l.reported[:len(devices(l.reported))] {
			f, _ := signedroster.Decode(row.Raw)
			out.Held = append(out.Held, Held{f.Device, l.signedBy(f.Signer)})
		}
		if len(org.Managers) > 1 {
			out.Source, out.Changes, out.Waiting = l.source, l.declared(), !known || x.untried(org, l)
		}
	}
	return json.Marshal(out)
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
	Held      []Row             `json:"held,omitempty"`
}

type entry struct {
	device string
	active bool
	row    Row
}

func (l list) entries() []entry { return entriesOf(l.rows.Rows()) }

func entriesOf(rows []signedroster.Signed) []entry {
	out := []entry{}
	for _, s := range rows {
		f, _ := signedroster.Decode(s.Raw)
		out = append(out, entry{f.Device, f.State == signedroster.StateActive, Row(s)})
	}
	return out
}

func devices(rows []Row) []string {
	out, size := []string{}, 0
	for _, row := range rows {
		f, _ := signedroster.Decode(row.Raw)
		text, _ := json.Marshal(f.Device)
		if size += len(text) + 1; size > voidLimit {
			break
		}
		out = append(out, f.Device)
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
	Source  string  `json:"source,omitempty"`
}

type removed struct {
	Row Row `json:"row"`
}

type link struct {
	conn   net.Conn
	reader *bufio.Reader
	id     string
	frames int
	bytes  int
}

func newLink(conn net.Conn, id string, first []byte) *link {
	l := &link{conn: conn, reader: bufio.NewReader(conn), id: id}
	if first != nil {
		l.frames, l.bytes = 1, len(first)+1
	}
	return l
}

func (l *link) count(size int) error {
	l.frames, l.bytes = l.frames+1, l.bytes+size
	if l.frames > mostFrames || l.bytes > mostBytes {
		return errRequest
	}
	return nil
}

func (l *link) send(frame any) error {
	line, err := json.Marshal(frame)
	if err != nil {
		return err
	}
	if err := l.count(len(line) + 1); err != nil {
		return err
	}
	_, err = l.conn.Write(append(line, '\n'))
	return err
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
			if err := l.count(len(line)); err != nil {
				return err
			}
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
	return l.send(r)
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
	return l.send(out)
}

func (l *link) refuse() {
	_ = l.send(reply{V: Version, Event: errorEvent, RequestID: l.id, Op: "roster-exchange", Code: string(errRefused)})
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
