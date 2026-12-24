// Decision record (KP-365 red-first ordinary-org sidecar tests, 2026-12-14):
//   - Pins same-account second-device admission for authority-owner root,
//     existing non-owner root, inherited child space, and idempotent retry.
//   - Preserves negative controls: unbound invites with only a claimed owner,
//     different boundSubject UIDs, wrong peer/key, device/key collisions,
//     tombstones, withdrawn generations, and non-root child attempts fail closed.
package boundtest

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net"
	"os"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
)

func createInvite(t *testing.T, m *membership.Manager, params membership.CreateParams) membership.InviteV3 {
	t.Helper()
	raw, err := m.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-create", RequestID: "req-" + params.OperationID, Params: mustJSON(t, params),
	})
	if err != nil {
		t.Fatalf("invite-create %s failed: %v", params.OperationID, err)
	}
	var out struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out.Invite
}

func sendUnboundRedeem(t *testing.T, authority *membership.Manager, caller testIdentity, peer, opID string, inv membership.InviteV3) membership.Response {
	t.Helper()
	c1, c2 := net.Pipe()
	go authority.ServeControl(c2, peer)
	defer c1.Close()
	c1.SetDeadline(time.Now().Add(5 * time.Second))
	sender := caller.sender()
	req := membership.Request{
		V:         membership.PeerVersion,
		Op:        "invite-redeem",
		RequestID: "red-" + opID,
		Params: mustJSON(t, membership.RedeemParams{
			OperationID:          opID,
			Invite:               inv,
			ClientPublicByServer: map[string]string{inv.Authority.ServerPublic: peer},
		}),
		Sender: &sender,
	}
	if err := json.NewEncoder(c1).Encode(req); err != nil {
		t.Fatal(err)
	}
	var resp membership.Response
	if err := json.NewDecoder(c1).Decode(&resp); err != nil {
		t.Fatal(err)
	}
	if resp.Event != "invite-challenge" {
		return resp
	}
	var challenge struct{ ProofKey, SpaceID, Generation, Nonce string }
	if json.Unmarshal(resp.Data, &challenge) != nil || challenge.ProofKey != "master" {
		t.Fatal("expected unbound master challenge")
	}
	nonce, err := base64.RawURLEncoding.Strict().DecodeString(challenge.Nonce)
	if err != nil || len(nonce) != 32 {
		t.Fatal("invalid challenge nonce")
	}
	mac, err := redeemproof.Prove(caller.master, redeemproof.Context{
		Peer: peer, AuthorityID: inv.Authority.DeviceID, AuthorityServer: inv.Authority.ServerPublic,
		TailnetID: inv.TailnetID, SpaceID: challenge.SpaceID, InviteID: inv.InviteID, Generation: challenge.Generation,
		MasterPublic: caller.masterPub, OperationID: opID, Challenge: [32]byte(nonce),
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := json.NewEncoder(c1).Encode(map[string]any{"v": membership.PeerVersion, "op": "invite-proof", "requestId": req.RequestID, "mac": base64.RawURLEncoding.EncodeToString(mac[:])}); err != nil {
		t.Fatal(err)
	}
	var final membership.Response
	if err := json.NewDecoder(c1).Decode(&final); err != nil {
		t.Fatal(err)
	}
	return final
}

func decodeRoster(t *testing.T, data json.RawMessage) membership.Roster {
	t.Helper()
	var roster membership.Roster
	if err := membership.DecodeFields(data, &roster); err != nil {
		t.Fatalf("decode roster: %v", err)
	}
	return roster
}

func TestSameAccountAuthorityOwnerSecondDeviceRootChildAndRetry(t *testing.T) {
	alice1 := newIdentity(t, "alice", "alice-dev-1")
	alice2 := newIdentity(t, "alice", "alice-dev-2")
	alice3 := newIdentity(t, "alice", "alice-dev-3")
	authority, _, auth := openAuthority(t, alice1, "tn-root")
	alice2Peer, _ := alice2.derive(auth.ServerPublic)
	alice3Peer, _ := alice3.derive(auth.ServerPublic)
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	rootInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-alice2-root", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "alice", BoundSubject: "sub-alice-1", BoundClientPublic: alice2Peer,
		ExistingMember: true,
	})
	first := sendRedeem(t, authority, alice2, alice2Peer, "red-alice2-root", rootInv)
	if first.Event != "membership-result" {
		t.Fatalf("authority owner second device root redeem = %+v, want membership-result", first)
	}
	roster := decodeRoster(t, first.Data)
	if roster.Authority.DeviceID != alice1.device || roster.LeaseSeconds != 300 || len(roster.Members) != 2 || roster.DeviceID != alice2.device {
		t.Fatalf("unexpected root roster after alice-dev-2 join: %+v", roster)
	}

	replay := sendRedeem(t, authority, alice2, alice2Peer, "red-alice2-root", rootInv)
	if replay.Event != "membership-result" || string(replay.Data) != string(first.Data) {
		t.Fatalf("authority owner second device retry mismatch: %+v", replay)
	}
	dup := sendRedeem(t, authority, alice2, alice2Peer, "red-alice2-root-newop", rootInv)
	if dup.Event != "error" || dup.Code != "INVITE_CONSUMED" {
		t.Fatalf("new operationId replay = %+v, want INVITE_CONSUMED", dup)
	}

	childInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-alice2-child", TailnetID: "tn-root", SpaceID: "child-1", ExpiresAtMs: expiry,
		BoundOwner: "alice", BoundSubject: "sub-alice-1", BoundClientPublic: alice2Peer,
		ExistingMember: true,
	})
	childResp := sendRedeem(t, authority, alice2, alice2Peer, "red-alice2-child", childInv)
	if childResp.Event != "membership-result" {
		t.Fatalf("authority owner second device child redeem = %+v, want membership-result", childResp)
	}
	childRoster := decodeRoster(t, childResp.Data)
	if childRoster.Revision != roster.Revision || len(childRoster.Members) != 2 {
		t.Fatalf("child redeem mutated root roster: %+v", childRoster)
	}

	childNotInRoot := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-alice3-child-no-root", TailnetID: "tn-root", SpaceID: "child-1", ExpiresAtMs: expiry,
		BoundOwner: "alice", BoundSubject: "sub-alice-1", BoundClientPublic: alice3Peer,
		ExistingMember: true,
	})
	noRootResp := sendRedeem(t, authority, alice3, alice3Peer, "red-alice3-child-no-root", childNotInRoot)
	if noRootResp.Event != "error" || noRootResp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("child redeem without root membership = %+v, want MEMBER_CONFLICT", noRootResp)
	}
}

func TestSameAccountExistingNonOwnerSecondDeviceRootChildAndRetry(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev-1")
	bob1 := newIdentity(t, "bob", "bob-dev-1")
	bob2 := newIdentity(t, "bob", "bob-dev-2")
	bob3 := newIdentity(t, "bob", "bob-dev-3")
	authority, _, auth := openAuthority(t, alice, "tn-root")
	bob1Peer, _ := bob1.derive(auth.ServerPublic)
	bob2Peer, _ := bob2.derive(auth.ServerPublic)
	bob3Peer, _ := bob3.derive(auth.ServerPublic)
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	ordinary := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-bob2-ordinary", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer,
	})
	bob1RootInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-bob1-root", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob1Peer,
	})
	if resp := sendRedeem(t, authority, bob1, bob1Peer, "red-bob1-root", bob1RootInv); resp.Event != "membership-result" {
		t.Fatalf("bob-dev-1 root redeem failed: %+v", resp)
	}
	if resp := sendRedeem(t, authority, bob2, bob2Peer, "red-bob2-ordinary", ordinary); resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("ordinary grant issued before first admission = %+v, want MEMBER_CONFLICT", resp)
	}
	bob1ChildInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-bob1-child", TailnetID: "tn-root", SpaceID: "child-1", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob1Peer,
	})
	if resp := sendRedeem(t, authority, bob1, bob1Peer, "red-bob1-child", bob1ChildInv); resp.Event != "membership-result" {
		t.Fatalf("bob-dev-1 child redeem failed: %+v", resp)
	}

	bob2RootInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-bob2-root", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer,
		ExistingMember: true,
	})
	bob2Root := sendRedeem(t, authority, bob2, bob2Peer, "red-bob2-root", bob2RootInv)
	if bob2Root.Event != "membership-result" {
		t.Fatalf("existing non-owner second device root redeem = %+v, want membership-result", bob2Root)
	}
	rootRoster := decodeRoster(t, bob2Root.Data)
	if len(rootRoster.Members) != 3 || rootRoster.DeviceID != bob2.device {
		t.Fatalf("unexpected roster after bob-dev-2 root join: %+v", rootRoster)
	}
	if replay := sendRedeem(t, authority, bob2, bob2Peer, "red-bob2-root", bob2RootInv); replay.Event != "membership-result" || string(replay.Data) != string(bob2Root.Data) {
		t.Fatalf("bob-dev-2 root retry mismatch: %+v", replay)
	}

	for _, tc := range []struct {
		id, subject string
		existing    bool
	}{
		{"ordinary", "sub-bob-1", false},
		{"wrong-subject", "sub-bob-OTHER", true},
	} {
		inv := createInvite(t, authority, membership.CreateParams{
			OperationID: "op-bob2-child-" + tc.id, TailnetID: "tn-root", SpaceID: "child-1", ExpiresAtMs: expiry,
			BoundOwner: "bob", BoundSubject: tc.subject, BoundClientPublic: bob2Peer, ExistingMember: tc.existing,
		})
		if resp := sendRedeem(t, authority, bob2, bob2Peer, "red-bob2-child-"+tc.id, inv); resp.Code != "MEMBER_CONFLICT" {
			t.Fatalf("child grant %s = %+v, want MEMBER_CONFLICT", tc.id, resp)
		}
	}
	bob2ChildInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-bob2-child", TailnetID: "tn-root", SpaceID: "child-1", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer,
		ExistingMember: true,
	})
	bob2Child := sendRedeem(t, authority, bob2, bob2Peer, "red-bob2-child", bob2ChildInv)
	if bob2Child.Event != "membership-result" {
		t.Fatalf("existing non-owner second device child redeem = %+v, want membership-result", bob2Child)
	}
	childRoster := decodeRoster(t, bob2Child.Data)
	if childRoster.Revision != rootRoster.Revision || len(childRoster.Members) != 3 {
		t.Fatalf("bob-dev-2 child redeem mutated root roster: %+v", childRoster)
	}
	if replay := sendRedeem(t, authority, bob2, bob2Peer, "red-bob2-child", bob2ChildInv); replay.Event != "membership-result" || string(replay.Data) != string(bob2Child.Data) {
		t.Fatalf("bob-dev-2 child retry mismatch: %+v", replay)
	}
	bob2ChildDup := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-bob2-child-dup", TailnetID: "tn-root", SpaceID: "child-1", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer,
		ExistingMember: true,
	})
	if dupResp := sendRedeem(t, authority, bob2, bob2Peer, "red-bob2-child-dup", bob2ChildDup); dupResp.Event != "error" || dupResp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("same device duplicate child invite = %+v, want MEMBER_CONFLICT", dupResp)
	}
	bob3ChildNoRoot := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-bob3-child-no-root", TailnetID: "tn-root", SpaceID: "child-1", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob3Peer,
		ExistingMember: true,
	})
	if noRoot := sendRedeem(t, authority, bob3, bob3Peer, "red-bob3-child-no-root", bob3ChildNoRoot); noRoot.Event != "error" || noRoot.Code != "MEMBER_CONFLICT" {
		t.Fatalf("bob-dev-3 child without root = %+v, want MEMBER_CONFLICT", noRoot)
	}
}

func TestSameAccountRedSecurityControlsRemainEnforced(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev-1")
	alice2 := newIdentity(t, "alice", "alice-dev-2")
	bob1 := newIdentity(t, "bob", "bob-dev-1")
	bob2 := newIdentity(t, "bob", "bob-dev-2")
	bobEvil := newIdentity(t, "bob", "bob-evil-dev")
	authority, _, auth := openAuthority(t, alice, "tn-root")
	alice2Peer, _ := alice2.derive(auth.ServerPublic)
	bob1Peer, _ := bob1.derive(auth.ServerPublic)
	bob2Peer, _ := bob2.derive(auth.ServerPublic)
	bobEvilPeer, _ := bobEvil.derive(auth.ServerPublic)
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	bob1Inv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-bob1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob1Peer,
	})
	if resp := sendRedeem(t, authority, bob1, bob1Peer, "red-ctrl-bob1", bob1Inv); resp.Event != "membership-result" {
		t.Fatalf("seed bob1 failed: %+v", resp)
	}

	unboundInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-unbound", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
	})
	if resp := sendUnboundRedeem(t, authority, alice2, alice2Peer, "red-unbound-alice2", unboundInv); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("unbound invite with authority owner name = %+v, want MEMBER_CONFLICT", resp)
	}
	if resp := sendUnboundRedeem(t, authority, bob2, bob2Peer, "red-unbound-bob2", unboundInv); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("unbound invite with existing member name = %+v, want MEMBER_CONFLICT", resp)
	}

	diffSubInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-diff-sub", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-OTHER", BoundClientPublic: bobEvilPeer,
		ExistingMember: true,
	})
	if resp := sendRedeem(t, authority, bobEvil, bobEvilPeer, "red-diff-sub", diffSubInv); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("different boundSubject attaching to bob = %+v, want MEMBER_CONFLICT", resp)
	}

	wrongPeerInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-wrong-peer", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer,
		ExistingMember: true,
	})
	if resp := sendRedeem(t, authority, bobEvil, bobEvilPeer, "red-wrong-peer", wrongPeerInv); resp.Event != "error" || resp.Code != "INVITE_INVALID" {
		t.Fatalf("wrong peer on bound invite = %+v, want INVITE_INVALID", resp)
	}
	if resp := sendRedeem(t, authority, bobEvil, bob2Peer, "red-wrong-key", wrongPeerInv); resp.Event != "error" || resp.Code != "INVITE_INVALID" {
		t.Fatalf("wrong private key on bound invite = %+v, want INVITE_INVALID", resp)
	}

	withdrawnInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-withdrawn", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer,
		ExistingMember: true,
	})
	if _, err := authority.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-withdraw", RequestID: "w-1",
		Params: mustJSON(t, membership.WithdrawParams{OperationID: "w-op-1", TailnetID: "tn-root", InviteID: withdrawnInv.InviteID, Generation: "op-ctrl-withdrawn"}),
	}); err != nil {
		t.Fatalf("withdraw failed: %v", err)
	}
	if resp := sendRedeem(t, authority, bob2, bob2Peer, "red-withdrawn", withdrawnInv); resp.Event != "error" || resp.Code != "INVITE_WITHDRAWN" {
		t.Fatalf("withdrawn generation redeem = %s, want INVITE_WITHDRAWN", resp.Code)
	}

	devCollision := bob1
	devCollision.master = bob2.master
	devCollision.masterPub = bob2.masterPub
	devCollision.server = bob2.server
	devCollision.serverPub = bob2.serverPub
	devCollision.addr = bob2.addr
	devCollisionPeer, _ := devCollision.derive(auth.ServerPublic)
	collisionInv := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-dev-collision", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: devCollisionPeer,
		ExistingMember: true,
	})
	if resp := sendRedeem(t, authority, devCollision, devCollisionPeer, "red-dev-collision", collisionInv); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("deviceId collision = %+v, want MEMBER_CONFLICT", resp)
	}

	keyCollision := bob1
	keyCollision.device = bob2.device
	keyInvite := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-key-collision", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob1Peer, ExistingMember: true,
	})
	if resp := sendRedeem(t, authority, keyCollision, bob1Peer, "red-key-collision", keyInvite); resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("key collision = %+v, want MEMBER_CONFLICT", resp)
	}

	pending := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-pending", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer, ExistingMember: true,
	})
	other := createInvite(t, authority, membership.CreateParams{
		OperationID: "op-ctrl-alice2", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "alice", BoundSubject: "sub-alice-1", BoundClientPublic: alice2Peer,
		ExistingMember: true,
	})
	revoke := membership.RevokeParams{
		OperationID: "op-ctrl-revoke-bob1", TailnetID: "tn-root", DeviceIDs: []string{bob1.device},
		ExpectedRevision: 2, Confirmed: true, Reason: "removed",
	}
	receipt := revokeForSameAccount(t, authority, revoke)
	t.Run("old approval refused", func(t *testing.T) {
		if resp := sendRedeem(t, authority, bob2, bob2Peer, "red-pending", pending); resp.Code != "INVITE_WITHDRAWN" {
			t.Fatalf("grant with only a tombstoned member = %s, want INVITE_WITHDRAWN", resp.Code)
		}
	})
	t.Run("old unbound invitation refused", func(t *testing.T) {
		if resp := sendUnboundRedeem(t, authority, bob2, bob2Peer, "red-unbound-tombstone", unboundInv); resp.Code != "MEMBER_CONFLICT" {
			t.Fatalf("unbound grant with tombstone = %s, want MEMBER_CONFLICT", resp.Code)
		}
	})
	t.Run("revoked device and its receipt stay refused", func(t *testing.T) {
		fresh := createInvite(t, authority, membership.CreateParams{
			OperationID: "op-ctrl-refuse-same-id", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
			BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob1Peer,
			ExistingMember: true,
		})
		if resp := sendRedeem(t, authority, bob1, bob1Peer, "red-ctrl-refuse-same-id", fresh); resp.Code != "MEMBER_CONFLICT" {
			t.Fatalf("fresh approval for tombstoned ID = %s, want MEMBER_CONFLICT", resp.Code)
		}
		if resp := sendRedeem(t, authority, bob1, bob1Peer, "red-ctrl-bob1", bob1Inv); resp.Code != "MEMBER_REVOKED" {
			t.Fatalf("old receipt for revoked device = %s, want MEMBER_REVOKED", resp.Code)
		}
	})
	t.Run("new approval and revoke retry", func(t *testing.T) {
		fresh := createInvite(t, authority, membership.CreateParams{
			OperationID: "op-ctrl-fresh", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
			BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: bob2Peer,
			ExistingMember: true,
		})
		if replay := revokeForSameAccount(t, authority, revoke); string(replay) != string(receipt) {
			t.Fatal("revoke retry changed its receipt")
		}
		joined := sendRedeem(t, authority, bob2, bob2Peer, "red-fresh", fresh)
		if joined.Event != "membership-result" {
			t.Fatalf("fresh approval for zero-device seat = %s, want membership-result", joined.Code)
		}
		roster := decodeRoster(t, joined.Data)
		states := map[string]string{}
		for _, row := range roster.Members {
			states[row.DeviceID] = row.State
		}
		if states[bob1.device] != "tombstone" || states[bob2.device] != "active" {
			t.Fatal("join did not preserve the old tombstone alongside the new device")
		}
	})
	t.Run("another account is unaffected", func(t *testing.T) {
		first := sendRedeem(t, authority, alice2, alice2Peer, "red-alice2", other)
		replay := sendRedeem(t, authority, alice2, alice2Peer, "red-alice2", other)
		if first.Event != "membership-result" || replay.Event != first.Event || string(replay.Data) != string(first.Data) {
			t.Fatalf("other account approval/receipt changed: %s/%s", first.Code, replay.Code)
		}
	})
}

func revokeForSameAccount(t *testing.T, authority *membership.Manager, params membership.RevokeParams) json.RawMessage {
	t.Helper()
	result, err := authority.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "member-revoke", RequestID: "revoke", Params: mustJSON(t, params),
	})
	if err != nil {
		t.Fatalf("revoke device: %v", err)
	}
	return result
}

func TestSameAccountActiveDeviceKeepsPreviouslyIssuedApproval(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev-1")
	bob1 := newIdentity(t, "bob", "bob-dev-1")
	bob2 := newIdentity(t, "bob", "bob-dev-2")
	bob3 := newIdentity(t, "bob", "bob-dev-3")
	authority, _, auth := openAuthority(t, alice, "tn-root")
	grant := func(device testIdentity, existing bool) (membership.InviteV3, string) {
		peer, _ := device.derive(auth.ServerPublic)
		return createInvite(t, authority, membership.CreateParams{
			OperationID: "issue-" + device.device, TailnetID: "tn-root", SpaceID: "tn-root",
			ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli(), BoundOwner: "bob", BoundSubject: "sub-bob-1",
			BoundClientPublic: peer, ExistingMember: existing,
		}), peer
	}
	first, peer1 := grant(bob1, false)
	if resp := sendRedeem(t, authority, bob1, peer1, "redeem-bob1", first); resp.Event != "membership-result" {
		t.Fatalf("seed first device: %s", resp.Code)
	}
	second, peer2 := grant(bob2, true)
	joined := sendRedeem(t, authority, bob2, peer2, "redeem-bob2", second)
	if joined.Event != "membership-result" {
		t.Fatalf("seed second device: %s", joined.Code)
	}
	third, peer3 := grant(bob3, true)
	revokeForSameAccount(t, authority, membership.RevokeParams{
		OperationID: "revoke-first", TailnetID: "tn-root", DeviceIDs: []string{bob1.device},
		ExpectedRevision: 3, Confirmed: true, Reason: "removed",
	})
	if replay := sendRedeem(t, authority, bob2, peer2, "redeem-bob2", second); replay.Event != joined.Event || string(replay.Data) != string(joined.Data) {
		t.Fatalf("active device's consumed receipt changed: %s", replay.Code)
	}
	if resp := sendRedeem(t, authority, bob3, peer3, "redeem-bob3", third); resp.Event != "membership-result" {
		t.Fatalf("prior approval with one device still active = %s, want membership-result", resp.Code)
	}
}

func TestSameAccountRevokeAndIssueShareCommitOrder(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev-1")
	bob1 := newIdentity(t, "bob", "bob-dev-1")
	bob2 := newIdentity(t, "bob", "bob-dev-2")
	authority, _, auth := openAuthority(t, alice, "tn-root")
	peer1, _ := bob1.derive(auth.ServerPublic)
	peer2, _ := bob2.derive(auth.ServerPublic)
	expiry := time.Now().Add(time.Minute).UnixMilli()
	first := createInvite(t, authority, membership.CreateParams{
		OperationID: "issue-bob1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: peer1,
	})
	if resp := sendRedeem(t, authority, bob1, peer1, "redeem-bob1", first); resp.Event != "membership-result" {
		t.Fatalf("seed first device: %s", resp.Code)
	}
	revoke := membership.Request{
		V: membership.ProtocolVersion, Op: "member-revoke", RequestID: "revoke",
		Params: mustJSON(t, membership.RevokeParams{
			OperationID: "revoke-last", TailnetID: "tn-root", DeviceIDs: []string{bob1.device},
			ExpectedRevision: 2, Confirmed: true, Reason: "removed",
		}),
	}
	type outcome struct {
		data json.RawMessage
		err  error
	}
	done := make(chan outcome, 1)
	go func() {
		data, err := authority.Execute(context.Background(), revoke)
		done <- outcome{data, err}
	}()
	pending := createInvite(t, authority, membership.CreateParams{
		OperationID: "issue-pending", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: peer2, ExistingMember: true,
	})
	result := <-done
	var receipt membership.RevokeResult
	if result.err != nil || json.Unmarshal(result.data, &receipt) != nil {
		t.Fatalf("revoke failed: %v", result.err)
	}
	data, err := os.ReadFile(receipt.BackupPath)
	if err != nil {
		t.Fatal(err)
	}
	var before membership.Store
	if err := json.Unmarshal(data, &before); err != nil {
		t.Fatal(err)
	}
	_, issuedBeforeRevoke := before.Tailnets["tn-root"].Invites[pending.InviteID]
	resp := sendRedeem(t, authority, bob2, peer2, "redeem-pending", pending)
	if issuedBeforeRevoke && resp.Code != "INVITE_WITHDRAWN" {
		t.Fatalf("approval committed first: %s, want INVITE_WITHDRAWN", resp.Code)
	}
	if !issuedBeforeRevoke && resp.Event != "membership-result" {
		t.Fatalf("revocation committed first: %s, want membership-result", resp.Code)
	}
}

func TestSameAccountReopenPreservesApprovalDecisions(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev-1")
	bob1 := newIdentity(t, "bob", "bob-dev-1")
	bob2 := newIdentity(t, "bob", "bob-dev-2")
	authority, path, auth := openAuthority(t, alice, "tn-root")
	peer1, _ := bob1.derive(auth.ServerPublic)
	peer2, _ := bob2.derive(auth.ServerPublic)
	expiry := time.Now().Add(time.Minute).UnixMilli()
	first := createInvite(t, authority, membership.CreateParams{
		OperationID: "issue-bob1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: peer1,
	})
	if resp := sendRedeem(t, authority, bob1, peer1, "redeem-bob1", first); resp.Event != "membership-result" {
		t.Fatalf("seed first device: %s", resp.Code)
	}
	old := createInvite(t, authority, membership.CreateParams{
		OperationID: "issue-old", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: peer2, ExistingMember: true,
	})
	revokeForSameAccount(t, authority, membership.RevokeParams{
		OperationID: "revoke-last", TailnetID: "tn-root", DeviceIDs: []string{bob1.device},
		ExpectedRevision: 2, Confirmed: true, Reason: "removed",
	})
	fresh := createInvite(t, authority, membership.CreateParams{
		OperationID: "issue-fresh", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry,
		BoundOwner: "bob", BoundSubject: "sub-bob-1", BoundClientPublic: peer2, ExistingMember: true,
	})
	authority.Close()
	reopened, err := membership.Open(path, alice.sender(), alice.derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(reopened.Close)
	reopened.SetRedemptionKeys(alice.master, alice.server)
	if resp := sendRedeem(t, reopened, bob2, peer2, "redeem-old", old); resp.Code != "INVITE_WITHDRAWN" {
		t.Fatalf("withdrawn approval after reopen = %s, want INVITE_WITHDRAWN", resp.Code)
	}
	if resp := sendRedeem(t, reopened, bob2, peer2, "redeem-fresh", fresh); resp.Event != "membership-result" {
		t.Fatalf("fresh approval after reopen = %s, want membership-result", resp.Code)
	}
}
