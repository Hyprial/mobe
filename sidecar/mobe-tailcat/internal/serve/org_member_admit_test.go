package serve

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
	"tailscale.com/types/key"
)

func TestMemberAdmitBrokerCorrelatedReplies(t *testing.T) {
	peer := key.NewNode().Public().String()
	params := membership.MemberAdmitParams{
		TailnetID: "root-space",
		SpaceID:   "sub-space",
		InviteID:  "inv-123",
		Owner:     "user:bob",
		DeviceID:  "bob-laptop",
		Peer:      peer,
	}

	t.Run("empty code admits", func(t *testing.T) {
		r, w := io.Pipe()
		defer r.Close()
		defer w.Close()
		broker := newMemberAdmitBroker(proto.NewWriter(w))

		done := make(chan error, 1)
		go func() {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			done <- broker.admit(ctx, params)
		}()

		line, err := bufio.NewReader(r).ReadBytes('\n')
		if err != nil {
			t.Fatal(err)
		}
		ev, err := proto.ParseEvent(bytes.TrimSpace(line))
		if err != nil {
			t.Fatalf("ParseEvent failed: %v\nline=%s", err, line)
		}
		if ev.Event != "org-member-admit" || ev.RequestID == "" {
			t.Fatalf("unexpected event: %+v", ev)
		}
		var got map[string]string
		if err := json.Unmarshal(ev.Data, &got); err != nil {
			t.Fatal(err)
		}
		if len(got) != 6 || got["tailnetId"] != "root-space" || got["spaceId"] != "sub-space" ||
			got["inviteId"] != "inv-123" || got["owner"] != "user:bob" ||
			got["deviceId"] != "bob-laptop" || got["peer"] != peer {
			t.Fatalf("unexpected org-member-admit data: %+v", got)
		}

		reply, _ := json.Marshal(map[string]any{
			"v":         proto.Version,
			"op":        "org-member-admitted",
			"requestId": ev.RequestID,
			"code":      "",
		})
		if !broker.consume(reply) {
			t.Fatal("broker did not consume org-member-admitted")
		}
		if err := <-done; err != nil {
			t.Fatalf("admit returned error on empty code: %v", err)
		}
	})

	t.Run("non-empty code propagates error", func(t *testing.T) {
		r, w := io.Pipe()
		defer r.Close()
		defer w.Close()
		broker := newMemberAdmitBroker(proto.NewWriter(w))

		done := make(chan error, 1)
		go func() {
			ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
			defer cancel()
			done <- broker.admit(ctx, params)
		}()

		line, err := bufio.NewReader(r).ReadBytes('\n')
		if err != nil {
			t.Fatal(err)
		}
		ev, err := proto.ParseEvent(bytes.TrimSpace(line))
		if err != nil {
			t.Fatal(err)
		}
		reply, _ := json.Marshal(map[string]any{
			"v":         proto.Version,
			"op":        "org-member-admitted",
			"requestId": ev.RequestID,
			"code":      "MEMBER_CONFLICT",
		})
		if !broker.consume(reply) {
			t.Fatal("broker did not consume org-member-admitted")
		}
		if err := <-done; membership.Code(err) != "MEMBER_CONFLICT" {
			t.Fatalf("got %v, want MEMBER_CONFLICT", err)
		}
	})

	t.Run("malformed replies fail closed", func(t *testing.T) {
		cases := []struct {
			name string
			make func(reqID string) string
		}{
			{"wrong version", func(id string) string { return `{"v":6,"op":"org-member-admitted","requestId":"` + id + `","code":""}` }},
			{"missing code", func(id string) string { return `{"v":7,"op":"org-member-admitted","requestId":"` + id + `"}` }},
			{"null code", func(id string) string {
				return `{"v":7,"op":"org-member-admitted","requestId":"` + id + `","code":null}`
			}},
			{"extra field", func(id string) string {
				return `{"v":7,"op":"org-member-admitted","requestId":"` + id + `","code":"","extra":1}`
			}},
			{"duplicate key", func(id string) string {
				return `{"v":7,"op":"org-member-admitted","requestId":"` + id + `","code":"BAD","code":""}`
			}},
			{"unsafe code", func(id string) string {
				return `{"v":7,"op":"org-member-admitted","requestId":"` + id + `","code":"bad code with spaces"}`
			}},
		}
		for _, tc := range cases {
			t.Run(tc.name, func(t *testing.T) {
				r, w := io.Pipe()
				defer r.Close()
				defer w.Close()
				broker := newMemberAdmitBroker(proto.NewWriter(w))

				done := make(chan error, 1)
				go func() {
					ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
					defer cancel()
					done <- broker.admit(ctx, params)
				}()

				line, err := bufio.NewReader(r).ReadBytes('\n')
				if err != nil {
					t.Fatal(err)
				}
				ev, err := proto.ParseEvent(bytes.TrimSpace(line))
				if err != nil {
					t.Fatal(err)
				}
				if !broker.consume([]byte(tc.make(ev.RequestID))) {
					t.Fatal("broker did not consume malformed org-member-admitted")
				}
				if err := <-done; membership.Code(err) != "AUTHORITY_UNREACHABLE" {
					t.Fatalf("%s: got %v, want AUTHORITY_UNREACHABLE", tc.name, err)
				}
			})
		}
	})

	t.Run("broker close unblocks pending admit fail-closed", func(t *testing.T) {
		r, w := io.Pipe()
		defer r.Close()
		defer w.Close()
		broker := newMemberAdmitBroker(proto.NewWriter(w))
		done := make(chan error, 1)
		go func() {
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			done <- broker.admit(ctx, params)
		}()
		line, err := bufio.NewReader(r).ReadBytes('\n')
		if err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(string(line), `"org-member-admit"`) {
			t.Fatalf("unexpected line: %s", line)
		}
		broker.close()
		select {
		case err := <-done:
			if membership.Code(err) != "AUTHORITY_UNREACHABLE" {
				t.Fatalf("got %v, want AUTHORITY_UNREACHABLE", err)
			}
		case <-time.After(time.Second):
			t.Fatal("broker.close did not unblock pending admit")
		}
	})
}

func waitEvent(t *testing.T, s *session, predicate func(proto.Event) bool) proto.Event {
	t.Helper()
	deadline := time.After(30 * time.Second)
	for {
		select {
		case ev := <-s.events:
			if predicate(ev) {
				return ev
			}
		case <-deadline:
			t.Fatal("timed out waiting for expected event")
		}
	}
}

func TestInviteV3RedeemCallbackEndToEndThroughServe(t *testing.T) {
	relay := labrelay.Start(t)
	derp := relay.Config()
	derpMap := map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}

	startNode := func(owner, device string) (*session, string, proto.Event) {
		dir := t.TempDir()
		if err := os.Chmod(dir, 0700); err != nil {
			t.Fatal(err)
		}
		keyFile := filepath.Join(dir, "dev.key")
		if _, err := keys.Generate(keyFile, false); err != nil {
			t.Fatal(err)
		}
		s := startSession(t)
		s.expect(t, "hello")
		up := upFields(dir, keyFile)
		up["owner"] = owner
		up["deviceId"] = device
		up["derp"] = derpMap
		sendMap(t, s, up)
		s.expect(t, "state")
		running := s.expect(t, "state")
		addr, err := os.ReadFile(filepath.Join(dir, "dev.addr"))
		if err != nil {
			t.Fatal(err)
		}
		return s, strings.TrimSpace(string(addr)), running
	}

	auth, authAddr, authRunning := startNode("alice", "alice-dev")
	joiner, _, _ := startNode("bob", "bob-dev")

	authRecord := membership.Authority{
		Owner:        "alice",
		DeviceID:     "alice-dev",
		MasterPublic: authRunning.ClientPublic,
		ServerPublic: authRunning.ServerPublic,
		Address:      authAddr,
		ControlPort:  7448,
	}
	sendMap(t, auth, map[string]any{
		"v": 7, "op": "membership-init", "requestId": "init-1",
		"params": membership.InitParams{
			OperationID: "init-op",
			TailnetID:   "tn-root",
			Authority:   authRecord,
			Migration:   membership.Migration{Source: "new", SourceDigest: "", Completed: true},
			Members: []membership.Member{{
				Owner: "alice", DeviceID: "alice-dev",
				MasterPublic: authRunning.ClientPublic, ServerPublic: authRunning.ServerPublic,
				ClientPublicByServer: map[string]string{}, Address: authAddr, State: "active", Revision: 1,
			}},
		},
	})
	initRes := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "init-1" })
	if initRes.Event != "membership-result" {
		t.Fatalf("init failed: %+v", initRes)
	}

	sendMap(t, auth, map[string]any{
		"v": 7, "op": "invite-create", "requestId": "cancel-create",
		"params": membership.CreateParams{OperationID: "grant", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli()},
	})
	grant := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "cancel-create" })
	var unused struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if grant.Event != "membership-result" || json.Unmarshal(grant.Data, &unused) != nil || unused.Invite.InviteID == "" {
		t.Fatalf("issue before withdrawal: %s", grant.Code)
	}
	cancel := map[string]any{
		"v": 7, "op": "invite-withdraw", "requestId": "cancel",
		"params": membership.WithdrawParams{OperationID: "withdraw", TailnetID: "tn-root", InviteID: unused.Invite.InviteID, Generation: "grant"},
	}
	sendMap(t, joiner, cancel)
	denied := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "cancel" })
	if denied.Event != "error" || denied.Code != "AUTHORITY_REQUIRED" {
		t.Fatalf("non-issuer withdrawal: %s %s", denied.Event, denied.Code)
	}
	sendMap(t, auth, cancel)
	withdrawn := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "cancel" })
	if withdrawn.Event != "membership-result" || withdrawn.Op != "invite-withdraw" || membership.ValidateResult(withdrawn.Op, withdrawn.Data) != nil {
		t.Fatalf("issuer withdrawal: %s %s", withdrawn.Event, withdrawn.Code)
	}
	sendMap(t, joiner, map[string]any{
		"v": 7, "op": "invite-redeem", "requestId": "after-cancel",
		"params": membership.RedeemParams{OperationID: "use-cancelled", Invite: unused.Invite},
	})
	refused := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "after-cancel" })
	if refused.Event != "error" || refused.Code != "INVITE_INVALID" {
		t.Fatalf("redeem after withdrawal: %s %s", refused.Event, refused.Code)
	}

	sendMap(t, auth, map[string]any{
		"v": 7, "op": "invite-create", "requestId": "inv-1",
		"params": membership.CreateParams{
			OperationID: "create-op",
			TailnetID:   "tn-root",
			SpaceID:     "tn-root",
			ExpiresAtMs: time.Now().Add(20 * time.Minute).UnixMilli(),
		},
	})
	invRes := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "inv-1" })
	if invRes.Event != "membership-result" {
		t.Fatalf("invite-create failed: %+v", invRes)
	}
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(invRes.Data, &created); err != nil {
		t.Fatal(err)
	}

	sendMap(t, joiner, map[string]any{
		"v": 7, "op": "invite-redeem", "requestId": "red-fail",
		"params": membership.RedeemParams{OperationID: "redeem-op", Invite: created.Invite},
	})
	admit1 := waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "org-member-admit" })
	var admitData membership.MemberAdmitParams
	if err := json.Unmarshal(admit1.Data, &admitData); err != nil {
		t.Fatal(err)
	}
	if admitData.TailnetID != "tn-root" || admitData.SpaceID != "tn-root" || admitData.InviteID != created.Invite.InviteID ||
		admitData.Owner != "bob" || admitData.DeviceID != "bob-dev" || !strings.HasPrefix(admitData.Peer, "nodekey:") {
		t.Fatalf("unexpected org-member-admit payload: %+v", admitData)
	}
	sendMap(t, auth, map[string]any{
		"v": 7, "op": "org-member-admitted", "requestId": admit1.RequestID, "code": "STORAGE_UNAVAILABLE",
	})
	failed := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "red-fail" })
	if failed.Event != "error" || failed.Code != "STORAGE_UNAVAILABLE" {
		t.Fatalf("failed callback result = %+v, want STORAGE_UNAVAILABLE", failed)
	}

	sendMap(t, joiner, map[string]any{
		"v": 7, "op": "invite-redeem", "requestId": "red-ok",
		"params": membership.RedeemParams{OperationID: "redeem-op", Invite: created.Invite},
	})
	admit2 := waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "org-member-admit" })
	sendMap(t, auth, map[string]any{
		"v": 7, "op": "org-member-admitted", "requestId": admit2.RequestID, "code": "",
	})
	okRes := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "red-ok" })
	if okRes.Event != "membership-result" {
		t.Fatalf("retry redeem failed: %+v", okRes)
	}

	sendMap(t, joiner, map[string]any{
		"v": 7, "op": "invite-redeem", "requestId": "red-replay",
		"params": membership.RedeemParams{OperationID: "redeem-op", Invite: created.Invite},
	})
	replayRes := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "red-replay" })
	if replayRes.Event != "membership-result" || string(replayRes.Data) != string(okRes.Data) {
		t.Fatalf("replay failed: %+v", replayRes)
	}

	sendMap(t, joiner, map[string]any{"v": 7, "op": "down"})
	waitEvent(t, joiner, func(e proto.Event) bool { return e.Event == "exited" })
	sendMap(t, auth, map[string]any{"v": 7, "op": "down"})
	waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "exited" })
}

func TestZeroWriteWhitelistMappingOverStdio(t *testing.T) {
	relay := labrelay.Start(t)
	derp := relay.Config()
	derpMap := map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}

	startNode := func(owner, device string) (*session, string, proto.Event) {
		dir := t.TempDir()
		if err := os.Chmod(dir, 0700); err != nil {
			t.Fatal(err)
		}
		keyFile := filepath.Join(dir, "dev.key")
		if _, err := keys.Generate(keyFile, false); err != nil {
			t.Fatal(err)
		}
		s := startSession(t)
		s.expect(t, "hello")
		up := upFields(dir, keyFile)
		up["owner"] = owner
		up["deviceId"] = device
		up["derp"] = derpMap
		sendMap(t, s, up)
		s.expect(t, "state")
		running := s.expect(t, "state")
		addr, err := os.ReadFile(filepath.Join(dir, "dev.addr"))
		if err != nil {
			t.Fatal(err)
		}
		return s, strings.TrimSpace(string(addr)), running
	}

	auth, authAddr, authRunning := startNode("alice", "alice-dev")
	bob, _, _ := startNode("bob", "bob-dev")
	carol, _, _ := startNode("carol", "carol-dev")

	authRecord := membership.Authority{
		Owner:        "alice",
		DeviceID:     "alice-dev",
		MasterPublic: authRunning.ClientPublic,
		ServerPublic: authRunning.ServerPublic,
		Address:      authAddr,
		ControlPort:  7448,
	}
	sendMap(t, auth, map[string]any{
		"v": 7, "op": "membership-init", "requestId": "init-zw",
		"params": membership.InitParams{
			OperationID: "init-zw-op",
			TailnetID:   "tn-zw",
			Authority:   authRecord,
			Migration:   membership.Migration{Source: "new", SourceDigest: "", Completed: true},
			Members: []membership.Member{{
				Owner: "alice", DeviceID: "alice-dev",
				MasterPublic: authRunning.ClientPublic, ServerPublic: authRunning.ServerPublic,
				ClientPublicByServer: map[string]string{}, Address: authAddr, State: "active", Revision: 1,
			}},
		},
	})
	if res := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "init-zw" }); res.Event != "membership-result" {
		t.Fatalf("init failed: %+v", res)
	}

	sendMap(t, auth, map[string]any{
		"v": 7, "op": "invite-create", "requestId": "inv-zw",
		"params": membership.CreateParams{
			OperationID: "create-zw",
			TailnetID:   "tn-zw",
			SpaceID:     "tn-zw",
			ExpiresAtMs: time.Now().Add(20 * time.Minute).UnixMilli(),
		},
	})
	invRes := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "inv-zw" })
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(invRes.Data, &created); err != nil {
		t.Fatal(err)
	}

	whitelist := []struct {
		internalCode string
		externalCode string
	}{
		{"NO_WRITE_MEMBER_CONFLICT", "MEMBER_CONFLICT"},
		{"NO_WRITE_ORG_ACTION_NOT_AUTHORIZED", "ORG_ACTION_NOT_AUTHORIZED"},
		{"NO_WRITE_INVITE_INVALID", "INVITE_INVALID"},
		{"NO_WRITE_AUTHORITY_REQUIRED", "AUTHORITY_REQUIRED"},
	}
	for _, tc := range whitelist {
		reqID := "bob-" + tc.internalCode
		sendMap(t, bob, map[string]any{
			"v": 7, "op": "invite-redeem", "requestId": reqID,
			"params": membership.RedeemParams{OperationID: "op-" + tc.internalCode, Invite: created.Invite},
		})
		admit := waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "org-member-admit" })
		sendMap(t, auth, map[string]any{
			"v": 7, "op": "org-member-admitted", "requestId": admit.RequestID, "code": tc.internalCode,
		})
		res := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == reqID })
		if res.Event != "error" || res.Code != tc.externalCode || strings.Contains(res.Code, "NO_WRITE_") {
			t.Fatalf("%s over stdio -> %+v, want %s without NO_WRITE_ leak", tc.internalCode, res, tc.externalCode)
		}
	}

	sendMap(t, carol, map[string]any{
		"v": 7, "op": "invite-redeem", "requestId": "carol-ok",
		"params": membership.RedeemParams{OperationID: "op-carol-ok", Invite: created.Invite},
	})
	admitCarol := waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "org-member-admit" })
	sendMap(t, auth, map[string]any{
		"v": 7, "op": "org-member-admitted", "requestId": admitCarol.RequestID, "code": "",
	})
	if res := waitEvent(t, carol, func(e proto.Event) bool { return e.RequestID == "carol-ok" }); res.Event != "membership-result" {
		t.Fatalf("carol redeem after whitelist releases failed: %+v", res)
	}

	sendMap(t, auth, map[string]any{
		"v": 7, "op": "invite-create", "requestId": "inv-unk",
		"params": membership.CreateParams{
			OperationID: "create-unk",
			TailnetID:   "tn-zw",
			SpaceID:     "tn-zw",
			ExpiresAtMs: time.Now().Add(20 * time.Minute).UnixMilli(),
		},
	})
	invUnkRes := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "inv-unk" })
	var createdUnk struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(invUnkRes.Data, &createdUnk); err != nil {
		t.Fatal(err)
	}
	sendMap(t, bob, map[string]any{
		"v": 7, "op": "invite-redeem", "requestId": "bob-unk",
		"params": membership.RedeemParams{OperationID: "op-bob-unk", Invite: createdUnk.Invite},
	})
	admitUnk := waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "org-member-admit" })
	sendMap(t, auth, map[string]any{
		"v": 7, "op": "org-member-admitted", "requestId": admitUnk.RequestID, "code": "NO_WRITE_UNKNOWN",
	})
	if res := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "bob-unk" }); res.Event != "error" || res.Code != "NO_WRITE_UNKNOWN" {
		t.Fatalf("unknown code over stdio -> %+v, want NO_WRITE_UNKNOWN", res)
	}
	sendMap(t, carol, map[string]any{
		"v": 7, "op": "invite-redeem", "requestId": "carol-blocked",
		"params": membership.RedeemParams{OperationID: "op-carol-blocked", Invite: createdUnk.Invite},
	})
	if res := waitEvent(t, carol, func(e proto.Event) bool { return e.RequestID == "carol-blocked" }); res.Event != "error" || res.Code != "INVITE_CONSUMED" {
		t.Fatalf("carol after unknown code -> %+v, want INVITE_CONSUMED", res)
	}

	for _, s := range []*session{carol, bob, auth} {
		sendMap(t, s, map[string]any{"v": 7, "op": "down"})
		waitEvent(t, s, func(e proto.Event) bool { return e.Event == "exited" })
	}
}
