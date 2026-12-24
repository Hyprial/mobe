// Package addressbook keeps the current address of the other devices, and tells them when
// the address of this device has changed. An address says how to reach a device, never
// which device it is: the device number and the two keys in the membership store do that.
//
// It works only while MOBE_ADDRESS_NOTICE is 1. That variable is for trials and is not a
// setting for users. Without it Open returns nil, a nil Book does nothing, and the
// sidecar dials, compares and issues invitations as before.
//
// The file lies beside the membership store, because an older sidecar refuses a store with
// fields it does not know. It holds the address this device had at its last start, the
// devices that still have to hear about a change, and what other devices said about
// themselves, each under its server key. The address file of the engine cannot serve for
// the first part: it is written before the store is open, so a stop in between would lose
// the change. A change is any difference from the last start, also a return to the
// address in the membership store.
//
// Without the file, the address in the membership store tells which organizations missed a
// change. A file that cannot be read counts as a change for everybody. Entries of devices
// that are no longer active go away at the next start.
//
// A device that joins with a new invitation may have recorded the earlier address before,
// in a join that did not finish. The managing device therefore tells every new member too,
// as long as its address differs from the one in the membership store.
//
// Try dials the learned address and the recorded one, the one that worked last first. They
// share the time of the caller. Both name the same server key, which the tunnel checks, so
// another device cannot answer at either of them. The check of a new address dials that
// address alone and does not count as one that worked.
//
// The manager puts Try around the one function that the engine gives it for control
// connections. The call in Try and the one in openAddresses are the two halves of this
// wrapper and keep the name dial, so that check_orgfs_layering.py sees both.
//
// A device numbers its own notices. The number grows with every change and starts from the
// clock, so that it also grows after the file was lost. An older number changes nothing.
package addressbook

import (
	"context"
	"encoding/json"
	"errors"
	"maps"
	"net"
	"os"
	"slices"
	"sync"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/privatefs"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/strictjson"
)

const Switch = "MOBE_ADDRESS_NOTICE"

func Enabled() bool { return os.Getenv(Switch) == "1" }

type Peer struct {
	Org    string
	Member rosterexchange.Member
	Missed bool
	Ready  bool
}

type Host interface {
	Org(id string) (rosterexchange.Org, bool)
	Dial(ctx context.Context, org rosterexchange.Org, peer rosterexchange.Member) (net.Conn, error)
	Peers() []Peer
	Moved(serverPublic string)
}

type stated struct {
	Address string `json:"address"`
	Number  int64  `json:"number"`
}

type contents struct {
	SchemaVersion int               `json:"schemaVersion"`
	Own           stated            `json:"own"`
	Pending       []string          `json:"pending"`
	Learned       map[string]stated `json:"learned"`
}

type Book struct {
	path  string
	host  Host
	names func(address, serverPublic string) bool

	mu      sync.Mutex
	saved   contents
	worked  map[string]string
	due     map[string]time.Time
	running int
}

var errOutdated = errors.New("a newer address is known")

func Open(path string, host Host, own string, names func(address, serverPublic string) bool) *Book {
	if !Enabled() || own == "" {
		return nil
	}
	b := &Book{path: path, host: host, names: names, worked: map[string]string{}, due: map[string]time.Time{}}
	peers, active := host.Peers(), map[string]bool{}
	for _, p := range peers {
		active[p.Member.ServerPublic] = true
	}
	read, exists := load(path)
	next := contents{SchemaVersion: 1, Own: read.Own, Pending: []string{}, Learned: map[string]stated{}}
	for server, s := range read.Learned {
		if active[server] {
			next.Learned[server] = s
		}
	}
	changed := read.Own.Address != own
	if changed {
		next.Own = stated{own, max(read.Own.Number+1, time.Now().UnixMilli())}
	}
	for _, p := range peers {
		server := p.Member.ServerPublic
		waits := slices.Contains(read.Pending, server) || changed && (exists || p.Missed)
		if waits && !slices.Contains(next.Pending, server) {
			next.Pending = append(next.Pending, server)
		}
	}
	b.saved = next
	_ = b.write(next)
	return b
}

func load(path string) (contents, bool) {
	var read contents
	data, err := os.ReadFile(path)
	if os.IsNotExist(err) {
		return read, false
	}
	if err != nil || privatefs.File(path) != nil || strictjson.Exact(data, &read) != nil || read.SchemaVersion != 1 {
		return contents{}, true
	}
	return read, true
}

func (b *Book) write(next contents) error {
	data, err := json.Marshal(next)
	if err == nil {
		err = privatefs.Write(b.path, data)
	}
	if err == nil {
		b.saved = next
	}
	return err
}

func (b *Book) learn(server string, s stated) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	old, known := b.saved.Learned[server]
	if known && old == s {
		return nil
	}
	if s.Number <= old.Number {
		return errOutdated
	}
	next := b.saved
	next.Learned = maps.Clone(next.Learned)
	next.Learned[server] = s
	if err := b.write(next); err != nil {
		return err
	}
	delete(b.worked, server)
	return nil
}

func (b *Book) Joined(server string, admitted bool) {
	if b == nil || !admitted {
		return
	}
	missed := slices.ContainsFunc(b.host.Peers(), func(p Peer) bool { return p.Member.ServerPublic == server && p.Missed })
	b.mu.Lock()
	defer b.mu.Unlock()
	if !missed || slices.Contains(b.saved.Pending, server) {
		return
	}
	delete(b.due, server)
	next := b.saved
	next.Pending = append(slices.Clone(next.Pending), server)
	_ = b.write(next)
}

func (b *Book) heard(server string, number int64) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.saved.Own.Number != number {
		return nil
	}
	next := b.saved
	next.Pending = slices.DeleteFunc(slices.Clone(next.Pending), func(s string) bool { return s == server })
	return b.write(next)
}

type exactly struct{}

func (b *Book) Try(ctx context.Context, server, recorded string, dial func(context.Context, string) (net.Conn, error)) (net.Conn, error) {
	exact := ctx.Value(exactly{}) != nil
	b.mu.Lock()
	addresses := []string{recorded}
	if s, ok := b.saved.Learned[server]; ok && !exact && s.Address != recorded {
		addresses = []string{s.Address, recorded}
		if recorded == "" {
			addresses = addresses[:1]
		} else if b.worked[server] == recorded {
			slices.Reverse(addresses)
		}
	}
	b.mu.Unlock()
	for i, address := range addresses {
		last := i == len(addresses)-1
		attempt, stop := ctx, func() {}
		if deadline, ok := ctx.Deadline(); ok && !last {
			attempt, stop = context.WithTimeout(ctx, time.Until(deadline)/2)
		}
		conn, err := dial(attempt, address)
		stop()
		if err != nil && !last && ctx.Err() == nil {
			continue
		}
		if err == nil && !exact {
			b.mu.Lock()
			b.worked[server] = address
			b.mu.Unlock()
		}
		return conn, err
	}
	return nil, net.ErrClosed
}
