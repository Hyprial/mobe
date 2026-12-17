package boundtest

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"path/filepath"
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
