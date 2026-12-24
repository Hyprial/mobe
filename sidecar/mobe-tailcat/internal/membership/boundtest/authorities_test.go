package boundtest

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"path/filepath"
	"slices"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

func TestRenewFromAnotherAuthority(t *testing.T) {
	a, b, c := newIdentity(t, "alice", "a"), newIdentity(t, "alice", "b"), newIdentity(t, "charlie", "c")
	nodes := map[string]*membership.Manager{}
	roster := membership.Roster{TailnetID: "root", Authority: a.authority(7448), Revision: 2, LeaseSeconds: 300}
	var attempts []string
	for _, id := range []testIdentity{a, b, c} {
		keys := map[string]string{}
		for _, server := range []testIdentity{a, b, c} {
			keys[server.serverPub], _ = id.derive(server.serverPub)
		}
		roster.Members = append(roster.Members, membership.Member{Owner: id.owner, DeviceID: id.device, MasterPublic: id.masterPub, ServerPublic: id.serverPub, ClientPublicByServer: keys, Address: id.addr, State: "active", Revision: 2})
	}
	call := func(m *membership.Manager, op string, p any) (json.RawMessage, error) {
		return m.Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: op, RequestID: "local", Params: mustJSON(t, p)})
	}
	run := func(m *membership.Manager, op string, p any) json.RawMessage {
		t.Helper()
		data, err := call(m, op, p)
		if err != nil {
			t.Fatalf("%s: %v", op, err)
		}
		return data
	}
	for _, id := range []testIdentity{b, c} {
		dial := func(_ context.Context, pin membership.Authority) (net.Conn, error) {
			attempts = append(attempts, pin.DeviceID)
			target := nodes[pin.DeviceID]
			if target == nil {
				return nil, errors.New("offline")
			}
			peer, _ := id.derive(pin.ServerPublic)
			local, remote := net.Pipe()
			go target.ServeControl(remote, peer)
			return local, nil
		}
		m, err := membership.Open(filepath.Join(t.TempDir(), "private", "membership.json"), id.sender(), id.derive, dial)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(m.Close)
		nodes[id.device] = m
		run(m, "membership-init", membership.InitParams{TailnetID: "root", OperationID: "init", Authority: a.authority(7448), Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}})
		if err := m.ApplyRoster(roster, time.Now().Add(-membership.Lease)); err != nil {
			t.Fatal(err)
		}
		run(m, "authority-set", map[string]any{"tailnetId": "root", "deviceIds": []string{"a", "b"}})
	}
	fetch := membership.FetchParams{TailnetID: "root"}
	status := func(m *membership.Manager) membership.TailnetStatus {
		var s membership.Status
		if err := json.Unmarshal(run(m, "membership-status", fetch), &s); err != nil {
			t.Fatal(err)
		}
		return s.Tailnets[0]
	}
	if s := status(nodes["b"]); s.Role != "authority" || !s.MemberReady || s.LeaseRemainingSeconds != nil {
		t.Fatalf("new authority: %+v", s)
	}
	if status(nodes["c"]).MemberReady {
		t.Fatal("expired client acquired a lease without fetching")
	}
	r := decodeRoster(t, run(nodes["c"], "roster-fetch", fetch))
	if r.Authority.DeviceID != "b" || len(attempts) != 2 || attempts[0] != "a" || attempts[1] != "b" {
		t.Fatalf("failover: %v", attempts)
	}
	if s := status(nodes["c"]); !s.MemberReady || s.LeaseRemainingSeconds == nil || *s.LeaseRemainingSeconds > 300 {
		t.Fatalf("not renewed: %+v", s)
	}
	if _, err := call(nodes["b"], "authority-set", map[string]any{"tailnetId": "root", "deviceIds": []string{}}); membership.Code(err) != "LAST_AUTHORITY_REFUSED" {
		t.Fatal(err)
	}
	run(nodes["b"], "authority-set", map[string]any{"tailnetId": "root", "deviceIds": []string{"a"}})
	if status(nodes["b"]).MemberReady {
		t.Fatal("demotion left authority ready without lease")
	}
	if _, err := call(nodes["c"], "roster-fetch", fetch); err == nil {
		t.Fatal("renewed with both authorities offline or demoted")
	}
}

func TestExpiredReplicaCanSupplyNewAuthority(t *testing.T) {
	a, b, c := newIdentity(t, "owner", "a"), newIdentity(t, "owner", "b"), newIdentity(t, "member", "c")
	waiting, _, pin := openAuthority(t, b, "root")
	peer, _ := c.derive(b.serverPub)
	dial := func(ctx context.Context, p membership.Authority) (net.Conn, error) {
		if p != pin {
			return nil, errors.New("old authority offline")
		}
		local, remote := net.Pipe()
		go waiting.ServeControl(remote, peer)
		return local, nil
	}
	holder, err := membership.Open(filepath.Join(t.TempDir(), "private", "membership.json"), c.sender(), c.derive, dial)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(holder.Close)
	run := func(m *membership.Manager, op string, p any) error {
		_, err := m.Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: op, RequestID: "request", Params: mustJSON(t, p)})
		return err
	}
	if err := run(holder, "membership-init", membership.InitParams{TailnetID: "root", OperationID: "init", Authority: a.authority(7448), Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}}); err != nil {
		t.Fatal(err)
	}
	roster := membership.Roster{TailnetID: "root", Authority: a.authority(7448), Revision: 4, LeaseSeconds: 300}
	for _, id := range []testIdentity{a, c} {
		roster.Members = append(roster.Members, membership.Member{Owner: id.owner, DeviceID: id.device, MasterPublic: id.masterPub, ServerPublic: id.serverPub, Address: id.addr, ClientPublicByServer: map[string]string{}, State: "active", Revision: 4})
	}
	if err := holder.ApplyRoster(roster, time.Now().Add(-membership.Lease)); err != nil {
		t.Fatal(err)
	}
	offer := map[string]any{"tailnetId": "root", "authority": pin}
	if err := run(holder, "replica-offer", offer); err == nil {
		t.Fatal("missing grant accepted")
	}
	if err := run(waiting, "replica-allow", map[string]any{"tailnetId": "root", "owner": c.owner, "peer": peer}); err != nil {
		t.Fatal(err)
	}
	if err := run(holder, "replica-offer", offer); err != nil {
		t.Fatal(err)
	}
	if holder.Readiness().Member || holder.AllowsAddress(b.addr) || waiting.Admits(peer) {
		t.Fatal("sync enabled ordinary access")
	}
	set := map[string]any{"tailnetId": "root", "deviceIds": []string{"a", "b"}}
	for _, m := range []*membership.Manager{waiting, holder} {
		if err := run(m, "authority-set", set); err != nil {
			t.Fatal(err)
		}
	}
	if err := run(holder, "roster-fetch", membership.FetchParams{TailnetID: "root"}); err != nil {
		t.Fatal(err)
	}
	if !holder.Readiness().Member || !waiting.Admits(peer) {
		t.Fatal("confirmed replica did not renew")
	}
}

func TestReturningAuthorityLearnsOfflineAddition(t *testing.T) {
	a, b, c := newIdentity(t, "owner", "a"), newIdentity(t, "owner", "b"), newIdentity(t, "owner", "c")
	nodes := map[string]*membership.Manager{}
	paths := map[string]string{}
	ctx := context.Background()
	open := func(id testIdentity) *membership.Manager {
		t.Helper()
		if paths[id.device] == "" {
			m, path, _ := openAuthority(t, id, "root")
			m.Close()
			paths[id.device] = path
		}
		dial := func(_ context.Context, pin membership.Authority) (net.Conn, error) {
			target := nodes[pin.DeviceID]
			if target == nil {
				return nil, errors.New("offline")
			}
			peer, err := id.derive(pin.ServerPublic)
			if err != nil {
				return nil, err
			}
			local, remote := net.Pipe()
			go target.ServeControl(remote, peer)
			return local, nil
		}
		m, err := membership.Open(paths[id.device], id.sender(), id.derive, dial)
		if err != nil {
			t.Fatal(err)
		}
		nodes[id.device] = m
		t.Cleanup(m.Close)
		return m
	}
	call := func(id testIdentity, op string, params any) error {
		_, err := nodes[id.device].Execute(ctx, membership.Request{V: membership.ProtocolVersion, Op: op, RequestID: "local", Params: mustJSON(t, params)})
		return err
	}
	project := func(id testIdentity, ids ...string) error {
		return call(id, "authority-set", membership.AuthoritySetParams{TailnetID: "root", DeviceIDs: ids})
	}
	join := func(from, to testIdentity, ids ...string) {
		t.Helper()
		open(to)
		peer, _ := from.derive(to.serverPub)
		if err := call(to, "replica-allow", map[string]any{"tailnetId": "root", "owner": from.owner, "peer": peer}); err != nil {
			t.Fatal(err)
		}
		if err := call(from, "replica-offer", map[string]any{"tailnetId": "root", "authority": to.authority(7448)}); err != nil {
			t.Fatal(err)
		}
		for _, id := range []testIdentity{to, from} {
			if err := project(id, ids...); err != nil {
				t.Fatalf("join %s: %v", id.device, err)
			}
		}
	}
	first := open(a)
	join(a, b, "a", "b")
	first.Close()
	delete(nodes, "a")
	join(b, c, "a", "b", "c")
	nodes["c"].Refresh(ctx)
	returning := open(a)
	if err := project(a, "a", "b", "c"); membership.Code(err) != "DEVICE_NOT_FOUND" {
		t.Fatalf("missing row: %v", err)
	}
	returning.Refresh(ctx)
	if err := project(a, "a", "b", "c"); err != nil {
		t.Fatalf("projection after refresh through b: %v", err)
	}
	returning.Refresh(ctx)
	for _, pair := range [][2]testIdentity{{a, c}, {c, a}, {a, b}, {b, a}} {
		from, to := pair[0], pair[1]
		derived, _ := from.derive(to.serverPub)
		if !nodes[to.device].Admits(derived) {
			t.Fatalf("%s does not admit %s", to.device, from.device)
		}
	}
	returning.Close()
	restored := open(a)
	peer, _ := c.derive(a.serverPub)
	if !restored.Admits(peer) || !restored.AllowsAddress(c.addr) {
		t.Fatal("member missing on restart")
	}
}

func TestFetchedRosterHandling(t *testing.T) {
	a, c := fixedIdentity("alice", "a", 11), fixedIdentity("alice", "c", 31)
	b, d := fixedIdentity("bob", "b", 21), fixedIdentity("dora", "d", 41)
	other := membership.Roster{TailnetID: "other", Authority: a.authority(7448), Revision: 1, LeaseSeconds: 300}
	organization := func(membership.Roster) membership.Roster { return other }
	source := func(r membership.Roster) membership.Roster {
		r.Authority = c.authority(7448)
		return r
	}
	for _, tt := range []struct {
		name   string
		device testIdentity
		space  string
		pins   []string
		answer func(membership.Roster) membership.Roster
	}{
		{"refresh, one", b, "", []string{"a"}, organization},
		{"refresh, several", b, "", []string{"a", "c"}, organization},
		{"refresh, several, source", b, "", []string{"a", "c"}, source},
		{"join, organization", d, "root", nil, organization},
		{"join, source", d, "root", nil, source},
		{"group, organization", b, "child", []string{"a"}, organization},
		{"group, source", b, "child", []string{"a", "c"}, source},
	} {
		t.Run(tt.name, func(t *testing.T) {
			n := replicas(t, nil, []testIdentity{a, c}, b)
			device := tt.device.device
			if n.nodes[device] == nil {
				n.open(tt.device)
			} else {
				n.run(device, "authority-set", map[string]any{"tailnetId": "root", "deviceIds": tt.pins})
			}
			n.run(device, "membership-init", membership.InitParams{OperationID: "other", TailnetID: "other", Authority: other.Authority,
				Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}})
			other.Members = nil
			for _, id := range []testIdentity{a, tt.device} {
				other.Members = append(other.Members, membership.Member{Owner: id.owner, DeviceID: id.device, MasterPublic: id.masterPub,
					ServerPublic: id.serverPub, ClientPublicByServer: map[string]string{}, Address: id.addr, State: "active", Revision: 1})
			}
			if err := n.nodes[device].ApplyRoster(other, time.Now().Add(-membership.Lease)); err != nil {
				t.Fatal(err)
			}
			op, params := "roster-fetch", any(membership.FetchParams{TailnetID: "root"})
			if tt.space != "" {
				op, params = "invite-redeem", n.invitation("a", tt.device, tt.space, tt.device.owner+"-sub", false)
			}
			ready := func(id string) bool {
				var s membership.Status
				data, err := n.call(device, "membership-status", membership.FetchParams{TailnetID: id})
				return err == nil && json.Unmarshal(data, &s) == nil && slices.ContainsFunc(s.Tailnets, func(s membership.TailnetStatus) bool { return s.TailnetID == id && s.MemberReady })
			}
			if ready("root") != (device == "b") {
				t.Fatal("unexpected state: setup")
			}
			before := readBytes(t, n.paths[device])
			n.answer = tt.answer
			if _, err := n.call(device, op, params); membership.Code(err) != "AUTHORITY_PIN_MISMATCH" {
				t.Errorf("unexpected result: %v", err)
			}
			if string(readBytes(t, n.paths[device])) != string(before) {
				t.Error("unexpected state: file")
			}
			if ready("root") || ready("other") {
				t.Error("unexpected state: status")
			}
			n.answer = nil
			n.run(device, op, params)
			if !ready("root") || ready("other") {
				t.Error("unexpected state: repeat")
			}
		})
	}
}
