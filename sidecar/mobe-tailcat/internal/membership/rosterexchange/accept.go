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
// have changed in between, and before the removal row is shown or a proof is recorded. A
// device without a row has no keys, so no answer fits it. An active row also has to agree
// with the membership store before the proof counts; see session.go.
//
// The rest of the connection is bound to this proof; see session.go.
//
// A device without a signing key takes the key of the digest when it has the last page, so
// the session is checked again right before that page is sent. The signing key can still be
// taken away between this check and the write. The peer then holds the earlier key, as it
// would if it had finished a moment before the change; nothing tells the two apart. It
// keeps the next key as offered until somebody confirms it.
//
// Known limits: a device without a list still answers version 3 with a challenge and then
// refuses; the work before a refusal is not the same for every device; and rows are
// verified and written while the store is locked, so admission waits for that.
package rosterexchange

import (
	"crypto/rand"
	"net"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/connproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

const nonceLife = 10 * time.Second

func (x *Exchange) Serve(conn net.Conn, frame []byte, peer string, deadline time.Time) bool {
	var r request
	if x.off || strictjson.Exact(frame, &r) != nil || r.V != Version {
		return false
	}
	if validID(r.RequestID, 128) {
		x.accept(newLink(conn, r.RequestID, frame), r, peer, deadline)
	}
	return true
}

func (x *Exchange) accept(l *link, r request, peer string, deadline time.Time) {
	var h hello
	if r.Op != "roster-exchange" || !r.holds(r.RequestID, &h) {
		l.refuse()
		return
	}
	var nonce [32]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		return
	}
	s := &session{org: h.TailnetID, conn: l.conn}
	before, _ := x.store.enter(s)
	defer x.store.leave(s)
	expires := time.Now().Add(nonceLife)
	if deadline.Before(expires) {
		expires = deadline
	}
	if l.tell(challengeEvent, challenge{nonce[:]}) != nil || l.conn.SetReadDeadline(expires) != nil {
		return
	}
	var p proof
	r = request{}
	err := l.read(&r)
	org, open := x.host.Org(h.TailnetID)
	before.managers = org.Managers
	row, _ := before.claim(h)
	if open && before.lost && h.DeviceID == org.Manager.Device {
		x.nudge(org.ID, h.DeviceID)
	}
	if err != nil || r.Op != "roster-proof" || !r.holds(l.id, &p) || !open || len(p.Answer) != len(nonce) || !time.Now().Before(expires) ||
		!connproof.Verify(org.Server, connectionFrom(org, row, nonce, peer), [32]byte(p.Answer)) {
		l.refuse()
		return
	}
	f := row.Fields()
	if f.State == signedroster.StateActive && org.bars(f.Device, *f.MasterPublic, *f.ServerPublic) {
		l.refuse()
		return
	}
	owner := org.Keys[peer]
	if owner != "" && owner != h.DeviceID || x.apply(org.ID, s, org.edit(func(l *list) error { return l.prove(s, h, row, peer) })) != nil {
		l.refuse()
		return
	}
	if f.State != signedroster.StateActive {
		_ = l.tell(removedEvent, removed{rowOf(row)})
		return
	}
	x.nudge(org.ID, h.DeviceID)
	if l.conn.SetReadDeadline(deadline) == nil {
		x.share(l, s)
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

func (l *list) prove(s *session, h hello, checked signedroster.Row, peer string) error {
	row, known := l.claim(h)
	if !known || !rowOf(row).equal(rowOf(checked)) {
		return errRefused
	}
	for device, p := range l.proven {
		if p.ConnectionPublic == peer && device != h.DeviceID {
			return errRefused
		}
	}
	f := row.Fields()
	if f.State != signedroster.StateActive {
		return nil
	}
	l.merge([]Row{rowOf(row)})
	s.peer = proven{f.Device, f.Join, *f.MasterPublic, *f.ServerPublic, peer}
	l.proven[f.Device] = s.peer
	return nil
}

func (x *Exchange) share(l *link, s *session) {
	org, mine, err := x.current(s)
	if err != nil {
		return
	}
	signer, source := org.word(mine)
	if l.tell(digestEvent, digest{mine.digest(), signer, mine.declared(), source}) != nil {
		return
	}
	for {
		var r request
		if l.read(&r) != nil {
			return
		}
		if x.serve(l, s, r) != nil {
			l.refuse()
			return
		}
	}
}

func (x *Exchange) serve(l *link, s *session, r request) error {
	switch r.Op {
	case "roster-pull":
		var from pull
		if !r.holds(l.id, &from) {
			return errRequest
		}
		org, mine, err := x.current(s)
		if err != nil {
			return err
		}
		out := fill(mine.entries(), from.After, org.addresses())
		if out.Next == "" {
			if _, _, err := x.current(s); err != nil {
				return err
			}
		}
		return l.tell(pageEvent, out)
	case "roster-push":
		var given pushed
		if !r.holds(l.id, &given) {
			return errRequest
		}
		if _, err := x.learn(s, given.Changes, given.Rows, given.Held...); err != nil {
			return err
		}
		return l.tell(acceptedEvent, struct{}{})
	}
	return errRequest
}
