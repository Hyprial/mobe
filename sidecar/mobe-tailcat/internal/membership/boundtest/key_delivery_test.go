package boundtest

import (
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
)

type deliveryPause struct {
	stage, device string
	reached       chan struct{}
	resume        chan struct{}
	once          sync.Once
	drop          bool
}

func (p *deliveryPause) at(stage, from, to string) bool {
	if p == nil || from != "b" || p.device != to || p.stage != stage {
		return false
	}
	drop := false
	p.once.Do(func() {
		close(p.reached)
		<-p.resume
		drop = p.drop
	})
	return drop
}

func TestSigningDeliveryFollowsCurrentAuthority(t *testing.T) {
	for _, tc := range []struct {
		name, stage, device string
	}{
		{"removed-before-next-dial", "reply", "a"},
		{"removed-during-dial", "dial", "d"},
		{"key-changed-during-dial", "dial", "d"},
		{"address-changed-during-dial", "dial", "d"},
		{"address-changed-before-reply", "reply", "d"},
		{"forgotten-during-dial", "dial", "d"},
		{"rebuilt-during-dial", "dial", "d"},
		{"rebuilt-before-reply", "reply", "d"},
		{"lease-expired", "dial", "d"},
		{"member-revoked", "dial", "d"},
		{"roster-unavailable", "dial", "d"},
		{"removed-before-reply", "reply", "d"},
		{"lost-reply", "reply", "d"},
		{"unchanged", "dial", "d"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a, d, b := newIdentity(t, "alice", "a"), newIdentity(t, "alice", "d"), newIdentity(t, "bob", "b")
			n := replicas(t, nil, []testIdentity{a, d}, b)
			key := signingKey("b", 2, 2)
			n.hand(key)
			if tc.name == "roster-unavailable" {
				n.offline["a"], n.offline["d"] = true, true
				n.refresh("b", 1)
				if n.count("b>a dial") != 1 || n.count("b>d dial") != 1 || !n.status("b").MemberReady {
					t.Fatal("failed roster fetch did not preserve membership")
				}
				n.offline["a"], n.offline["d"] = false, false
			}
			p := &deliveryPause{stage: tc.stage, device: tc.device, reached: make(chan struct{}), resume: make(chan struct{}), drop: tc.name == "lost-reply"}
			n.pause = p
			resume := sync.OnceFunc(func() { close(p.resume) })
			defer resume()
			done := make(chan struct{})
			go func() { defer close(done); n.refresh("b", 1) }()
			select {
			case <-p.reached:
			case <-done:
				t.Fatal("refresh missed the selected boundary")
			case <-time.After(5 * time.Second):
				t.Fatal("refresh did not reach the selected boundary")
			}
			set := func(ids ...string) {
				n.run("b", "authority-set", membership.AuthoritySetParams{TailnetID: "root", DeviceIDs: ids})
			}
			status := n.status("b")
			roster := membership.Roster{TailnetID: "root", Authority: a.authority(7448), Revision: status.Revision, Members: status.Members, LeaseSeconds: 300}
			apply := func(start time.Time) {
				if err := n.nodes["b"].ApplyRoster(roster, start); err != nil {
					t.Fatal(err)
				}
			}
			switch tc.name {
			case "lease-expired":
				apply(time.Now().Add(-membership.Lease))
			case "member-revoked":
				roster.Revision++
				for i, row := range roster.Members {
					if row.DeviceID == "b" {
						row.State, row.Address, row.ClientPublicByServer, row.Revision = "tombstone", "", map[string]string{}, roster.Revision
						roster.Members[i] = row
					}
				}
				apply(time.Now())
			case "address-changed-during-dial", "address-changed-before-reply":
				info := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: d.server.Public()}, RegionID: 2}
				roster.Revision++
				for i, row := range roster.Members {
					if row.DeviceID == "d" {
						roster.Members[i].Address = string(info.Addr())
						roster.Members[i].Revision = roster.Revision
					}
				}
				if err := n.nodes["a"].ApplyRoster(roster, time.Now()); err != nil {
					t.Fatal(err)
				}
				apply(time.Now())
			case "key-changed-during-dial":
				key = signingKey("b", 2, 3)
				n.hand(key)
			case "forgotten-during-dial", "rebuilt-during-dial", "rebuilt-before-reply":
				n.run("b", "tailnet-forget", membership.ForgetParams{OperationID: "forget", TailnetID: "root", Left: true})
				if tc.name != "forgotten-during-dial" {
					n.run("b", "membership-init", membership.InitParams{OperationID: "again", TailnetID: "root", Authority: roster.Authority,
						Members: []membership.Member{}, Migration: membership.Migration{Source: "new", Completed: true}})
					apply(time.Now())
					set("a", "d")
				}
			case "unchanged", "roster-unavailable", "lost-reply":
				apply(time.Now())
			default:
				set("a")
			}
			resume()
			select {
			case <-done:
			case <-time.After(5 * time.Second):
				t.Fatal("refresh did not finish")
			}
			const request = "b>d member-signing-key"
			if tc.name == "removed-before-next-dial" && n.count("b>d dial") != 0 {
				t.Fatal("dialed the removed authority")
			}
			accepted := tc.name == "unchanged" || tc.name == "roster-unavailable"
			sent := 0
			if tc.device == "d" && tc.stage == "reply" || accepted {
				sent = 1
			}
			if got := n.count(request); got != sent || (n.stored("d")["b"] != nil) != (sent == 1) {
				t.Fatalf("first delivery: %d requests, want %d", got, sent)
			}
			if tc.name == "forgotten-during-dial" {
				return
			}
			if tc.name == "member-revoked" || tc.name == "lease-expired" {
				if n.status("b").MemberReady {
					t.Fatal("delivery restored an invalid membership")
				}
				if tc.name == "member-revoked" {
					return
				}
				apply(time.Now())
			}
			if !n.status("b").MemberReady {
				t.Fatal("a stopped delivery invalidated membership")
			}
			set("a", "d")
			n.refresh("b", 1)
			if !accepted {
				sent++
			}
			if got := n.count(request); got != sent || n.stored("d")["b"]["publicKey"] != key.PublicKey {
				t.Fatalf("after refresh: %d requests, want %d with the current key", got, sent)
			}
		})
	}
}
