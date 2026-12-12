// Tests for PeerVersion enforcement, durable invite-create admission with
// 3-field device binding (boundOwner, boundSubject, boundClientPublic),
// rejection of unknown fourth fields, Invite.Generation persistence, and
// strict store rejection of claimed/legacy/malformed invites.
package decisiontest

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"tailscale.com/types/key"
)

func TestPeerVersionAndProtocolVersionParsing(t *testing.T) {
	if membership.PeerVersion != 2 {
		t.Fatalf("PeerVersion = %d, want 2", membership.PeerVersion)
	}
	if membership.ProtocolVersion != 8 {
		t.Fatalf("ProtocolVersion = %d, want 8", membership.ProtocolVersion)
	}
	caller := newIdentity(t, "bob", "bob-dev")
	sender := caller.sender()

	remoteV2 := membership.Request{
		V:         membership.PeerVersion,
		Op:        "roster-fetch",
		RequestID: "r-v2",
		Params:    mustJSON(t, membership.FetchParams{TailnetID: "tn-1"}),
		Sender:    &sender,
	}
	if _, err := membership.Parse(mustJSON(t, remoteV2), true); err != nil {
		t.Fatalf("remote Parse v=%d failed: %v", membership.PeerVersion, err)
	}

	for _, badV := range []int{1, 3, membership.ProtocolVersion} {
		req := remoteV2
		req.V = badV
		if _, err := membership.Parse(mustJSON(t, req), true); membership.Code(err) != "PEER_UPGRADE_REQUIRED" {
			t.Fatalf("remote Parse v=%d got %q, want PEER_UPGRADE_REQUIRED", badV, membership.Code(err))
		}
	}

	localV8 := membership.Request{
		V:         membership.ProtocolVersion,
		Op:        "roster-fetch",
		RequestID: "l-v8",
		Params:    mustJSON(t, membership.FetchParams{TailnetID: "tn-1"}),
	}
	if _, err := membership.Parse(mustJSON(t, localV8), false); err != nil {
		t.Fatalf("local Parse v=%d failed: %v", membership.ProtocolVersion, err)
	}
	localBad := localV8
	localBad.V = 7
	if _, err := membership.Parse(mustJSON(t, localBad), false); membership.Code(err) != "SIDECAR_PROTOCOL_MISMATCH" {
		t.Fatalf("local Parse v=%d got %q, want SIDECAR_PROTOCOL_MISMATCH", localBad.V, membership.Code(err))
	}

	remoteForbidden := []struct {
		op     string
		params any
	}{
		{"invite-create", membership.CreateParams{OperationID: "op-1", TailnetID: "tn-1", SpaceID: "tn-1", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli()}},
		{"invite-withdraw", membership.WithdrawParams{OperationID: "op-w", TailnetID: "tn-1", InviteID: "inv-1", Generation: "op-1"}},
		{"invite-decisions", membership.DecisionsParams{TailnetID: "tn-1"}},
	}
	for _, tc := range remoteForbidden {
		req := membership.Request{
			V:         membership.PeerVersion,
			Op:        tc.op,
			RequestID: "rem-" + tc.op,
			Params:    mustJSON(t, tc.params),
			Sender:    &sender,
		}
		if _, err := membership.Parse(mustJSON(t, req), true); membership.Code(err) != "AUTHORITY_REQUIRED" {
			t.Fatalf("remote Parse %s got %q, want AUTHORITY_REQUIRED", tc.op, membership.Code(err))
		}
	}
}

func TestInviteCreateGenerationAndBindingRules(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	bob := newIdentity(t, "bob", "bob-dev")
	carol := newIdentity(t, "carol", "carol-dev")
	authority, storePath, auth := openAuthority(t, alice, "tn-root")

	bobPeer, err := bob.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}
	carolPeer, err := carol.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	badCases := []struct {
		name   string
		params map[string]any
	}{
		{"only boundOwner", map[string]any{
			"operationId": "bad-owner-only", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob",
		}},
		{"only boundSubject", map[string]any{
			"operationId": "bad-sub-only", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundSubject": "sub-bob",
		}},
		{"only boundClientPublic", map[string]any{
			"operationId": "bad-client-only", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundClientPublic": bobPeer,
		}},
		{"missing boundClientPublic", map[string]any{
			"operationId": "bad-no-client", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "sub-bob",
		}},
		{"missing boundOwner", map[string]any{
			"operationId": "bad-no-owner", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundSubject": "sub-bob", "boundClientPublic": bobPeer,
		}},
		{"missing boundSubject", map[string]any{
			"operationId": "bad-no-sub", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundClientPublic": bobPeer,
		}},
		{"unknown fourth field boundMasterPublic with triple", map[string]any{
			"operationId": "bad-fourth-master", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "sub-bob", "boundClientPublic": bobPeer, "boundMasterPublic": bob.masterPub,
		}},
		{"unknown fourth field boundMasterPublic alone", map[string]any{
			"operationId": "bad-master-alone", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundMasterPublic": bob.masterPub,
		}},
		{"unknown fourth field extra", map[string]any{
			"operationId": "bad-extra-fourth", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "sub-bob", "boundClientPublic": bobPeer, "boundExtra": "nope",
		}},
		{"wrong key malformed boundClientPublic", map[string]any{
			"operationId": "bad-key-fmt", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "sub-bob", "boundClientPublic": "not-a-key",
		}},
		{"wrong key uppercase hex boundClientPublic", map[string]any{
			"operationId": "bad-key-upper", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "sub-bob", "boundClientPublic": "nodekey:" + strings.ToUpper(strings.TrimPrefix(bobPeer, "nodekey:")),
		}},
		{"wrong key zero boundClientPublic", map[string]any{
			"operationId": "bad-key-zero", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "sub-bob", "boundClientPublic": (key.NodePublic{}).String(),
		}},
		{"wrong key null boundClientPublic", map[string]any{
			"operationId": "bad-key-null", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "sub-bob", "boundClientPublic": nil,
		}},
		{"prefixed boundSubject", map[string]any{
			"operationId": "bad-sub-prefix", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "bob", "boundSubject": "user:sub-bob", "boundClientPublic": bobPeer,
		}},
		{"empty strings all three", map[string]any{
			"operationId": "bad-empty-3", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry,
			"boundOwner": "", "boundSubject": "", "boundClientPublic": "",
		}},
	}
	for _, tc := range badCases {
		t.Run(tc.name, func(t *testing.T) {
			_, err := authority.Execute(context.Background(), localReq(t, "invite-create", tc.name, tc.params))
			if membership.Code(err) != "BAD_REQUEST" {
				t.Fatalf("case %s got %q, want BAD_REQUEST", tc.name, membership.Code(err))
			}
		})
	}

	unrestrictedParams := membership.CreateParams{
		OperationID: "op-gen-open-1",
		TailnetID:   "tn-root",
		SpaceID:     "tn-root",
		ExpiresAtMs: expiry,
	}
	openRaw, err := authority.Execute(context.Background(), localReq(t, "invite-create", "open-1", unrestrictedParams))
	if err != nil {
		t.Fatalf("unrestricted invite-create failed: %v", err)
	}
	if err := membership.ValidateResult("invite-create", openRaw); err != nil {
		t.Fatalf("ValidateResult(invite-create) failed: %v", err)
	}
	var openOut struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(openRaw, &openOut); err != nil {
		t.Fatal(err)
	}
	if openOut.Invite.Version != 3 || openOut.Invite.TailnetID != "tn-root" || openOut.Invite.Authority != auth {
		t.Fatalf("unexpected InviteV3 envelope: %+v", openOut.Invite)
	}

	boundParams := membership.CreateParams{
		OperationID:       "op-gen-bound-1",
		TailnetID:         "tn-root",
		SpaceID:           "sub-space-1",
		ExpiresAtMs:       expiry,
		BoundOwner:        "bob",
		BoundSubject:      "sub-oidc-bob",
		BoundClientPublic: bobPeer,
	}
	boundRaw, err := authority.Execute(context.Background(), localReq(t, "invite-create", "bound-1", boundParams))
	if err != nil {
		t.Fatalf("bound invite-create failed: %v", err)
	}
	var boundOut struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(boundRaw, &boundOut); err != nil {
		t.Fatal(err)
	}

	replayRaw, err := authority.Execute(context.Background(), localReq(t, "invite-create", "bound-replay", boundParams))
	if err != nil || string(replayRaw) != string(boundRaw) {
		t.Fatalf("bound invite-create replay mismatch: err=%v", err)
	}

	conflictVariants := []membership.CreateParams{
		{OperationID: boundParams.OperationID, TailnetID: "tn-root", SpaceID: "sub-space-1", ExpiresAtMs: expiry},
		{OperationID: boundParams.OperationID, TailnetID: "tn-root", SpaceID: "sub-space-1", ExpiresAtMs: expiry, BoundOwner: "carol", BoundSubject: "sub-oidc-bob", BoundClientPublic: bobPeer},
		{OperationID: boundParams.OperationID, TailnetID: "tn-root", SpaceID: "sub-space-1", ExpiresAtMs: expiry, BoundOwner: "bob", BoundSubject: "sub-oidc-carol", BoundClientPublic: bobPeer},
		{OperationID: boundParams.OperationID, TailnetID: "tn-root", SpaceID: "sub-space-1", ExpiresAtMs: expiry, BoundOwner: "bob", BoundSubject: "sub-oidc-bob", BoundClientPublic: carolPeer},
	}
	for idx, variant := range conflictVariants {
		if _, err := authority.Execute(context.Background(), localReq(t, "invite-create", "cf", variant)); membership.Code(err) != "OPERATION_CONFLICT" {
			t.Fatalf("variant %d got %q, want OPERATION_CONFLICT", idx, membership.Code(err))
		}
	}

	persisted := readStore(t, storePath)
	openInv := persisted.Tailnets["tn-root"].Invites[openOut.Invite.InviteID]
	if openInv.Generation != "op-gen-open-1" || openInv.State != membership.InviteStateIssued || openInv.BoundOwner != "" || openInv.BoundSubject != "" || openInv.BoundClientPublic != "" {
		t.Fatalf("persisted open invite = %+v", openInv)
	}
	boundInv := persisted.Tailnets["tn-root"].Invites[boundOut.Invite.InviteID]
	if boundInv.Generation != "op-gen-bound-1" || boundInv.State != membership.InviteStateIssued || boundInv.BoundClientPublic != bobPeer || boundInv.BoundOwner != "bob" || boundInv.BoundSubject != "sub-oidc-bob" {
		t.Fatalf("persisted bound invite = %+v", boundInv)
	}

	authority.Close()
	reopened, err := membership.Open(storePath, alice.sender(), alice.derive, nil)
	if err != nil {
		t.Fatalf("reopen valid store failed: %v", err)
	}
	defer reopened.Close()
	replayedAfterRestart, err := reopened.Execute(context.Background(), localReq(t, "invite-create", "bound-r", boundParams))
	if err != nil || string(replayedAfterRestart) != string(boundRaw) {
		t.Fatalf("replayed bound invite after restart mismatch: err=%v", err)
	}
}

func TestStoreRejectsClaimedLegacyAndInvalidBoundInvites(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	bob := newIdentity(t, "bob", "bob-dev")
	carol := newIdentity(t, "carol", "carol-dev")
	auth := alice.authority(7448)
	bobPeer, err := bob.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}
	carolPeer, err := carol.derive(auth.ServerPublic)
	if err != nil {
		t.Fatal(err)
	}
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	baseStore := func(invites map[string]any, ops map[string]any) map[string]any {
		if ops == nil {
			ops = map[string]any{}
		}
		return map[string]any{
			"schemaVersion": 1,
			"tailnets": map[string]any{
				"tn": map[string]any{
					"tailnetId": "tn",
					"authority": auth,
					"revision":  1,
					"members": map[string]any{
						alice.device: map[string]any{
							"owner": alice.owner, "deviceId": alice.device,
							"masterPublic": alice.masterPub, "serverPublic": alice.serverPub,
							"clientPublicByServer": map[string]any{}, "address": alice.addr,
							"state": "active", "revision": 1,
						},
						bob.device: map[string]any{
							"owner": bob.owner, "deviceId": bob.device,
							"masterPublic": bob.masterPub, "serverPublic": bob.serverPub,
							"clientPublicByServer": map[string]any{auth.ServerPublic: bobPeer}, "address": bob.addr,
							"state": "active", "revision": 1,
						},
					},
					"migration": map[string]any{"source": "new", "sourceDigest": "", "completed": true},
					"invites":   invites,
				},
			},
			"operations": ops,
		}
	}

	invalidStores := []struct {
		name    string
		invites map[string]any
		ops     map[string]any
	}{
		{"claimed state refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "gen-1", "token": "tok-1", "spaceId": "tn",
				"expiresAtMs": expiry, "state": "claimed",
				"owner": bob.owner, "deviceId": bob.device, "peer": bobPeer,
				"masterPublic": bob.masterPub, "serverPublic": bob.serverPub,
			},
		}, nil},
		{"legacy revoked state refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "gen-1", "token": "tok-1", "spaceId": "tn",
				"expiresAtMs": expiry, "state": "revoked",
			},
		}, nil},
		{"legacy v2 invite without spaceId or generation refused", map[string]any{
			"old-1": map[string]any{
				"inviteId": "old-1", "token": "tok-1", "owner": bob.owner,
				"expiresAtMs": expiry, "state": "issued", "deviceId": "",
			},
		}, nil},
		{"missing generation refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "token": "tok-1", "spaceId": "tn",
				"expiresAtMs": expiry, "state": "issued",
			},
		}, nil},
		{"partial bound invite missing boundClientPublic refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "gen-1", "token": "tok-1", "spaceId": "tn",
				"boundOwner": bob.owner, "boundSubject": "sub-bob",
				"expiresAtMs": expiry, "state": "issued",
			},
		}, nil},
		{"unknown fourth field boundMasterPublic in store refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "gen-1", "token": "tok-1", "spaceId": "tn",
				"boundOwner": bob.owner, "boundSubject": "sub-bob", "boundClientPublic": bobPeer,
				"boundMasterPublic": bob.masterPub,
				"expiresAtMs": expiry, "state": "issued",
			},
		}, nil},
		{"wrong key malformed boundClientPublic in store refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "gen-1", "token": "tok-1", "spaceId": "tn",
				"boundOwner": bob.owner, "boundSubject": "sub-bob", "boundClientPublic": "bad-key",
				"expiresAtMs": expiry, "state": "issued",
			},
		}, nil},
		{"redeemed peer mismatch against boundClientPublic refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "gen-1", "token": "tok-1", "spaceId": "tn",
				"boundOwner": bob.owner, "boundSubject": "sub-bob", "boundClientPublic": carolPeer,
				"expiresAtMs": expiry, "state": "redeemed",
				"owner": bob.owner, "deviceId": bob.device, "peer": bobPeer,
				"masterPublic": bob.masterPub, "serverPublic": bob.serverPub,
			},
		}, nil},
		{"redeemed peer equals masterPublic refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "gen-1", "token": "tok-1", "spaceId": "tn",
				"expiresAtMs": expiry, "state": "redeemed",
				"owner": bob.owner, "deviceId": bob.device, "peer": bob.masterPub,
				"masterPublic": bob.masterPub, "serverPublic": bob.serverPub,
			},
		}, nil},
		{"duplicate generation refused", map[string]any{
			"inv-1": map[string]any{
				"inviteId": "inv-1", "generation": "same-gen", "token": "tok-1", "spaceId": "tn",
				"expiresAtMs": expiry, "state": "issued",
			},
			"inv-2": map[string]any{
				"inviteId": "inv-2", "generation": "same-gen", "token": "tok-2", "spaceId": "tn",
				"expiresAtMs": expiry, "state": "issued",
			},
		}, nil},
		{"legacy v2 invite-create receipt refused", map[string]any{}, map[string]any{
			"op-legacy": map[string]any{
				"operationId": "op-legacy", "op": "invite-create", "tailnetId": "tn",
				"request": map[string]any{"op": "invite-create"},
				"result": map[string]any{
					"invite": map[string]any{
						"version": 2, "tailnetId": "tn", "authority": auth,
						"inviteId": "old-1", "token": "tok-1", "owner": bob.owner, "expiresAtMs": expiry,
					},
				},
			},
		}},
	}

	for _, tc := range invalidStores {
		t.Run(tc.name, func(t *testing.T) {
			dir := filepath.Join(t.TempDir(), "s")
			if err := os.MkdirAll(dir, 0700); err != nil {
				t.Fatal(err)
			}
			p := filepath.Join(dir, "membership.json")
			writeStoreFile(t, p, baseStore(tc.invites, tc.ops))
			m, err := membership.Open(p, alice.sender(), alice.derive, nil)
			if err == nil {
				m.Close()
				t.Fatalf("case %s unexpectedly opened valid store", tc.name)
			}
			if membership.Code(err) != "MEMBERSHIP_STORE_INVALID" {
				t.Fatalf("case %s got %q, want MEMBERSHIP_STORE_INVALID", tc.name, membership.Code(err))
			}
		})
	}
}
