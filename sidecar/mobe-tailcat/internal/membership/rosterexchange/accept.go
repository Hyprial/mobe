// The accepting side. Serve handles one control connection whose first frame it was
// given. The caller sets the deadline of the connection.
//
// The accepting device always sends a challenge and refuses only after the answer. A
// refusal before the challenge would tell a stranger which devices are in the list.
// Every refusal is the same frame. The only other outcome for a device that is not
// active is its own removal row, after it proved the connection.
//
// The nonce is a local variable of one connection, so it serves one answer. Every value
// of the proof is this device's own: the connecting side comes from the row it keeps, or
// from the submitted row when that one wins by the merge rules (a row of another device
// changes nothing, because only the row of the claimed device is read); the connection key
// comes from the transport. The row is read again after the answer, because the list may
// have changed in between.
//
// recognizes is checked again before every page, so a device that is removed in the
// middle of an exchange gets nothing more.
package rosterexchange

import (
	"crypto/rand"
	"net"
	"slices"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/connproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

const nonceLife = 10 * time.Second

func Handles(frame []byte) bool {
	var r request
	return strictjson.Exact(frame, &r) == nil && r.V == Version
}

func (x *Exchange) Serve(conn net.Conn, frame []byte, peer string, deadline time.Time) {
	var r request
	var h hello
	_ = strictjson.Exact(frame, &r)
	if !validID(r.RequestID, 128) {
		return
	}
	l := newLink(conn, r.RequestID)
	if r.Op != "roster-exchange" || !r.holds(r.RequestID, &h) {
		l.refuse()
		return
	}
	var nonce [32]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		return
	}
	before, _ := x.store.get(h.TailnetID)
	row, known := before.claim(h)
	expires := time.Now().Add(nonceLife)
	if l.tell(challengeEvent, challenge{nonce[:]}) != nil || conn.SetReadDeadline(expires) != nil {
		return
	}
	var p proof
	r = request{}
	err := l.read(&r)
	org, open := x.host.Org(h.TailnetID)
	if err != nil || r.Op != "roster-proof" || !r.holds(l.id, &p) || !open || !known || len(p.Answer) != len(nonce) || !time.Now().Before(expires) ||
		!connproof.Verify(org.Server, connectionFrom(org, row, nonce, peer), [32]byte(p.Answer)) {
		l.refuse()
		return
	}
	if row.Fields().State != signedroster.StateActive {
		_ = l.tell(removedEvent, removed{rowOf(row)})
		return
	}
	if owner := org.Keys[peer]; owner != "" && owner != h.DeviceID {
		l.refuse()
		return
	}
	if x.apply(org.ID, func(l *list) error { return l.prove(h, row, peer) }) != nil {
		l.refuse()
		return
	}
	x.nudge(org.ID, h.DeviceID)
	if conn.SetReadDeadline(deadline) == nil {
		x.share(l, h, peer)
	}
}

func (l list) claim(h hello) (signedroster.Row, bool) {
	if h.Row != nil {
		f, err := signedroster.Decode(h.Row.Raw)
		if err == nil && f.State == signedroster.StateActive {
			l.merge([]Row{*h.Row})
		}
	}
	return l.rows.Row(h.DeviceID)
}

func connectionFrom(org Org, row signedroster.Row, nonce [32]byte, peer string) connproof.Exchange {
	f := row.Fields()
	e := connproof.Exchange{
		Nonce: nonce, Org: org.ID, ConnectingDevice: f.Device,
		AcceptingDevice: org.Self.Device, AcceptingMaster: org.Self.MasterPublic, AcceptingServer: org.Self.ServerPublic,
		ConnectionPublic: peer,
	}
	if f.MasterPublic != nil {
		e.ConnectingMaster, e.ConnectingServer = *f.MasterPublic, *f.ServerPublic
	}
	return e
}

func (l *list) prove(h hello, checked signedroster.Row, peer string) error {
	row, known := l.claim(h)
	if !known || !rowOf(row).equal(rowOf(checked)) {
		return errRefused
	}
	for device, p := range l.proven {
		if p.ConnectionPublic == peer && device != h.DeviceID {
			return errRefused
		}
	}
	l.merge([]Row{rowOf(row)})
	f := row.Fields()
	l.proven[f.Device] = proven{f.Device, f.Join, *f.MasterPublic, *f.ServerPublic, peer}
	return nil
}

func (x *Exchange) share(l *link, h hello, peer string) {
	for first := true; ; first = false {
		var r request
		if !first && l.read(&r) != nil {
			return
		}
		current, _ := x.store.get(h.TailnetID)
		org, open := x.host.Org(h.TailnetID)
		if !open || !current.recognizes(h.DeviceID, peer) {
			l.refuse()
			return
		}
		if first {
			if l.tell(digestEvent, digest{current.digest(), org.word(current), slices.Concat([]Row{}, current.changes)}) != nil {
				return
			}
			continue
		}
		if x.serve(l, r, org, current) != nil {
			l.refuse()
			return
		}
	}
}

func (x *Exchange) serve(l *link, r request, org Org, current list) error {
	switch r.Op {
	case "roster-pull":
		var from pull
		if !r.holds(l.id, &from) {
			return errRequest
		}
		return l.tell(pageEvent, fill(current.entries(), from.After, org.addresses()))
	case "roster-push":
		var given pushed
		if !r.holds(l.id, &given) {
			return errRequest
		}
		if err := x.learn(org.ID, given.Changes, given.Rows); err != nil {
			return err
		}
		return l.tell(acceptedEvent, struct{}{})
	}
	return errRequest
}
