package boundtest

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"path/filepath"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

func TestMemberRequestsComeFromTheirOwnDevice(t *testing.T) {
	a, member, other := newIdentity(t, "alice", "a"), newIdentity(t, "bob", "b"), newIdentity(t, "carol", "c")
	own, _ := member.derive(a.serverPub)
	another, _ := other.derive(a.serverPub)
	announcements := 0
	announce := func(key string) any {
		announcements++
		return membership.AnnounceParams{OperationID: fmt.Sprintf("announce-%d", announcements), TailnetID: "root", Address: member.addr, ClientPublicByServer: map[string]string{a.serverPub: key}}
	}
	leave := func(revision uint64) any {
		return membership.RevokeParams{OperationID: "leave", TailnetID: "root", DeviceIDs: []string{"b"}, ExpectedRevision: revision, Confirmed: true, Reason: "left"}
	}
	fetch := membership.FetchParams{TailnetID: "root"}
	type step struct {
		op, peer string
		params   any
		code     string
	}
	for name, tt := range map[string]struct {
		recorded bool
		steps    []step
		admitted bool
		notes    int
	}{
		"recorded device": {true, []step{
			{"roster-fetch", own, fetch, ""}, {"member-announce", own, announce(own), ""},
		}, true, 0},
		"recorded device leaves and repeats the request": {true, []step{
			{"member-revoke", own, leave(2), ""}, {"member-revoke", own, leave(2), ""},
		}, false, 0},
		"key mismatch": {true, []step{
			{"roster-fetch", another, fetch, "MEMBER_CONFLICT"}, {"roster-fetch", "", fetch, "MEMBER_CONFLICT"},
			{"member-announce", another, announce(another), "MEMBER_CONFLICT"},
			{"member-revoke", another, leave(2), "MEMBER_CONFLICT"},
		}, true, 0},
		"imported row": {false, []step{
			{"roster-fetch", own, fetch, ""}, {"roster-fetch", own, fetch, ""}, {"member-announce", own, announce(own), ""},
			{"roster-fetch", own, fetch, ""}, {"roster-fetch", another, fetch, "MEMBER_CONFLICT"},
		}, true, 1},
		"imported row leaves": {false, []step{{"member-revoke", own, leave(1), ""}}, false, 1},
	} {
		t.Run(name, func(t *testing.T) {
			m, err := membership.Open(filepath.Join(t.TempDir(), "private", "membership.json"), a.sender(), a.derive, nil)
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(m.Close)
			rows := []membership.Member{}
			for _, id := range []testIdentity{a, member} {
				rows = append(rows, membership.Member{Owner: id.owner, DeviceID: id.device, MasterPublic: id.masterPub, ServerPublic: id.serverPub, Address: id.addr, ClientPublicByServer: map[string]string{}, State: "active", Revision: 1})
			}
			if _, err := m.Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: "membership-init", RequestID: "init", Params: mustJSON(t, membership.InitParams{
				TailnetID: "root", OperationID: "init", Authority: a.authority(7448), Members: rows,
				Migration: membership.Migration{Source: "directory-0.5.5", SourceDigest: "x", Completed: true}})}); err != nil {
				t.Fatal(err)
			}
			sender := member.sender()
			send := func(s step) string {
				t.Helper()
				local, remote := net.Pipe()
				defer local.Close()
				_ = local.SetDeadline(time.Now().Add(5 * time.Second))
				go m.ServeControl(remote, s.peer)
				if err := json.NewEncoder(local).Encode(membership.Request{V: membership.PeerVersion, Op: s.op, RequestID: "r", Params: mustJSON(t, s.params), Sender: &sender}); err != nil {
					t.Fatal(err)
				}
				var reply membership.Response
				if err := json.NewDecoder(local).Decode(&reply); err != nil {
					t.Fatal(err)
				}
				return reply.Code
			}
			if tt.recorded {
				if code := send(step{"member-announce", own, announce(own), ""}); code != "" {
					t.Fatalf("setup: %s", code)
				}
			}
			notes := 0
			m.SetLog(func(string, ...any) { notes++ })
			for i, s := range tt.steps {
				if code := send(s); code != s.code {
					t.Fatalf("step %d %s: code %q, want %q", i, s.op, code, s.code)
				}
			}
			if got := m.Admits(own); got != tt.admitted {
				t.Fatalf("member admitted = %v", got)
			}
			if m.Admits(another) {
				t.Fatal("another device was admitted")
			}
			if notes != tt.notes {
				t.Fatalf("notes = %d, want %d", notes, tt.notes)
			}
		})
	}
}

func TestRetiredOrgAdmissionFetch(t *testing.T) {
	sender := newIdentity(t, "bob", "b").sender()
	for _, remote := range []bool{false, true} {
		r := membership.Request{V: membership.ProtocolVersion, Op: "dm-roster", RequestID: "test", Params: mustJSON(t, map[string]string{"tailnetId": "tn", "spaceId": "child"})}
		if remote {
			r.V, r.Sender = membership.PeerVersion, &sender
		}
		if _, err := membership.Parse(mustJSON(t, r), remote); err != nil {
			t.Fatalf("remote=%v valid roster rejected: %v", remote, err)
		}
		r.Op = "org-admission-fetch"
		if _, err := membership.Parse(mustJSON(t, r), remote); membership.Code(err) != "BAD_REQUEST" {
			t.Errorf("remote=%v retired fetch returned %v", remote, err)
		}
		r.Op, r.Params = "dm-roster", mustJSON(t, map[string]string{"tailnetId": "tn"})
		if _, err := membership.Parse(mustJSON(t, r), remote); membership.Code(err) != "BAD_REQUEST" {
			t.Errorf("remote=%v missing roster space returned %v", remote, err)
		}
	}
	data := []byte(`{"tailnetId":"tn","spaceId":"child","authorityDeviceId":"a","description":{}}`)
	if membership.IsOp("org-admission-fetch") || membership.ValidateResult("org-admission-fetch", data) == nil {
		t.Fatal("retired operation or result is still registered")
	}
}
