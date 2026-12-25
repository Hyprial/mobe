// The main path with real engines over a local relay. Nobody runs a daemon here, so the
// test hands the rows to each device as its daemon would. An engine refreshes the member
// list when it starts and then once a minute, and reports keys while doing so. The first
// refresh may come before or after a test makes the organization, so whether a key is
// recorded is not known here. A test either holds in both states or calls record, which
// makes the state sure; the state without a recorded key is tested on the in-memory
// network, where key reports are off. revoke asks again when such a report changed the
// member list in between. note prints after which step a device had a proof or a recorded
// key of its peer.
package rostertest

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/engine"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
)

type node struct {
	*device
	e     *engine.Engine
	cfg   engine.UpConfig
	slots map[string]string
}

func relay(t *testing.T) *engine.DERPOverride {
	d := labrelay.Start(t).Config()
	return &engine.DERPOverride{Host: d.Host, DERPPort: d.DERPPort, STUNPort: d.STUNPort, InsecureForTests: true}
}

func start(t *testing.T, id string, derp *engine.DERPOverride) *node {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "roster-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	n := &node{device: &device{id: id}, e: &engine.Engine{}, slots: map[string]string{}}
	n.cfg = engine.UpConfig{KeyFile: filepath.Join(dir, "device.key"), MembershipStore: filepath.Join(dir, "tailnet", "membership.json"),
		Owner: "owner-" + id, DeviceID: id, ControlPort: 7448, PeerPort: 7447, InboundTarget: "unix:" + filepath.Join(dir, "backend"),
		AddressFile: filepath.Join(dir, "address"), DERP: derp}
	for _, slot := range []string{"0", "1", "2"} {
		n.cfg.Slots = append(n.cfg.Slots, filepath.Join(dir, "slot-"+slot))
	}
	if _, err := keys.Generate(n.cfg.KeyFile, false); err != nil {
		t.Fatal(err)
	}
	material, err := keys.Load(n.cfg.KeyFile)
	if err != nil {
		t.Fatal(err)
	}
	n.master, n.server, n.path = material.ClientPrivate, material.ServerPrivate, n.cfg.MembershipStore
	n.up(t)
	t.Cleanup(n.e.Down)
	backend, err := net.Listen("unix", filepath.Join(dir, "backend"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { backend.Close() })
	go func() {
		for {
			conn, err := backend.Accept()
			if err != nil {
				return
			}
			go func() { defer conn.Close(); io.Copy(conn, conn) }()
		}
	}()
	return n
}

func (n *node) up(t *testing.T) {
	t.Helper()
	if _, _, err := n.e.Up(context.Background(), n.cfg); err != nil {
		t.Fatal(err)
	}
	address, err := os.ReadFile(n.cfg.AddressFile)
	if err != nil {
		t.Fatal(err)
	}
	n.address = strings.TrimSpace(string(address))
}

func (n *node) pin() membership.Authority {
	s := n.sender()
	return membership.Authority{Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Address: s.Address, ControlPort: 7448}
}

func (n *node) call(t *testing.T, op string, params any) json.RawMessage {
	t.Helper()
	data, _ := json.Marshal(params)
	out, err := n.e.Membership(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: op, RequestID: "r", Params: data})
	if err != nil {
		t.Fatalf("%s %s: %v", n.id, op, err)
	}
	return out
}

func (n *node) put(t *testing.T, rows ...row) {
	t.Helper()
	p := rosterexchange.PutParams{TailnetID: org, Rows: append([]row{}, rows...)}
	if len(rows) > 0 {
		p.Signer = owner.public()
	}
	n.call(t, "signed-roster-put", p)
}

func found(t *testing.T, a *node, others ...*node) {
	t.Helper()
	foundAs(t, org, a, others...)
}

func foundAs(t *testing.T, id string, a *node, others ...*node) {
	t.Helper()
	members := []membership.Member{a.member()}
	for _, n := range others {
		members = append(members, n.member())
	}
	p := membership.InitParams{OperationID: "init-" + id, TailnetID: id, Authority: a.pin(), Migration: membership.Migration{Source: "new", Completed: true}, Members: members}
	a.call(t, "membership-init", p)
	p.Members = []membership.Member{}
	for _, n := range others {
		n.call(t, "membership-init", p)
		n.call(t, "roster-fetch", membership.FetchParams{TailnetID: id})
	}
}

func (n *node) stream(to *node) (net.Conn, error) {
	slot := n.slots[to.id]
	if slot == "" {
		slot = n.cfg.Slots[len(n.slots)]
		n.slots[to.id] = slot
	}
	if _, err := n.e.MapPeer(to.id, to.address, 7447, slot); err != nil {
		return nil, err
	}
	conn, err := net.Dial("unix", slot)
	if err != nil {
		return nil, err
	}
	conn.SetDeadline(time.Now().Add(3 * time.Second))
	if _, err = conn.Write([]byte("hello")); err == nil {
		_, err = io.ReadFull(conn, make([]byte, 5))
	}
	if err != nil {
		conn.Close()
		return nil, err
	}
	conn.SetDeadline(time.Time{})
	return conn, nil
}

func (n *node) reach(t *testing.T, to *node, until time.Time) net.Conn {
	t.Helper()
	for {
		conn, err := n.stream(to)
		if err == nil {
			t.Cleanup(func() { conn.Close() })
			return conn
		}
		if time.Now().After(until) {
			t.Fatalf("%s to %s: %v", n.id, to.id, err)
		}
		time.Sleep(100 * time.Millisecond)
	}
}

func (n *node) status(t *testing.T) membership.TailnetStatus {
	t.Helper()
	var all membership.Status
	if err := json.Unmarshal(n.call(t, "membership-status", membership.FetchParams{TailnetID: org}), &all); err != nil || len(all.Tailnets) != 1 {
		t.Fatalf("status of %s: %v", n.id, err)
	}
	return all.Tailnets[0]
}

func (n *node) note(t *testing.T, peer *node, step string) {
	t.Helper()
	t.Logf("%s: %s has a proof of %s: %v, has its key in the member list: %v", step, n.id, peer.id,
		slices.Contains(n.proofs(), peer.keyTo(n.serverPublic())), recordedKey(n.status(t).Members, peer.device, n.device) != "")
}

func record(t *testing.T, all ...*node) {
	t.Helper()
	for _, n := range all {
		n.call(t, "member-announce", membership.AnnounceParams{OperationID: "key-" + n.id, TailnetID: org, Address: n.address, ClientPublicByServer: map[string]string{}})
	}
	for _, at := range all {
		at.call(t, "roster-fetch", membership.FetchParams{TailnetID: org})
		for _, of := range all {
			if got := recordedKey(at.status(t).Members, of.device, at.device); of != at && got != of.keyTo(at.serverPublic()) {
				t.Fatalf("control: %s has the key %q for %s", at.id, got, of.id)
			}
		}
	}
}

func (n *node) revoke(t *testing.T, id string) {
	t.Helper()
	for until := time.Now().Add(10 * time.Second); ; {
		revision := n.status(t).Revision
		params, _ := json.Marshal(membership.RevokeParams{OperationID: "revoke-" + strconv.FormatUint(revision, 10), TailnetID: org, DeviceIDs: []string{id},
			ExpectedRevision: revision, Confirmed: true, Reason: "test"})
		_, err := n.e.Membership(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: "member-revoke", RequestID: "r", Params: params})
		if err == nil {
			return
		}
		if membership.Code(err) != "REVISION_CONFLICT" || time.Now().After(until) {
			t.Fatalf("%s revokes %s: %v", n.id, id, err)
		}
	}
}

func ends(t *testing.T, stream net.Conn) {
	t.Helper()
	stream.SetReadDeadline(time.Now().Add(3 * time.Second))
	_, err := stream.Read(make([]byte, 1))
	if timeout, ok := err.(net.Error); err == nil || ok && timeout.Timeout() {
		t.Errorf("the stream stayed open: %v", err)
	}
}

func refusedBoth(t *testing.T, a, b *node) {
	t.Helper()
	for _, each := range [][2]*node{{a, b}, {b, a}} {
		if conn, err := each[0].stream(each[1]); err == nil {
			conn.Close()
			t.Errorf("a new stream from %s to %s was admitted", each[0].id, each[1].id)
		}
	}
}

func echo(stream net.Conn) error {
	stream.SetDeadline(time.Now().Add(3 * time.Second))
	defer stream.SetDeadline(time.Time{})
	if _, err := stream.Write([]byte("hello")); err != nil {
		return err
	}
	_, err := io.ReadFull(stream, make([]byte, 5))
	return err
}

func TestNewDeviceReachesEveryoneInTenSecondsOverTailcat(t *testing.T) {
	derp := relay(t)
	a, b, c := start(t, "a", derp), start(t, "b", derp), start(t, "c", derp)
	found(t, a, b)
	a.put(t, active(a.device), active(b.device))
	b.put(t)
	a.reach(t, b, time.Now().Add(10*time.Second))
	b.reach(t, a, time.Now().Add(10*time.Second))
	var created struct{ Invite membership.InviteV3 }
	if err := json.Unmarshal(a.call(t, "invite-create", membership.CreateParams{OperationID: "i", TailnetID: org, SpaceID: org,
		ExpiresAtMs: time.Now().Add(10 * time.Minute).UnixMilli()}), &created); err != nil {
		t.Fatal(err)
	}
	c.call(t, "invite-redeem", membership.RedeemParams{OperationID: "r", Invite: created.Invite})
	joined := time.Now()
	c.put(t)
	a.put(t, active(c.device))
	for _, pair := range [][2]*node{{b, c}, {c, b}, {a, c}, {c, a}} {
		pair[0].reach(t, pair[1], joined.Add(10*time.Second))
		t.Logf("%s to %s after %v", pair[0].id, pair[1].id, time.Since(joined).Round(time.Millisecond))
		pair[1].note(t, pair[0], "stream open")
	}
}

func TestStreamEndsWhenTheRowChangesOverTailcat(t *testing.T) {
	derp := relay(t)
	a, b := start(t, "a", derp), start(t, "b", derp)
	found(t, a, b)
	a.note(t, b, "organization made")
	a.put(t, active(a.device), active(b.device))
	b.put(t)
	for until := time.Now().Add(15 * time.Second); !slices.Contains(a.proofs(), b.keyTo(a.serverPublic())); time.Sleep(100 * time.Millisecond) {
		if time.Now().After(until) {
			t.Fatal("control: a has no proof of b")
		}
	}
	a.note(t, b, "proof seen")
	stream := b.reach(t, a, time.Now().Add(10*time.Second))
	a.note(t, b, "stream open")
	a.put(t, owner.sign(b.device, "active", 2, 2))
	a.note(t, b, "row changed")
	ends(t, stream)
	stream = b.reach(t, a, time.Now().Add(10*time.Second))
	a.note(t, b, "second stream open")
	a.revoke(t, "b")
	ends(t, stream)
	if conn, err := b.stream(a); err == nil {
		conn.Close()
		t.Error("a removed member was admitted")
	}
}

func TestStreamsOfARecordedKeyFollowTheMemberListOverTailcat(t *testing.T) {
	derp := relay(t)
	a, b := start(t, "a", derp), start(t, "b", derp)
	found(t, a, b)
	record(t, a, b)
	a.put(t, active(a.device), active(b.device))
	streams := []net.Conn{b.reach(t, a, time.Now().Add(10*time.Second)), a.reach(t, b, time.Now().Add(10*time.Second))}
	a.note(t, b, "streams open")
	a.put(t, owner.sign(b.device, "device-removed", 1, 2))
	if len(a.proofs()) != 0 || stateOf(a.status(t).Members, b.device) != "active" {
		t.Fatal("control: b never proved its key and is active in the member list")
	}
	for i, stream := range streams {
		if err := echo(stream); err != nil {
			t.Errorf("stream %d ended with the list: %v", i, err)
		}
	}
	b.reach(t, a, time.Now().Add(10*time.Second))
	a.revoke(t, "b")
	for _, stream := range streams {
		ends(t, stream)
	}
	refusedBoth(t, a, b)
}

func TestStreamAfterForgettingOverTailcat(t *testing.T) {
	const other = "other"
	for name, stays := range map[string]bool{"no other organization": false, "another organization admits it": true} {
		t.Run(name, func(t *testing.T) {
			derp := relay(t)
			a, b := start(t, "a", derp), start(t, "b", derp)
			found(t, a, b)
			a.put(t, active(a.device), active(b.device))
			b.put(t)
			stream := a.reach(t, b, time.Now().Add(10*time.Second))
			b.note(t, a, "stream open")
			if stays {
				foundAs(t, other, a, b)
				a.call(t, "member-announce", membership.AnnounceParams{OperationID: "a", TailnetID: other, Address: a.address, ClientPublicByServer: map[string]string{}})
				b.call(t, "roster-fetch", membership.FetchParams{TailnetID: other})
			}
			b.call(t, "tailnet-forget", membership.ForgetParams{OperationID: "f", TailnetID: org, Left: true})
			stream.SetDeadline(time.Now().Add(3 * time.Second))
			_, err := stream.Write([]byte("hello"))
			if err == nil {
				_, err = io.ReadFull(stream, make([]byte, 5))
			}
			if timeout, ok := err.(net.Error); ok && timeout.Timeout() {
				t.Fatalf("neither an answer nor an end: %v", err)
			}
			if (err == nil) != stays {
				t.Errorf("the stream after forgetting: %v, want it open: %v", err, stays)
			}
		})
	}
}

func TestPeerThatComesBackIsReachedOverTailcat(t *testing.T) {
	derp := relay(t)
	a, b := start(t, "a", derp), start(t, "b", derp)
	found(t, a, b)
	b.put(t)
	a.put(t, active(a.device), active(b.device))
	b.reach(t, a, time.Now().Add(10*time.Second))
	a.note(t, b, "stream open")
	a.e.Down()
	time.Sleep(3 * time.Second)
	a.up(t)
	a.put(t, owner.sign(b.device, "active", 2, 2))
	back := time.Now()
	b.reach(t, a, back.Add(30*time.Second))
	a.note(t, b, "stream open again")
	t.Logf("reached after %v", time.Since(back).Round(time.Millisecond))
}
