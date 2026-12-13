package serve

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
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
	joiner, _, _ := startNode("bob", "bob-dev")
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
	sendMap(t, joiner, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, joiner, func(e proto.Event) bool { return e.Event == "exited" })
	sendMap(t, auth, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "exited" })
}
