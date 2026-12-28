// The connecting side and the schedule.
//
// When the daemon has not turned the list on, the Exchange is off: it has no list, does
// not look at the files, answers nobody and refuses the operations of the daemon. Every
// other call finds no list and changes nothing, so the callers do not have to ask.
//
// Run looks at the peers once a second and gives each due peer its own goroutine and
// time limit, so a peer that does not answer delays nobody. A failed attempt is repeated
// after 1 second, then 2, 4 and every 8 seconds. A finished one is repeated after a
// minute, or at once when the local list changed. A refusal counts as failed: the peer
// may not have its list yet. A device that a peer calls removed also asks again when the
// list changed, because the change may be its new row. A peer that is too old to answer
// is asked once a minute whatever happens to the list; the key report of the membership
// store, which this package does not touch, serves it.
//
// A peer that proves itself here while the own attempts at it fail is asked at once: it
// has just come back. Not when the last attempt reached it and this device still has no
// signing key. The peer had none to give either, and two such devices would call each
// other without a pause. They go on with the waits above.
//
// While no signing key is known only the pinned managing device is dialed, or by a managing
// device the other ones, and the key that it names and all
// its rows are taken in one edit; rows that do not match the digest are a list that
// changed between two pages, and are asked for again. Rows that were kept from before the
// managing device was pinned again do not decide who is dialed. Later its word on the key only confirms or offers.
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
// were dialed. A removed peer gets its own row when it connects itself. Of the received
// rows only the device and a digest of each valid one are remembered for that.
//
// A peer that is too old to answer loses the proof that it may have made with a newer
// version, so that only the lease admits it. The next proof counts again. When that cannot
// be written the attempt counts as failed and is repeated soon. Known limit: until it is
// written the proof still admits the peer.
//
// A lost list is asked for after 1, 2, 4 and so on up to every 30 seconds, and at once when
// the managing device connects or answers with its member list. A managing device asks every
// other one, and at once when one of them connects. Here too, one that was reached and gave
// no key is asked again only after the wait.
//
// A peer that says this device is removed must show its valid removal row, and that row
// must win in the local list. Anything else is a failure like any other.
//
// Host is the membership store as this package sees it. Org reports an open organization
// in which this device is active; Manager is the pinned managing device, Managers names
// all valid ones with it, Members are the other active devices, Gone the devices that it no longer
// holds as active and Keys names the active device behind every key of all organizations.
// Joined are the organizations that this device does not manage alone; it is asked before
// every tidy, because the list may become damaged at any moment. Changed says that the
// rows of an organization changed, so that open connections are judged again. No method is
// called while a lock of this package is held.
//
// Drop, Release and Reassign are called with the lock of the membership store held. The
// engine calls the membership store while it holds its own lock, and closing a dialed control
// connection takes that lock, as disconnect does. Waiting for either here would make both
// wait for each other. So the control connections are closed by a goroutine that nobody
// waits for.
//
// Stopping the engine does not wait for that goroutine either, and does not have to. Down
// waits for Run, which returns only after every attempt closed its own connection, and for
// every accepted connection. A dialed connection gives its transport client back once, and
// whoever closes it second waits for that. So all that can happen later is closing a closed
// connection again, which changes nothing in an engine that was started again. The end of
// the process ends the goroutine too.
//
// Until it runs, the connections are still open but take nothing in. Their sessions are
// no longer registered and no longer fit, and every merge and every new key is checked
// against that in update, with the store locked. A digest or a page is not made either;
// see current. These frames are sent without a check: the own row of this device, the
// nonce, the proof of this connection, the request for the next page, and the answers
// that rows were accepted or the peer refused. An accepted connection may also still send
// the peer its own removal row. No signing key is in them, and what a peer answers to them
// is not used here.
//
// They can have an effect on the peer. It may keep the earlier row of this device and
// record the proof of this connection, and it may take in its removal row after the change.
// That is acceptable, because the result is the same as if the frame had arrived just
// before the change. The peer takes a row only when it is signed with the key that the peer
// itself holds and wins there, and a recorded proof ends when its row changes there.
//
// The engine is responsible for the data connections there: the membership store
// reports every such operation to it afterwards, whether it succeeded or a file could not
// be written, and it judges each connection again. One that another organization still
// admits stays open.
package rosterexchange

import (
	"cmp"
	"context"
	"crypto/rand"
	"net"
	"slices"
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
	ID       string
	Port     int
	Self     Member
	Master   key.NodePrivate
	Server   key.NodePrivate
	Manager  Member
	Managers []string
	Members  []Member
	Gone     map[string]bool
	Keys     map[string]string
}

func (m Member) is(other Member) bool {
	other.Address = m.Address
	return m == other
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
	Joined() []string
	Changed(org string)
}

type Exchange struct {
	host  Host
	store *store
	off   bool

	mu         sync.Mutex
	disconnect func([]string)
	peers      map[[2]string]*attempts
	wake       chan struct{}
}

type attempts struct {
	due     time.Time
	wait    time.Duration
	settled bool
	tried   bool
	old     bool
	running bool
	again   bool
	slow    bool
	vain    bool
}

func Open(path string, host Host, on bool) *Exchange {
	s := empty(path)
	if on {
		s = load(path, host.Joined()...)
	}
	return &Exchange{host: host, store: s, off: !on, peers: map[[2]string]*attempts{}, wake: make(chan struct{}, 1)}
}

func (x *Exchange) Damaged() bool { return x.store.unusable() }

func (x *Exchange) Drop(org string, again bool) error {
	done, err := x.store.drop(org, again)
	go done.end()
	return err
}

func (x *Exchange) Release(org string) error {
	done, err := x.store.release(org)
	go done.end()
	return err
}

func (x *Exchange) Reassign(org string, before, after []string) error {
	done, err := x.store.reassign(org, before, after)
	go done.end()
	return err
}

func (x *Exchange) Clean(wanted func(org string) bool) error {
	done, err := x.store.clean(wanted)
	x.settle(done)
	return err
}

func (c change) end() {
	for _, conn := range c.ended {
		conn.Close()
	}
}

func (x *Exchange) settle(done change) {
	done.end()
	x.mu.Lock()
	disconnect := x.disconnect
	x.mu.Unlock()
	if len(done.dropped) > 0 && disconnect != nil {
		disconnect(done.dropped)
	}
	for _, org := range done.judge {
		x.host.Changed(org)
	}
}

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

func (x *Exchange) apply(org string, by *session, edit func(*list) error) error {
	done, err := x.store.update(org, by, edit)
	x.settle(done)
	if err != nil {
		return err
	}
	if done.list {
		x.hasten(org)
		if x.missesDevice(org) {
			x.host.Unknown(org)
		}
	}
	return nil
}

func (x *Exchange) hasten(org string) {
	x.mu.Lock()
	for id, a := range x.peers {
		if id[0] != org {
			continue
		}
		a.again = a.running
		if !a.old {
			a.due = time.Time{}
		}
	}
	x.mu.Unlock()
	x.signal()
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
	failing := a != nil && !a.settled && !a.running && !a.vain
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
		x.settle(x.store.tidy(x.host.Joined()))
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
			if !l.wants(org, peer) {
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
			a.running, a.again, a.slow = true, false, l.lost
			working.Go(func() {
				result := x.attempt(ctx, org, peer)
				l, _ := x.store.get(org.ID)
				x.finish(a, result, l.signer == "")
			})
		}
	}
	x.peers = peers
	return next
}

func (l list) wants(org Org, peer Member) bool {
	if l.signer == "" {
		return peer.Address != "" && org.speaks(peer)
	}
	row, known := l.rows.Row(peer.Device)
	return peer.Address != "" && (!known || admits(row, peer))
}

func (x *Exchange) untried(org Org, l list) bool {
	x.mu.Lock()
	defer x.mu.Unlock()
	return slices.ContainsFunc(org.Members, func(peer Member) bool {
		a := x.peers[[2]string{org.ID, peer.Device}]
		return l.wants(org, peer) && (a == nil || !a.tried)
	})
}

type outcome int

const (
	failed outcome = iota
	finished
	excluded
	old
	unreached
)

func (x *Exchange) finish(a *attempts, result outcome, keyless bool) {
	x.mu.Lock()
	defer x.mu.Unlock()
	a.running, a.tried, a.settled, a.old, a.vain = false, true, result == finished, result == old, result == failed && keyless
	if result == failed || result == unreached {
		longest := lastRetry
		if a.slow {
			longest = slowest
		}
		a.wait = min(max(2*a.wait, firstRetry), longest)
		a.due = time.Now().Add(a.wait)
	} else {
		a.wait = 0
		a.due = time.Now().Add(interval)
	}
	if a.again && !a.old {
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
		return unreached
	}
	defer conn.Close()
	defer context.AfterFunc(ctx, func() { conn.Close() })()
	s := &session{org: org.ID, conn: conn, dialed: &peer, peer: proven{Device: peer.Device}}
	current, fits := x.store.enter(s)
	if !fits {
		return failed
	}
	defer x.store.leave(s)
	h := hello{TailnetID: org.ID, DeviceID: org.Self.Device}
	if own, ok := current.rows.Row(org.Self.Device); ok && admits(own, org.Self) {
		row := rowOf(own)
		h.Row = &row
	}
	l := newLink(conn, rand.Text(), nil)
	if l.ask(request{Op: "roster-exchange"}, h) != nil {
		return failed
	}
	r, err := l.answer()
	if err != nil {
		return failed
	}
	if r.V == legacyVersion && r.Event == errorEvent && r.Code == "PEER_UPGRADE_REQUIRED" {
		if x.apply(org.ID, s, func(l *list) error {
			delete(l.proven, peer.Device)
			l.lost = l.lost && !org.Manager.is(peer)
			return nil
		}) != nil {
			return failed
		}
		return old
	}
	answer, err := answerFor(org, peer, r)
	if err != nil || l.ask(request{Op: "roster-proof"}, proof{answer[:]}) != nil {
		return failed
	}
	if r, err = l.answer(); err != nil {
		return failed
	}
	var own removed
	if r.is(removedEvent, &own) == nil {
		if x.apply(org.ID, s, org.edit(func(l *list) error { return l.removed(org.Self.Device, own.Row) })) != nil {
			return failed
		}
		return excluded
	}
	var theirs digest
	if r.is(digestEvent, &theirs) != nil || x.reconcile(l, s, theirs) != nil || x.hand(l, s) != nil {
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

func (x *Exchange) reconcile(l *link, s *session, theirs digest) error {
	org, mine, err := x.current(s)
	if err != nil {
		return err
	}
	signer, source := "", cmp.Or(theirs.Source, s.dialed.Device)
	if theirs.Signer != nil && org.speaks(*s.dialed) {
		if !signedroster.ValidSigner(*theirs.Signer) {
			return errRequest
		}
		if org.manages(source) {
			signer = *theirs.Signer
		}
	}
	if mine.signer == "" {
		if signer == "" || source == org.Self.Device && !mine.lost {
			return errSigner
		}
		return x.first(l, s, signer, source, theirs)
	}
	err = x.apply(s.org, s, org.edit(func(l *list) error {
		_ = l.follow(theirs.Changes, s.org)
		if signer != "" {
			l.confirm(signer, theirs.Changes, s.org)
			if l.source == "" && l.signer == signer {
				l.source = source
			}
		}
		return nil
	}))
	if err != nil || theirs.Digest == mine.digest() {
		return err
	}
	has, all, sum := map[string]string{}, []Row{}, newSum()
	err = l.pull(func(rows []Row) error {
		all = append(all, rows...)
		sum.add(rows)
		refused, err := x.learn(s, nil, rows)
		for i, refusal := range refused {
			if refusal == nil {
				f, _ := signedroster.Decode(rows[i].Raw)
				has[f.Device] = digestOf(rows[i : i+1])
			}
		}
		return err
	})
	if err == nil && mine.source == s.dialed.Device && sum.text() == theirs.Digest {
		err = x.apply(s.org, s, org.edit(func(l *list) error {
			if _ = l.follow(theirs.Changes, s.org); theirs.Signer != nil && *theirs.Signer == l.signer {
				l.yield(all)
			}
			return nil
		}))
	}
	if err != nil {
		return err
	}
	return x.give(l, s, has)
}

func (x *Exchange) first(l *link, s *session, signer, source string, theirs digest) error {
	keys := []string{signer}
	_, others, _ := declarations(theirs.Changes, s.org)
	for _, c := range others {
		keys = append(keys, c.Signer)
	}
	valid, all := []Row{}, newSum()
	err := l.pull(func(rows []Row) error {
		all.add(rows)
		for _, row := range rows {
			if _, err := signedroster.Verify(signedroster.Signed(row), keys, s.org); err == nil {
				valid = append(valid, row)
			}
		}
		return nil
	})
	if err != nil {
		return err
	}
	if all.text() != theirs.Digest {
		return errRequest
	}
	org, _, err := x.current(s)
	if err != nil || !org.speaks(*s.dialed) || !org.manages(source) {
		return errRefused
	}
	return x.apply(s.org, s, org.edit(func(l *list) error {
		if l.signer != "" {
			return errSigner
		}
		l.source = source
		l.adopt(signer, theirs.Changes, valid, s.org)
		return nil
	}))
}

func (l *link) pull(take func([]Row) error) error {
	for after := ""; ; {
		var got page
		if err := l.call(request{Op: "roster-pull"}, pull{after}, pageEvent, &got); err != nil {
			return err
		}
		if err := take(got.Rows); err != nil || got.Next == "" {
			return err
		}
		if got.Next <= after {
			return errRequest
		}
		after = got.Next
	}
}

func (x *Exchange) give(l *link, s *session, has map[string]string) error {
	for after := ""; ; {
		org, mine, err := x.current(s)
		if err != nil {
			return err
		}
		if _, known := mine.rows.Row(s.dialed.Device); !known {
			return nil
		}
		missing := []entry{}
		for _, e := range mine.entries() {
			if e.device > after && digestOf([]Row{e.row}) != has[e.device] {
				missing = append(missing, e)
			}
		}
		if len(missing) == 0 {
			return nil
		}
		p := fill(missing, after, org.addresses())
		given := pushed{Rows: p.Rows, Addresses: p.Addresses, Next: p.Next, Changes: mine.declared()}
		if err := l.call(request{Op: "roster-push"}, given, acceptedEvent, &struct{}{}); err != nil || p.Next == "" {
			return err
		}
		after = p.Next
	}
}

func (x *Exchange) hand(l *link, s *session) error {
	_, mine, err := x.current(s)
	held := mine.rows.Held()
	if err != nil || mine.source != s.dialed.Device || len(held) == 0 {
		return err
	}
	for after := ""; ; {
		p := fill(entriesOf(held), after, nil)
		given := pushed{Rows: []Row{}, Addresses: map[string]string{}, Changes: []Row{}, Held: p.Rows}
		if err := l.call(request{Op: "roster-push"}, given, acceptedEvent, &struct{}{}); err != nil || p.Next == "" {
			return err
		}
		after = p.Next
	}
}

func (l *link) call(r request, params any, event string, data any) error {
	if err := l.ask(r, params); err != nil {
		return err
	}
	got, err := l.answer()
	if err != nil {
		return err
	}
	return got.is(event, data)
}
