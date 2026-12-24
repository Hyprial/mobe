package dmrostertest

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
)

func TestDeviceAdmittedWithoutAnAccountIsLeftToTheDaemon(t *testing.T) {
	relay := labrelay.Start(t)
	auth, peer := start(t, relay, "founder"), start(t, relay, "joiner")
	pin := auth.self
	auth.request(t, "membership-init", "start", membership.InitParams{
		OperationID: "start", TailnetID: "root", Authority: pin, Migration: membership.Migration{Source: "new", Completed: true},
		Members: []membership.Member{{Owner: pin.Owner, DeviceID: pin.DeviceID, MasterPublic: pin.MasterPublic, ServerPublic: pin.ServerPublic, ClientPublicByServer: map[string]string{}, Address: pin.Address, State: "active", Revision: 1}},
	})
	auth.expect(t, "membership-result", "start")
	auth.request(t, "invite-create", "create", membership.CreateParams{
		OperationID: "issue", TailnetID: "root", SpaceID: "root", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli(),
	})
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(auth.expect(t, "membership-result", "create").Data, &created); err != nil {
		t.Fatal(err)
	}
	peer.request(t, "invite-redeem", "join", membership.RedeemParams{OperationID: "redeem", Invite: created.Invite})
	peer.expect(t, "membership-result", "join")

	founder := map[string]any{"deviceId": pin.DeviceID, "uid": "u.ou_1111111111111111", "addedAt": "first", "aclAddedAt": "one"}
	joiner := map[string]any{"deviceId": peer.self.DeviceID, "uid": "u.ou_2222222222222222", "addedAt": "second", "aclAddedAt": "two", "accountVerified": true}
	for _, step := range []struct {
		seats []map[string]any
		event string
		code  string
	}{
		{[]map[string]any{founder}, "error", "MEMBER_UNKNOWN"},
		{[]map[string]any{founder, joiner}, "membership-result", ""},
	} {
		peer.request(t, "dm-roster", "lookup", membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"})
		callback := auth.expect(t, "dm-roster-read", "")
		var read struct {
			Query membership.DMRosterQuery `json:"query"`
		}
		if err := json.Unmarshal(callback.Data, &read); err != nil || len(read.Query.Grants) != 1 ||
			read.Query.Grants[0].Decision.DeviceID != peer.self.DeviceID || read.Query.Grants[0].Decision.BoundSubject != "" {
			t.Fatalf("the daemon does not see the device without an account: %s", callback.Data)
		}
		auth.send(t, map[string]any{"op": "dm-roster-description", "requestId": callback.RequestID, "description": map[string]any{
			"scopeRevision": strings.Repeat("a", 64), "seats": step.seats,
		}})
		select {
		case result := <-peer.results:
			if result.Event != step.event || result.RequestID != "lookup" || result.Code != step.code {
				t.Fatalf("got %s %q, want %s %q", result.Event, result.Code, step.event, step.code)
			}
		case <-time.After(12 * time.Second):
			t.Fatal("no answer")
		}
	}
}
