// One control connection between two devices and what it may still do.
//
// A session stands for the proof of one connection. On the accepting side peer is the
// whole record that this proof made: device, join, both long-term keys and connection key.
// On the connecting side it is the peer as it was dialed, with the join that its row had
// then, or that the row gets when it first arrives. While this device has no signing key,
// its rows say nothing about the managing device and are not compared.
//
// fits is only called with the store locked. Every merge checks it in the same update,
// and every page is made from one copy of the list that was read together with it. After
// each update the store ends the sessions that no longer fit, and their connections are
// closed. A page that was already written cannot be taken back.
//
// gen tells a list from another one of the same organization that was made after the
// first one had been forgotten, and from the same list after its signing key was taken
// away.
//
// current also asks the membership store. A connecting device that it holds as removed,
// or as active with other long-term keys, gets no list and gives no rows, whatever its
// signed row says, and neither does one that claims to be this device. A device that it
// does not know is allowed: a new device gets the list this way while the managing device
// is offline. One that joined again is refused until the member list here has its new row,
// and tries again.
package rosterexchange

import (
	"net"
	"slices"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
)

type session struct {
	org    string
	gen    uint64
	conn   net.Conn
	peer   proven
	dialed *Member
}

func (s *session) fits(l list) bool {
	if l.gen != s.gen {
		return false
	}
	if s.dialed == nil {
		return s.peer == proven{} || l.proven[s.peer.Device] == s.peer
	}
	if l.signer == "" {
		return true
	}
	row, known := l.rows.Row(s.peer.Device)
	if !known {
		return s.peer.Join == 0
	}
	if s.peer.Join == 0 {
		s.peer.Join = row.Fields().Join
	}
	return admits(row, *s.dialed) && row.Fields().Join == s.peer.Join
}

func (x *Exchange) current(s *session) (Org, list, error) {
	org, open := x.host.Org(s.org)
	l, fits := x.store.view(s)
	if !open || !fits || s.dialed != nil && !slices.ContainsFunc(org.Members, s.dialed.is) ||
		s.dialed == nil && org.bars(s.peer.Device, s.peer.MasterPublic, s.peer.ServerPublic) {
		return Org{}, list{}, errRefused
	}
	return org, l, nil
}

func (o Org) bars(device, master, server string) bool {
	return device == o.Self.Device || o.Gone[device] || slices.ContainsFunc(o.Members, func(m Member) bool {
		return m.Device == device && (m.MasterPublic != master || m.ServerPublic != server)
	})
}

func (x *Exchange) learn(s *session, changes, rows []Row, held ...Row) ([]error, error) {
	org, _, err := x.current(s)
	if err != nil {
		return nil, err
	}
	var refused []error
	err = x.apply(s.org, s, org.edit(func(l *list) error {
		_ = l.follow(changes, s.org)
		refused = l.merge(rows)
		l.report(held)
		return nil
	}))
	return refused, err
}

func (l *list) removed(device string, row Row) error {
	f, err := signedroster.Decode(row.Raw)
	if err != nil || f.Device != device || f.State == signedroster.StateActive || l.merge([]Row{row})[0] != nil {
		return errRefused
	}
	if kept, _ := l.rows.Row(device); kept.Fields().State == signedroster.StateActive {
		return errRefused
	}
	return nil
}
