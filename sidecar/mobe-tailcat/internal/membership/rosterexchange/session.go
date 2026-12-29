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
//
// View answers for the data connections of one organization, from one copy of the list that
// was taken together with whether the list is damaged.
// Admits refuses everybody while the list is lost, unless this device is the only managing
// one: another managing device may have signed a removal that only the list had. It also
// refuses everybody after the managing device refused this device until its next member
// list, and a removed device, or everybody when this device is the removed one, whatever
// the member list and the lease say. Beyond that
// leased is the answer of the member list. Without a lease a peer is admitted when the list
// has a signing key, both devices are active in it with the keys of the member list, both
// rows are signed by a key that counts now, and the peer proved the connection key that
// counts: the one that the member list recorded for it, or without a record the proved one.
// Which connection key counts is for the membership store to say.
//
// The signing keys that count now are signer and, with several managing devices, keys. A
// row can outlive its key: the managing device that signed it was taken off, or the key was
// replaced and the row is not signed again yet. Such a row leaves an active device to the
// lease, and a device that it removes is refused all the same.
//
// Standing names the devices that the list alone admits and the ones that it holds as
// removed while the member list does not.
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

type View struct {
	list
	self   Member
	member bool
	counts []string
	code   string
}

func (x *Exchange) View(org string, self Member, manages, open bool, managers []string) View {
	l, damaged, code := x.store.look(org)
	l.lost, l.managers = l.lost || damaged, managers
	v := View{list: l, self: self, member: !manages, code: code}
	if open && l.signer != "" {
		v.counts = append(l.keys(), l.signer)
	}
	return v
}

func (v View) Lost() bool { return v.lost && (v.member || len(v.managers) > 1) }

func (v View) Trouble() string {
	if !v.Lost() {
		return ""
	}
	return v.code
}

func (v View) Removed(device string) bool {
	row, known := v.rows.Row(device)
	return known && row.Fields().State != signedroster.StateActive
}

func (v View) lists(m Member) bool {
	row, known := v.rows.Row(m.Device)
	return known && admits(row, m) && slices.Contains(v.counts, row.Fields().Signer)
}

type Peer struct {
	Member
	Recorded string
}

func (v View) Lasts(peer Peer) bool {
	p, proved := v.proven[peer.Device]
	return proved && (peer.Recorded == "" || peer.Recorded == p.ConnectionPublic) &&
		!v.Lost() && v.lists(v.self) && v.lists(peer.Member) && v.fits(p)
}

func (v View) Admits(peer Peer, leased bool) bool {
	return !v.Lost() && !(v.member && v.refused) && !v.Removed(v.self.Device) && !v.Removed(peer.Device) && (leased || v.Lasts(peer))
}

type Standing struct {
	Listed  []string `json:"listedDeviceIds,omitempty"`
	Removed []string `json:"removedDeviceIds,omitempty"`
}

func (v View) Standing(active []Peer) Standing {
	var out Standing
	for _, m := range active {
		if v.Removed(m.Device) {
			out.Removed = append(out.Removed, m.Device)
		} else if v.Admits(m, false) {
			out.Listed = append(out.Listed, m.Device)
		}
	}
	slices.Sort(out.Listed)
	slices.Sort(out.Removed)
	return out
}

func (x *Exchange) Refused(org string) {
	done, _ := x.store.refuse(org, true)
	go done.end()
}

func (x *Exchange) Renewed(org, manager string) {
	done, _ := x.store.refuse(org, false)
	go done.end()
	if l, _ := x.store.get(org); l.lost {
		x.nudge(org, manager)
	}
}

func (x *Exchange) Pair(org, space string, a, b signedroster.Peer) (revision string, number uint64, ok bool) {
	l, _ := x.store.get(org)
	return l.rows.Pair(space, a, b)
}
