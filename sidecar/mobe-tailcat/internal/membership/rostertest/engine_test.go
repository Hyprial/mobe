// The main path with real engines over a local relay. Nobody runs a daemon here, so the
// test hands the rows to each device as its daemon would. An engine refreshes the member
// list when it starts and then once a minute, and reports keys while doing so. The first
// refresh may come before or after a test makes the organization, so whether a key is
// recorded is not known here. A test either holds in both states or calls record, which
// makes the state sure; the state without a recorded key is tested on the in-memory
// network, where key reports are off. revoke asks again when such a report changed the
// member list in between. note prints after which step a device had a proof or a recorded
// key of its peer.
//
// The removal by another managing device is tested twice. The in-memory network asks the
// first managing device alone; over Tailcat the removed device may refuse as well.
//
// Unix sockets need a short path, and the temporary directory of macOS is a long one, so
// the files are under /tmp. Windows has no such directory and the sidecar uses loopback
// ports there. socket picks a free one; the engine listens on it again after a restart.
package rostertest

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/engine"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/signedroster"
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

func socket(t *testing.T, dir, name string) string {
	t.Helper()
	if runtime.GOOS != "windows" {
		return "unix:" + filepath.Join(dir, name)
	}
	free, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer free.Close()
	return "tcp:" + free.Addr().String()
}

func start(t *testing.T, id string, derp *engine.DERPOverride) *node {
	t.Helper()
	root := "/tmp"
	if runtime.GOOS == "windows" {
		root = ""
	}
	dir, err := os.MkdirTemp(root, "roster-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	target := socket(t, dir, "backend")
	n := &node{device: &device{id: id}, e: &engine.Engine{}, slots: map[string]string{}}
	n.cfg = engine.UpConfig{KeyFile: filepath.Join(dir, "device.key"), MembershipStore: filepath.Join(dir, "tailnet", "membership.json"),
		Owner: "owner-" + id, DeviceID: id, ControlPort: 7448, PeerPort: 7447, InboundTarget: target,
		AddressFile: filepath.Join(dir, "address"), DERP: derp, SignedRoster: true}
	for _, slot := range []string{"0", "1", "2"} {
		n.cfg.Slots = append(n.cfg.Slots, strings.TrimPrefix(socket(t, dir, "slot-"+slot), "unix:"))
	}
	if _, err := keys.Generate(n.cfg.KeyFile, false); err != nil {
		t.Fatal(err)
	}
	material, err := keys.Load(n.cfg.KeyFile)
	if err != nil {
		t.Fatal(err)
	}
	n.master, n.server = material.ClientPrivate, material.ServerPrivate
	n.up(t)
	t.Cleanup(n.e.Down)
	network, address, _ := strings.Cut(target, ":")
	backend, err := net.Listen(network, address)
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
	network, address := "unix", slot
	if port, found := strings.CutPrefix(slot, "tcp:"); found {
		network, address = "tcp", port
	}
	conn, err := net.Dial(network, address)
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
	status := n.status(t)
	t.Logf("%s: %s has a proof of %s: %v, has its key in the member list: %v", step, n.id, peer.id,
		slices.Contains(status.Listed, peer.id), recordedKey(status.Members, peer.device, n.device) != "")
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

func (n *node) proved(t *testing.T, peer *node) {
	t.Helper()
	for until := time.Now().Add(15 * time.Second); !slices.Contains(n.status(t).Listed, peer.id); time.Sleep(100 * time.Millisecond) {
		if time.Now().After(until) {
			t.Fatalf("control: %s has no proof of %s", n.id, peer.id)
		}
	}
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
	a.proved(t, b)
	a.note(t, b, "proof seen")
	stream := b.reach(t, a, time.Now().Add(10*time.Second))
	a.note(t, b, "stream open")
	a.put(t, owner.sign(b.device, "active", 2, 2))
	a.note(t, b, "row changed")
	ends(t, stream)
	streams := []net.Conn{b.reach(t, a, time.Now().Add(10*time.Second)), a.reach(t, b, time.Now().Add(10*time.Second))}
	a.note(t, b, "second stream open")
	a.put(t, owner.sign(b.device, "device-removed", 2, 3))
	a.note(t, b, "row removed")
	for _, stream := range streams {
		ends(t, stream)
	}
	refusedBoth(t, a, b)
}

func TestRemovalInTheListEndsStreamsOfARecordedKeyOverTailcat(t *testing.T) {
	derp := relay(t)
	a, b := start(t, "a", derp), start(t, "b", derp)
	found(t, a, b)
	record(t, a, b)
	a.put(t, active(a.device), active(b.device))
	streams := []net.Conn{b.reach(t, a, time.Now().Add(10*time.Second)), a.reach(t, b, time.Now().Add(10*time.Second))}
	a.note(t, b, "streams open")
	if len(a.status(t).Listed) != 0 {
		t.Fatal("control: b never proved its key")
	}
	a.put(t, owner.sign(b.device, "device-removed", 1, 2))
	for _, stream := range streams {
		ends(t, stream)
	}
	refusedBoth(t, a, b)
	if stateOf(a.status(t).Members, b.device) != "active" {
		t.Error("control: b is active in the member list")
	}
}

func TestFirstListAndOpenStreamsOverTailcat(t *testing.T) {
	for name, stays := range map[string]bool{"b is removed in it": false, "nobody is removed in it": true} {
		t.Run(name, func(t *testing.T) {
			derp, began := relay(t), time.Now()
			a, b := start(t, "a", derp), start(t, "b", derp)
			found(t, a, b)
			record(t, a, b)
			streams := []net.Conn{b.reach(t, a, time.Now().Add(10*time.Second)), a.reach(t, b, time.Now().Add(10*time.Second))}
			a.note(t, b, "streams open")
			if !stays {
				a.put(t, active(a.device), removal(b.device))
				for _, stream := range streams {
					ends(t, stream)
				}
				refusedBoth(t, a, b)
			} else {
				a.put(t, active(a.device), active(b.device))
				for i, stream := range streams {
					if err := echo(stream); err != nil {
						t.Errorf("stream %d ended with the first list: %v", i, err)
					}
				}
			}
			if time.Since(began) >= time.Minute {
				t.Error("the regular refresh came in between, so this run shows nothing")
			}
		})
	}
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

func TestRefusalByTheManagingDeviceEndsStreamsOverTailcat(t *testing.T) {
	derp := relay(t)
	a, b, c := start(t, "a", derp), start(t, "b", derp), start(t, "c", derp)
	found(t, a, b, c)
	a.put(t, active(a.device), active(b.device), active(c.device))
	b.put(t)
	c.put(t)
	b.proved(t, c)
	stream := c.reach(t, b, time.Now().Add(10*time.Second))
	b.note(t, c, "stream open")
	a.revoke(t, "b")
	fetch, _ := json.Marshal(membership.FetchParams{TailnetID: org})
	_, err := b.e.Membership(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: "roster-fetch", RequestID: "r", Params: fetch})
	if err == nil {
		t.Fatal("control: the managing device refuses b")
	}
	stream.SetReadDeadline(time.Now().Add(3 * time.Second))
	_, err = stream.Read(make([]byte, 1))
	if timeout, ok := err.(net.Error); err == nil || ok && timeout.Timeout() {
		t.Errorf("the stream stayed open: %v", err)
	}
	for _, m := range c.status(t).Members {
		if m.DeviceID == "b" && m.State != "active" {
			t.Error("c already knows that b was removed, so this run shows nothing")
		}
	}
	if conn, err := c.stream(b); err == nil {
		conn.Close()
		t.Error("a new stream was admitted")
	}
}

func TestDirectMessagesByTheListOverTailcat(t *testing.T) {
	derp := relay(t)
	a, b, c := start(t, "a", derp), start(t, "b", derp), start(t, "c", derp)
	found(t, a, b, c)
	account := func(d *device, state string, join, n int) row {
		return owner.sign(d, state, join, n, func(row map[string]any) { row["uid"], row["spaces"] = "u."+d.id, []string{"space"} })
	}
	a.put(t, account(a.device, "active", 1, 1), account(b.device, "active", 1, 1), account(c.device, "active", 1, 1))
	b.put(t)
	c.put(t)
	listed := func(n *node, id string) bool {
		var all membership.Status
		return json.Unmarshal(n.call(t, "membership-status", membership.FetchParams{TailnetID: org}), &all) == nil && slices.Contains(all.Tailnets[0].Listed, id)
	}
	for until := time.Now().Add(15 * time.Second); !listed(b, "c") || !listed(c, "b"); time.Sleep(100 * time.Millisecond) {
		if time.Now().After(until) {
			t.Fatal("control: b and c do not list each other")
		}
	}
	a.e.Down()
	peer := func(d *device) signedroster.Peer {
		return signedroster.Peer{Device: d.id, MasterPublic: d.masterPublic(), ServerPublic: d.serverPublic()}
	}
	list := signedroster.NewList(org)
	for _, d := range []*device{b.device, c.device} {
		signed := account(d, "active", 1, 1)
		list, _ = list.Merge([]signedroster.Signed{{Raw: signed.Raw, Signature: signed.Signature}}, []string{owner.public()})
	}
	revision, number, ok := list.Pair("space", peer(b.device), peer(c.device))
	if !ok {
		t.Fatal("control: b and c are a pair")
	}
	params := func(from, to *device) keys.DMContext {
		return keys.DMContext{TailnetID: org, SpaceID: "space", Revision: revision, TailnetRevision: number, Purpose: "receipt",
			PeerDeviceID: to.id, PeerMasterPublic: to.masterPublic(), PeerServerPublic: to.serverPublic(),
			SelfMasterPublic: from.masterPublic(), SelfServerPublic: from.serverPublic()}
	}
	message := keys.DMMessage{Binding: keys.DMBinding{SenderUID: "u.c", RecipientUID: "u.b", SenderDeviceID: "c", RecipientDeviceID: "b",
		MessageID: "m", ConversationID: "v", Digest: strings.Repeat("a", 64)}}
	seal := func(p keys.DMContext) (keys.DMBox, error) {
		var box keys.DMBox
		data, err := b.e.DirectMessage(context.Background(), "dm-seal", p, message, box)
		if err == nil {
			err = json.Unmarshal(data, &box)
		}
		return box, err
	}
	fetched := func() error {
		var all membership.Status
		if err := json.Unmarshal(b.call(t, "membership-status", membership.FetchParams{TailnetID: org}), &all); err != nil {
			t.Fatal(err)
		}
		p := params(b.device, c.device)
		p.Revision, p.TailnetRevision = strings.Repeat("f", 64), all.Tailnets[0].Revision
		_, err := seal(p)
		return err
	}
	if err := fetched(); err != nil {
		t.Fatalf("control: the form of the fetched roster: %v", err)
	}
	box, err := seal(params(b.device, c.device))
	if err != nil {
		t.Fatalf("seal: %v", err)
	}
	if _, err = c.e.DirectMessage(context.Background(), "dm-open", params(c.device, b.device), keys.DMMessage{}, box); err != nil {
		t.Errorf("open: %v", err)
	}
	for name, change := range map[string]func(*keys.DMContext){
		"another number":   func(p *keys.DMContext) { p.TailnetRevision++ },
		"another revision": func(p *keys.DMContext) { p.Revision = strings.Repeat("0", 64) },
		"another space":    func(p *keys.DMContext) { p.SpaceID = "other" },
		"another key":      func(p *keys.DMContext) { p.PeerServerPublic = a.serverPublic() },
	} {
		p := params(b.device, c.device)
		change(&p)
		if _, err := seal(p); err == nil {
			t.Errorf("%s: sealed", name)
		}
	}
	a.up(t)
	a.put(t, account(c.device, "device-removed", 1, 2))
	for until := time.Now().Add(40 * time.Second); listed(b, "c"); time.Sleep(100 * time.Millisecond) {
		if time.Now().After(until) {
			t.Fatal("control: b does not learn the removal")
		}
	}
	if _, err := seal(params(b.device, c.device)); err == nil {
		t.Error("sealed for a removed device")
	}
	if fetched() == nil {
		t.Error("sealed for a removed device in the form of the fetched roster")
	}
}

func (n *node) rows(t *testing.T) rosterexchange.GetResult {
	t.Helper()
	var got rosterexchange.GetResult
	if err := json.Unmarshal(n.call(t, "signed-roster-get", rosterexchange.GetParams{TailnetID: org}), &got); err != nil {
		t.Fatal(err)
	}
	return got
}

func (n *node) holds(t *testing.T, want row) bool {
	t.Helper()
	return slices.ContainsFunc(n.rows(t).Rows, func(r row) bool { return string(r.Raw) == string(want.Raw) })
}

func TestRemovalSignedByAnotherManagingDeviceIsRefused(t *testing.T) {
	t.Run("the first managing device decides", func(t *testing.T) {
		synctest.Test(t, func(t *testing.T) {
			n, all := settled(t)
			a, b, d := all[0], all[1], all[3]
			n.set(func() { n.reports = true })
			n.must(d, "member-announce", membership.AnnounceParams{OperationID: "key-d", TailnetID: org, Address: d.address, ClientPublicByServer: map[string]string{}})
			key := d.keyTo(a.serverPublic())
			state := func() membership.TailnetStatus {
				t.Helper()
				s := n.status(a)
				if !s.MemberReady || !slices.Equal(s.AuthorityDeviceIDs, []string{"a", "b"}) || stateOf(s.Members, d) != "active" || recordedKey(s.Members, d, a) != key {
					t.Fatalf("control: a manages with b and has d as active with its key: %+v", s)
				}
				return s
			}
			if s := state(); len(s.Removed) != 0 || !a.admits(d) || !a.m.AllowsAddress(d.address) {
				t.Fatal("control: a admits d")
			}
			judged := make(chan bool, 99)
			a.m.SetHooks(func(string, uint64, string) {
				select {
				case judged <- a.admits(d) || a.m.AllowsAddress(d.address):
				default:
				}
			}, func() bool { return true })
			gone := second.sign(d, "device-removed", 1, 2)
			if err := n.submit(b, second, nil, gone); err != nil {
				t.Fatal(err)
			}
			n.reaches("the removal at the first one", 10*time.Second, func() bool { return n.has(a, gone) })
			time.Sleep(time.Second)
			admitted := true
			for len(judged) > 0 {
				admitted = <-judged
			}
			if admitted {
				t.Error("the open connections would stay")
			}
			n.refuses(a, d)
			if s := state(); !slices.Equal(s.Removed, []string{"d"}) {
				t.Errorf("shown as removed: %v", s.Removed)
			}
			if !strings.Contains(n.meets(d, a), "roster-removed") {
				t.Error("d proves its key again and is not told that it was removed")
			}
			n.refuses(a, d)
		})
	})
	t.Run("streams over Tailcat", func(t *testing.T) {
		derp := relay(t)
		a, b, d := start(t, "a", derp), start(t, "b", derp), start(t, "d", derp)
		found(t, a, b, d)
		record(t, a, b, d)
		for _, each := range []*node{a, b, d} {
			each.call(t, "authority-set", membership.AuthoritySetParams{TailnetID: org, DeviceIDs: []string{"a", "b"}})
		}
		a.call(t, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Signer: owner.public(), First: true, Changes: []row{vouch(owner, "b", second)},
			Rows: []row{owned(owner, a.device, owner, "u", 1), owned(owner, b.device, second, "u", 1), active(d.device)}})
		b.put(t)
		d.put(t)
		for until := time.Now().Add(20 * time.Second); ; time.Sleep(100 * time.Millisecond) {
			if got := b.rows(t); got.Signer != nil && len(got.Rows) == 3 && len(got.Changes) == 1 {
				break
			}
			if time.Now().After(until) {
				t.Fatal("control: the second managing device has no list")
			}
		}
		streams := []net.Conn{}
		for _, pair := range [][2]*node{{d, a}, {a, d}, {d, b}, {b, d}} {
			streams = append(streams, pair[0].reach(t, pair[1], time.Now().Add(10*time.Second)))
		}
		state := func() {
			t.Helper()
			s := a.status(t)
			if !s.MemberReady || !slices.Equal(s.AuthorityDeviceIDs, []string{"a", "b"}) || stateOf(s.Members, d.device) != "active" ||
				recordedKey(s.Members, d.device, a.device) != d.keyTo(a.serverPublic()) {
				t.Fatalf("control: a manages with b and has d as active with its key: %+v", s)
			}
		}
		state()
		gone := second.sign(d.device, "device-removed", 1, 2)
		b.call(t, "signed-roster-put", rosterexchange.PutParams{TailnetID: org, Signer: second.public(), Rows: []row{gone}})
		for until := time.Now().Add(10 * time.Second); !a.holds(t, gone); time.Sleep(100 * time.Millisecond) {
			if time.Now().After(until) {
				t.Fatal("control: the removal did not reach the first managing device")
			}
		}
		for _, stream := range streams {
			ends(t, stream)
		}
		refusedBoth(t, a, d)
		refusedBoth(t, b, d)
		state()
	})
}
