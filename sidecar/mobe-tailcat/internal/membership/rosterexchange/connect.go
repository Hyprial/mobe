// The connecting side and the schedule.
//
// Run looks at the peers once a second and gives each due peer its own goroutine and
// time limit, so a peer that does not answer delays nobody. A failed attempt is repeated
// after 1 second, then 2, 4 and every 8 seconds. A finished one is repeated after a
// minute, or at once when the local list changed. A refusal counts as failed: the peer
// may not have its list yet. A peer that is too old to answer is asked once a minute;
// the key report of the membership store, which this package does not touch, serves it.
//
// The connecting device answers only for itself. It takes the accepting device from the
// peer it dialed and derives the connection key from that peer's server key, which is
// also the key that Dial connects with. A challenge carries nothing but the nonce; one
// with any other field is not answered.
//
// Only peers that the membership store holds as active are dialed, at the address stored
// there. Addresses in a page are not used yet. Dialing one could replace the transport
// client that carries a peer's data connections, because both share one server key.
//
// Rows are sent to a peer only when its row in the local list is active with the keys that
// were dialed. A removed peer gets its own row when it connects itself.
//
// Host is the membership store as this package sees it. Org reports an open organization
// in which this device is active; Members are the other active devices and Keys names the
// active device behind every key of all organizations. No method is called while a lock
// of this package is held.
package rosterexchange

import (
	"context"
	"crypto/rand"
	"net"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/connproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
	"tailscale.com/types/key"
)

const (
	attemptLimit = 15 * time.Second
	firstRetry   = time.Second
	lastRetry    = 8 * time.Second
	interval     = time.Minute
)

type Member struct {
	Owner        string
	Device       string
	MasterPublic string
	ServerPublic string
	Address      string
}

type Org struct {
	ID      string
	Port    int
	Self    Member
	Master  key.NodePrivate
	Server  key.NodePrivate
	Members []Member
	Keys    map[string]string
}

func (o Org) addresses() map[string]string {
	out := map[string]string{o.Self.Device: o.Self.Address}
	for _, m := range o.Members {
		out[m.Device] = m.Address
	}
	return out
}

type Host interface {
	Org(id string) (Org, bool)
	Dial(ctx context.Context, org Org, peer Member) (net.Conn, error)
	Unknown(org string)
}

type Exchange struct {
	host  Host
	store *store

	mu         sync.Mutex
	disconnect func([]string)
	peers      map[[2]string]*attempts
	wake       chan struct{}
}

type attempts struct {
	due     time.Time
	wait    time.Duration
	settled bool
	running bool
	again   bool
}

func Open(path string, host Host) *Exchange {
	return &Exchange{host: host, store: load(path), peers: map[[2]string]*attempts{}, wake: make(chan struct{}, 1)}
}

func (x *Exchange) Damaged() bool { return x.store.damaged }

func (x *Exchange) Forget(org string) { x.store.forget(org) }

func (x *Exchange) SetDisconnect(disconnect func([]string)) {
	x.mu.Lock()
	defer x.mu.Unlock()
	x.disconnect = disconnect
}

func (x *Exchange) Proved(org, device, master, server, connection string) bool {
	l, _ := x.store.get(org)
	p := l.proven[device]
	return l.recognizes(device, connection) && p.MasterPublic == master && p.ServerPublic == server
}

func (x *Exchange) learn(org string, rows []Row) error {
	return x.apply(org, func(l *list) error { l.merge(rows); return nil })
}

func (x *Exchange) apply(org string, edit func(*list) error) error {
	done, err := x.store.update(org, edit)
	if err != nil {
		return err
	}
	x.mu.Lock()
	disconnect := x.disconnect
	if done.list {
		for _, a := range x.peers {
			a.due, a.again = time.Time{}, a.running
		}
	}
	x.mu.Unlock()
	if len(done.dropped) > 0 && disconnect != nil {
		disconnect(done.dropped)
	}
	if done.list {
		x.signal()
		if x.missesDevice(org) {
			x.host.Unknown(org)
		}
	}
	return nil
}

func (x *Exchange) missesDevice(id string) bool {
	org, open := x.host.Org(id)
	l, _ := x.store.get(id)
	known := org.addresses()
	for _, e := range l.entries() {
		if _, ok := known[e.device]; open && e.active && !ok {
			return true
		}
	}
	return false
}

func (x *Exchange) signal() {
	select {
	case x.wake <- struct{}{}:
	default:
	}
}

func (x *Exchange) nudge(org, device string) {
	x.mu.Lock()
	a := x.peers[[2]string{org, device}]
	failing := a != nil && !a.settled && !a.running
	if failing {
		a.due = time.Time{}
	}
	x.mu.Unlock()
	if failing {
		x.signal()
	}
}

func (x *Exchange) Run(ctx context.Context) {
	var working sync.WaitGroup
	defer working.Wait()
	for {
		next := x.start(ctx, &working)
		timer := time.NewTimer(time.Until(next))
		select {
		case <-ctx.Done():
			timer.Stop()
			return
		case <-x.wake:
			timer.Stop()
		case <-timer.C:
		}
	}
}

func (x *Exchange) start(ctx context.Context, working *sync.WaitGroup) time.Time {
	orgs := []Org{}
	for _, id := range x.store.orgs() {
		if org, open := x.host.Org(id); open && !org.Master.IsZero() {
			orgs = append(orgs, org)
		}
	}
	x.mu.Lock()
	defer x.mu.Unlock()
	now := time.Now()
	next := now.Add(time.Second)
	peers := map[[2]string]*attempts{}
	for _, org := range orgs {
		l, _ := x.store.get(org.ID)
		for _, peer := range org.Members {
			if row, known := l.rows.Row(peer.Device); peer.Address == "" || known && !admits(row, peer) {
				continue
			}
			id := [2]string{org.ID, peer.Device}
			a := x.peers[id]
			if a == nil {
				a = &attempts{}
			}
			peers[id] = a
			if a.running {
				continue
			}
			if a.due.After(now) {
				if a.due.Before(next) {
					next = a.due
				}
				continue
			}
			a.running, a.again = true, false
			working.Go(func() { x.finish(a, x.attempt(ctx, org, peer)) })
		}
	}
	x.peers = peers
	return next
}

type outcome int

const (
	failed outcome = iota
	finished
	unable
)

func (x *Exchange) finish(a *attempts, result outcome) {
	x.mu.Lock()
	defer x.mu.Unlock()
	a.running, a.settled = false, result == finished
	if result == failed {
		a.wait = min(max(2*a.wait, firstRetry), lastRetry)
		a.due = time.Now().Add(a.wait)
	} else {
		a.wait = 0
		a.due = time.Now().Add(interval)
	}
	if a.again {
		a.due = time.Time{}
	}
	x.signal()
}

func admits(row signedroster.Row, peer Member) bool {
	f := row.Fields()
	return f.State == signedroster.StateActive && *f.MasterPublic == peer.MasterPublic && *f.ServerPublic == peer.ServerPublic
}

func (x *Exchange) attempt(ctx context.Context, org Org, peer Member) outcome {
	ctx, cancel := context.WithTimeout(ctx, attemptLimit)
	defer cancel()
	conn, err := x.host.Dial(ctx, org, peer)
	if err != nil {
		return failed
	}
	defer conn.Close()
	defer context.AfterFunc(ctx, func() { conn.Close() })()
	current, _ := x.store.get(org.ID)
	h := hello{TailnetID: org.ID, DeviceID: org.Self.Device}
	if own, ok := current.rows.Row(org.Self.Device); ok && admits(own, org.Self) {
		row := rowOf(own)
		h.Row = &row
	}
	l := newLink(conn, rand.Text())
	if l.ask(helloOp, h) != nil {
		return failed
	}
	r, err := l.answer()
	if err != nil {
		return failed
	}
	if r.V == legacyVersion && r.Event == errorEvent && r.Code == "PEER_UPGRADE_REQUIRED" {
		return unable
	}
	answer, err := answerFor(org, peer, r)
	if err != nil || l.ask(proofOp, proof{answer[:]}) != nil {
		return failed
	}
	if r, err = l.answer(); err != nil {
		return failed
	}
	var own removed
	if r.is(removedEvent, &own) == nil {
		if x.learn(org.ID, []Row{own.Row}) != nil {
			return failed
		}
		return unable
	}
	var theirs digest
	if r.is(digestEvent, &theirs) != nil {
		return failed
	}
	if theirs.Digest != current.digest() && x.reconcile(l, org, peer) != nil {
		return failed
	}
	return finished
}

func answerFor(org Org, peer Member, r reply) ([32]byte, error) {
	var c challenge
	if err := r.is(challengeEvent, &c); err != nil || len(c.Nonce) != 32 {
		return [32]byte{}, errRequest
	}
	server, err := redeemproof.ParsePublic(peer.ServerPublic)
	if err != nil {
		return [32]byte{}, err
	}
	connection, err := keys.DeriveClientPrivate(org.Master, server)
	if err != nil {
		return [32]byte{}, err
	}
	return connproof.Prove(org.Master, connproof.Exchange{
		Nonce: [32]byte(c.Nonce), Org: org.ID,
		ConnectingDevice: org.Self.Device, ConnectingMaster: org.Self.MasterPublic, ConnectingServer: org.Self.ServerPublic,
		AcceptingDevice: peer.Device, AcceptingMaster: peer.MasterPublic, AcceptingServer: peer.ServerPublic,
		ConnectionPublic: connection.Public().String(),
	})
}

func (x *Exchange) reconcile(l *link, org Org, peer Member) error {
	theirs := map[string]Row{}
	for after := ""; ; {
		var got page
		if err := l.exchange(pullOp, pull{after}, pageEvent, &got); err != nil {
			return err
		}
		if err := x.learn(org.ID, got.Rows); err != nil {
			return err
		}
		for _, row := range got.Rows {
			if f, err := signedroster.Decode(row.Raw); err == nil {
				theirs[f.Device] = row
			}
		}
		if got.Next == "" {
			break
		}
		if got.Next <= after {
			return errRequest
		}
		after = got.Next
	}
	current, _ := x.store.get(org.ID)
	row, known := current.rows.Row(peer.Device)
	missing := []entry{}
	for _, e := range current.entries() {
		if known && admits(row, peer) && !e.row.equal(theirs[e.device]) {
			missing = append(missing, e)
		}
	}
	for after := ""; len(missing) > 0; {
		given := fill(missing, after, org.addresses())
		if err := l.exchange(pushOp, given, acceptedEvent, &struct{}{}); err != nil {
			return err
		}
		if given.Next == "" {
			break
		}
		after = given.Next
	}
	return nil
}

func (l *link) exchange(op string, params any, event string, data any) error {
	if err := l.ask(op, params); err != nil {
		return err
	}
	r, err := l.answer()
	if err != nil {
		return err
	}
	return r.is(event, data)
}
