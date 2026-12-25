// Real membership stores that find each other only by address: a dial reaches a device
// only at the address it has now, so an address that is out of date leads nowhere. move
// restarts a device at another address, as a new relay would.
//
// old answers version 3 as the released sidecar does. saved sees every reply and may cut
// the connection before it arrives. route may send a dial to another device. dials holds
// every attempt in order. The signed device list, and with it the notice, is on for
// the whole package; tests whose names start with TestTheSwitch turn it off themselves and
// do not run in parallel.
package addresstest

import (
	"bufio"
	"context"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
)

const org = "root"

var switched = true

func turn(t *testing.T, on bool) {
	before := switched
	switched = on
	t.Cleanup(func() { switched = before })
}

type device struct {
	id             string
	master, server key.NodePrivate
	address        string
	path           string
	m              *membership.Manager
	stop           func()
	online         bool
	old            bool
}

type attempt struct {
	from, address, op string
	reached           bool
}

type mesh struct {
	t *testing.T

	expires int64

	mu      sync.Mutex
	devices []*device
	dials   []attempt
	saved   func(from *device, line []byte) bool
	route   func(from *device, pin membership.Authority) *device
	reached func(from *device, address string)
}

func newMesh(t *testing.T) *mesh { return &mesh{t: t, expires: time.Now().Add(time.Hour).UnixMilli()} }

func (n *mesh) set(edit func()) {
	n.mu.Lock()
	defer n.mu.Unlock()
	edit()
}

func (d *device) at(place int) string {
	info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: d.server.Public()}, RegionID: tailcfg.DERPRegionID(place)}
	return string(info.Addr())
}

func (n *mesh) device(id string) *device {
	d := &device{id: id, master: key.NewNode(), server: key.NewNode(), path: filepath.Join(n.t.TempDir(), "private", "membership.json")}
	d.address = d.at(1)
	n.set(func() { n.devices = append(n.devices, d) })
	return d
}

func (d *device) serverPublic() string { return d.server.Public().String() }

func (d *device) derive(server string) (string, error) {
	var public key.NodePublic
	if err := public.UnmarshalText([]byte(server)); err != nil {
		return "", err
	}
	derived, err := keys.DeriveClientPrivate(d.master, public)
	if err != nil {
		return "", err
	}
	return derived.Public().String(), nil
}

func (d *device) keyTo(to *device) string {
	public, _ := d.derive(to.serverPublic())
	return public
}

func (d *device) sender() membership.Sender {
	return membership.Sender{Owner: "owner-" + d.id, DeviceID: d.id, MasterPublic: d.master.Public().String(), ServerPublic: d.serverPublic(), Address: d.address}
}

func (d *device) pin() membership.Authority {
	s := d.sender()
	return membership.Authority{Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Address: s.Address, ControlPort: 7448}
}

func (d *device) member() membership.Member {
	s := d.sender()
	return membership.Member{Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic,
		ClientPublicByServer: map[string]string{}, Address: s.Address, State: "active", Revision: 1}
}

func (n *mesh) dial(from *device) membership.Dial {
	return func(ctx context.Context, pin membership.Authority) (net.Conn, error) {
		n.mu.Lock()
		var to *device
		for _, d := range n.devices {
			if d.online && from.online && d.address == pin.Address {
				to = d
			}
		}
		if n.route != nil {
			if other := n.route(from, pin); other != nil {
				to = other
			}
		}
		reached := n.reached
		n.mu.Unlock()
		if to != nil && reached != nil {
			reached(from, pin.Address)
		}
		if to == nil {
			n.set(func() { n.dials = append(n.dials, attempt{from.id, pin.Address, "", false}) })
			return nil, &membership.Error{Value: "AUTHORITY_UNREACHABLE"}
		}
		near, far := net.Pipe()
		go n.carry(from, to, pin.Address, far)
		return near, nil
	}
}

func (n *mesh) carry(from, to *device, address string, conn net.Conn) {
	defer conn.Close()
	reader := bufio.NewReader(conn)
	frame, err := reader.ReadBytes('\n')
	var r membership.Request
	_ = json.Unmarshal(frame, &r)
	n.mu.Lock()
	n.dials = append(n.dials, attempt{from.id, address, r.Op, true})
	old, m := to.old, to.m
	n.mu.Unlock()
	if err != nil {
		return
	}
	if old && r.V != membership.PeerVersion {
		_, err := membership.Parse(frame, true)
		_ = json.NewEncoder(conn).Encode(membership.Response{V: membership.PeerVersion, Event: "error", RequestID: r.RequestID, Op: r.Op,
			Code: membership.Code(err), Message: "Membership operation failed."})
		return
	}
	near, far := net.Pipe()
	defer near.Close()
	go m.ServeControl(far, from.keyTo(to))
	if _, err := near.Write(frame); err != nil {
		return
	}
	go func() {
		_, _ = io.Copy(near, reader)
		near.Close()
	}()
	replies := bufio.NewReader(near)
	for {
		line, err := replies.ReadBytes('\n')
		n.mu.Lock()
		pass := n.saved == nil || n.saved(to, line)
		n.mu.Unlock()
		if err != nil || !pass {
			return
		}
		if _, err := conn.Write(line); err != nil {
			return
		}
	}
}

func (n *mesh) open(d *device) {
	n.t.Helper()
	m, err := membership.Open(d.path, d.sender(), d.derive, n.dial(d), switched)
	if err != nil {
		n.t.Fatalf("open %s: %v", d.id, err)
	}
	m.SetRedemptionKeys(d.master, d.server)
	m.SetHooks(func(string, uint64, string) {}, func() bool { return true })
	d.stop = sync.OnceFunc(m.Close)
	n.t.Cleanup(func() { d.stop() })
	n.set(func() { d.m, d.online = m, true })
}

func (n *mesh) run(d *device) {
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); d.m.Run(ctx) }()
	d.stop = sync.OnceFunc(func() { cancel(); <-done; d.m.Close() })
}

func (n *mesh) down(d *device) {
	n.set(func() { d.online = false })
	d.stop()
}

func (n *mesh) up(d *device) {
	n.open(d)
	n.run(d)
}

func (n *mesh) move(d *device, place int) {
	n.down(d)
	n.set(func() { d.address = d.at(place) })
	n.up(d)
}

func (n *mesh) call(d *device, op string, params any) (json.RawMessage, error) {
	data, err := json.Marshal(params)
	if err != nil {
		n.t.Fatal(err)
	}
	return d.m.Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: op, RequestID: "local", Params: data})
}

func (n *mesh) must(d *device, op string, params any) json.RawMessage {
	n.t.Helper()
	data, err := n.call(d, op, params)
	if err != nil {
		n.t.Fatalf("%s %s: %v", d.id, op, err)
	}
	return data
}

func (n *mesh) fetch(d *device) error {
	_, err := n.call(d, "roster-fetch", membership.FetchParams{TailnetID: org})
	return err
}

func (n *mesh) join(d *device, pin membership.Authority, members ...membership.Member) {
	n.t.Helper()
	n.must(d, "membership-init", membership.InitParams{OperationID: "init", TailnetID: org, Authority: pin,
		Migration: membership.Migration{Source: "new", Completed: true}, Members: append([]membership.Member{}, members...)})
}

func network(t *testing.T, ids ...string) (*mesh, []*device) {
	t.Helper()
	n := newMesh(t)
	members := []membership.Member{}
	for _, id := range ids {
		d := n.device(id)
		n.open(d)
		members = append(members, d.member())
	}
	manager := n.devices[0]
	n.join(manager, manager.pin(), members...)
	for _, d := range n.devices[1:] {
		n.join(d, manager.pin())
	}
	for _, d := range n.devices {
		n.run(d)
	}
	for _, d := range n.devices[1:] {
		n.eventually(d.id+" has the roster", func() bool { return n.fetch(d) == nil })
	}
	return n, n.devices
}

type entry struct {
	Address string `json:"address"`
	Number  int64  `json:"number"`
}

type file struct {
	SchemaVersion int              `json:"schemaVersion"`
	Own           entry            `json:"own"`
	Pending       []string         `json:"pending"`
	Learned       map[string]entry `json:"learned"`
}

func (n *mesh) bytes(d *device, suffix string) string {
	n.t.Helper()
	data, err := os.ReadFile(d.path + suffix)
	if err != nil {
		n.t.Fatal(err)
	}
	return string(data)
}

func (n *mesh) file(d *device) file {
	n.t.Helper()
	var f file
	if err := json.Unmarshal([]byte(n.bytes(d, ".addresses")), &f); err != nil {
		n.t.Fatal(err)
	}
	return f
}

func (n *mesh) learned(d, about *device) entry { return n.file(d).Learned[about.serverPublic()] }

func (n *mesh) knows(d, about *device) func() bool {
	return func() bool { return n.learned(d, about).Address == about.address }
}

func (n *mesh) settled(d *device) func() bool {
	return func() bool { return len(n.file(d).Pending) == 0 }
}

func (n *mesh) toward(from, to *device, since int) []attempt {
	return slices.DeleteFunc(n.attempts(from, since), func(a attempt) bool {
		for place := range 10 {
			if a.address == to.at(place) {
				return false
			}
		}
		return true
	})
}

func (n *mesh) attempts(from *device, since int) []attempt {
	n.mu.Lock()
	defer n.mu.Unlock()
	out := []attempt{}
	for _, a := range n.dials[since:] {
		if a.from == from.id {
			out = append(out, a)
		}
	}
	return out
}

func (n *mesh) mark() int {
	n.mu.Lock()
	defer n.mu.Unlock()
	return len(n.dials)
}

func (n *mesh) eventually(what string, ok func() bool) {
	n.t.Helper()
	for start := time.Now(); !ok(); time.Sleep(50 * time.Millisecond) {
		if time.Since(start) > 40*time.Second {
			n.t.Fatalf("%s: not in time", what)
		}
	}
}

func (n *mesh) forgetFile(d *device) {
	n.t.Helper()
	if err := os.Remove(d.path + ".addresses"); err != nil {
		n.t.Fatal(err)
	}
}

func (n *mesh) asked(from, to *device) int {
	count := 0
	for _, a := range n.attempts(from, 0) {
		if a.address == to.address && a.op == "address-notice" {
			count++
		}
	}
	return count
}

func (n *mesh) status(d *device) membership.TailnetStatus {
	n.t.Helper()
	var s membership.Status
	if err := json.Unmarshal(n.must(d, "membership-status", membership.FetchParams{TailnetID: org}), &s); err != nil {
		n.t.Fatal(err)
	}
	return s.Tailnets[0]
}

func (n *mesh) recorded(d *device) string {
	n.t.Helper()
	var s struct {
		Tailnets map[string]struct {
			Authority membership.Authority `json:"authority"`
		} `json:"tailnets"`
	}
	if err := json.Unmarshal([]byte(n.bytes(d, "")), &s); err != nil {
		n.t.Fatal(err)
	}
	return s.Tailnets[org].Authority.Address
}

func (n *mesh) invite(manager *device, operation string) json.RawMessage {
	n.t.Helper()
	var out struct {
		Invite json.RawMessage `json:"invite"`
	}
	data := n.must(manager, "invite-create", membership.CreateParams{OperationID: operation, TailnetID: org, SpaceID: org, ExpiresAtMs: n.expires})
	if err := json.Unmarshal(data, &out); err != nil {
		n.t.Fatal(err)
	}
	return out.Invite
}

func (n *mesh) read(invite json.RawMessage) membership.InviteV3 {
	n.t.Helper()
	var out membership.InviteV3
	if err := json.Unmarshal(invite, &out); err != nil {
		n.t.Fatal(err)
	}
	return out
}

func (n *mesh) redeem(d *device, invite json.RawMessage) error {
	_, err := n.call(d, "invite-redeem", map[string]any{"operationId": "redeem-" + d.id, "invite": invite})
	return err
}
