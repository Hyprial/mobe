package serve

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"maps"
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

func TestApprovedDeviceRedemptionThroughServe(t *testing.T) {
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
	joiner, _, joinerRunning := startNode("bob", "bob-dev")
	sendMap(t, joiner, map[string]any{"v": proto.Version, "op": "derive-client-key", "requestId": "derive", "serverPublic": authRunning.ServerPublic})
	derived := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "derive" })
	if derived.Event != "client-key-derived" || derived.ClientPublic == "" {
		t.Fatal("missing device key")
	}

	authRecord := membership.Authority{
		Owner:        "alice",
		DeviceID:     "alice-dev",
		MasterPublic: authRunning.ClientPublic,
		ServerPublic: authRunning.ServerPublic,
		Address:      authAddr,
		ControlPort:  7448,
	}
	sendMap(t, auth, map[string]any{
		"v": proto.Version, "op": "membership-init", "requestId": "init-1",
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
		"v": proto.Version, "op": "invite-create", "requestId": "inv-1",
		"params": membership.CreateParams{
			OperationID: "create-op", BoundOwner: "bob", BoundSubject: "uid-bob", BoundClientPublic: derived.ClientPublic,
			TailnetID:   "tn-root",
			SpaceID:     "tn-root",
			ExpiresAtMs: time.Now().Add(20 * time.Minute).UnixMilli(),
		},
	})
	invRes := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "inv-1" })
	if invRes.Event != "membership-result" {
		t.Fatalf("invite-create failed: %s", invRes.Code)
	}
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(invRes.Data, &created); err != nil {
		t.Fatal(err)
	}

	sendMap(t, joiner, map[string]any{"v": proto.Version, "op": "invite-redeem", "requestId": "red-ok", "params": membership.RedeemParams{OperationID: "redeem-op", Invite: created.Invite}})
	okRes := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "red-ok" })
	if okRes.Event != "membership-result" {
		t.Fatalf("device redeem failed: %s", okRes.Code)
	}

	sendMap(t, joiner, map[string]any{
		"v": proto.Version, "op": "invite-redeem", "requestId": "red-replay",
		"params": membership.RedeemParams{OperationID: "redeem-op", Invite: created.Invite},
	})
	replayRes := waitEvent(t, joiner, func(e proto.Event) bool { return e.RequestID == "red-replay" })
	if replayRes.Event != "membership-result" || string(replayRes.Data) != string(okRes.Data) {
		t.Fatalf("replay failed: %+v", replayRes)
	}

	sendMap(t, auth, map[string]any{
		"v": proto.Version, "op": "invite-create", "requestId": "inv-withdraw",
		"params": membership.CreateParams{
			OperationID: "create-op-withdraw", TailnetID: "tn-root", SpaceID: "tn-other",
			ExpiresAtMs: time.Now().Add(20 * time.Minute).UnixMilli(),
		},
	})
	withdrawInviteEvent := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "inv-withdraw" })
	var withdrawInvite struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if withdrawInviteEvent.Event != "membership-result" || json.Unmarshal(withdrawInviteEvent.Data, &withdrawInvite) != nil {
		t.Fatalf("second invite-create failed: %+v", withdrawInviteEvent)
	}
	withdrawParams := membership.WithdrawParams{
		OperationID: "withdraw-op", TailnetID: "tn-root", InviteID: withdrawInvite.Invite.InviteID, Generation: "create-op-withdraw",
	}
	sendMap(t, auth, map[string]any{"v": proto.Version, "op": "invite-withdraw", "requestId": "withdraw-1", "params": withdrawParams})
	withdrawEvent := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "withdraw-1" })
	var withdrawn membership.WithdrawResult
	if withdrawEvent.Event != "membership-result" || withdrawEvent.Op != "invite-withdraw" || json.Unmarshal(withdrawEvent.Data, &withdrawn) != nil ||
		withdrawn != (membership.WithdrawResult{
			TailnetID: "tn-root", SpaceID: "tn-other", InviteID: withdrawInvite.Invite.InviteID,
			Generation: "create-op-withdraw", State: membership.InviteStateWithdrawn, Withdrawn: true,
		}) {
		t.Fatalf("withdraw receipt did not match request: %+v %+v", withdrawEvent, withdrawn)
	}
	sendMap(t, auth, map[string]any{"v": proto.Version, "op": "invite-withdraw", "requestId": "withdraw-retry", "params": withdrawParams})
	withdrawReplay := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "withdraw-retry" })
	if withdrawReplay.Event != "membership-result" || withdrawReplay.Op != "invite-withdraw" || string(withdrawReplay.Data) != string(withdrawEvent.Data) {
		t.Fatalf("withdraw receipt replay differed: %+v", withdrawReplay)
	}

	sendMap(t, auth, map[string]any{"v": proto.Version, "op": "invite-decisions", "requestId": "decisions", "params": membership.DecisionsParams{TailnetID: "tn-root"}})
	page := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "decisions" })
	var listed membership.InviteDecisionsResult
	if page.Event != "membership-result" || json.Unmarshal(page.Data, &listed) != nil || len(listed.Decisions) != 2 || listed.Next != "" {
		t.Fatal("missing committed admission or withdrawal", page.Code)
	}
	states := make(map[string]membership.InviteDecision, len(listed.Decisions))
	for _, decision := range listed.Decisions {
		states[decision.InviteID] = decision
	}
	d := states[created.Invite.InviteID]
	if d.Generation != "create-op" || d.State != "redeemed" || d.Peer != derived.ClientPublic || d.DeviceID != "bob-dev" || d.Owner != "bob" || d.BoundSubject != "uid-bob" || d.SpaceID != "tn-root" || d.TailnetID != "tn-root" {
		t.Fatal("incorrect admission binding")
	}
	wd := states[withdrawInvite.Invite.InviteID]
	if wd.Generation != "create-op-withdraw" || wd.State != membership.InviteStateWithdrawn || wd.TailnetID != "tn-root" || wd.SpaceID != "tn-other" {
		t.Fatal("withdrawal was not committed in decision page")
	}
	t.Run("DM", func(t *testing.T) {
		var roster membership.Roster
		if err := json.Unmarshal(okRes.Data, &roster); err != nil {
			t.Fatal(err)
		}
		testDMThroughServe(t, auth, joiner, authRunning, joinerRunning, roster.Revision)
	})
	sendMap(t, joiner, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, joiner, func(e proto.Event) bool { return e.Event == "exited" })
	sendMap(t, auth, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "exited" })
}

func testDMThroughServe(t *testing.T, auth, joiner *session, a, b proto.Event, revision uint64) {
	request := func(s *session, id, op string, params any, success bool) map[string]any {
		t.Helper()
		sendMap(t, s, map[string]any{"v": proto.Version, "requestId": id, "op": op, "params": params})
		ev := waitEvent(t, s, func(e proto.Event) bool { return e.RequestID == id })
		if ev.Op != op {
			t.Fatalf("%s lost op correlation", id)
		}
		if !success {
			if ev.Event != "error" || ev.Code == "" || len(ev.Data) != 0 || strings.Contains(ev.Message, "private") {
				t.Fatalf("%s did not fail closed", id)
			}
			return nil
		}
		var out map[string]any
		if ev.Event != "membership-result" || json.Unmarshal(ev.Data, &out) != nil {
			t.Fatalf("%s failed with %s", id, ev.Code)
		}
		return out
	}
	scope := func(self, peer proto.Event, peerID, purpose string) map[string]any {
		return map[string]any{"tailnetId": "tn-root", "spaceId": "tn-root", "revision": "snapshot-1", "tailnetRevision": revision,
			"peerDeviceId": peerID, "purpose": purpose, "selfMasterPublic": self.ClientPublic, "selfServerPublic": self.ServerPublic,
			"peerMasterPublic": peer.ClientPublic, "peerServerPublic": peer.ServerPublic}
	}
	body := []byte("private-test-body")
	digest := sha256.Sum256(body)
	binding := map[string]any{"senderUid": "u.uid-a", "recipientUid": "u.uid-bob", "senderDeviceId": "alice-dev", "recipientDeviceId": "bob-dev",
		"messageId": "private-id", "conversationId": "private-conversation", "digest": hex.EncodeToString(digest[:])}
	seal := scope(a, b, "bob-dev", "body")
	seal["binding"], seal["payload"] = binding, base64.RawURLEncoding.EncodeToString(body)
	out := request(auth, "body", "dm-seal", seal, true)
	ct, ok := out["ciphertext"].(string)
	if !ok || len(out) != 1 || ct == "" || strings.Contains(ct, "private") {
		t.Fatal("expected opaque ciphertext only")
	}
	open := scope(b, a, "alice-dev", "body")
	open["ciphertext"] = ct
	opened := request(joiner, "read", "dm-open", open, true)
	if len(opened) != 2 || !maps.Equal(opened["binding"].(map[string]any), binding) || opened["payload"] != seal["payload"] {
		t.Fatal("body or binding changed")
	}
	raw, err := base64.RawURLEncoding.DecodeString(ct)
	if err != nil || len(raw) == 0 {
		t.Fatal("invalid box")
	}
	raw[len(raw)-1] ^= 1
	other := key.NewNode().Public().String()
	for k, v := range map[string]any{"spaceId": "other", "revision": "old", "tailnetRevision": revision - 1, "purpose": "receipt", "peerDeviceId": "third",
		"peerMasterPublic": other, "peerServerPublic": other, "selfMasterPublic": other, "selfServerPublic": other,
		"ciphertext": base64.RawURLEncoding.EncodeToString(raw)} {
		changed := maps.Clone(open)
		changed[k] = v
		request(joiner, "bad-"+k, "dm-open", changed, false)
	}
	wrong := maps.Clone(seal)
	wrongBinding := maps.Clone(binding)
	wrongBinding["recipientDeviceId"] = "third"
	wrong["binding"] = wrongBinding
	request(auth, "wrong-recipient", "dm-seal", wrong, false)
	receipt := scope(b, a, "alice-dev", "receipt")
	receipt["binding"], receipt["payload"] = binding, ""
	ack := request(joiner, "ack", "dm-seal", receipt, true)
	check := scope(a, b, "bob-dev", "receipt")
	check["ciphertext"] = ack["ciphertext"]
	verified := request(auth, "verify", "dm-open", check, true)
	if verified["payload"] != "" || !maps.Equal(verified["binding"].(map[string]any), binding) {
		t.Fatal("receipt changed")
	}
	check["purpose"] = "body"
	request(auth, "wrong-purpose", "dm-open", check, false)
	check["purpose"] = "receipt"
	request(auth, "remove", "member-revoke", membership.RevokeParams{OperationID: "remove-peer", TailnetID: "tn-root", DeviceIDs: []string{"bob-dev"}, ExpectedRevision: revision, Confirmed: true, Reason: "revocation test"}, true)
	request(auth, "stale", "dm-open", check, false)
	check["tailnetRevision"], seal["tailnetRevision"] = revision+1, revision+1
	request(auth, "revoked-ack", "dm-open", check, false)
	request(auth, "revoked-body", "dm-seal", seal, false)
}
