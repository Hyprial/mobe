// P2 bound invite-create and binding-before-receipt invite-redeem tests.
package boundtest

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/tailscale/tailcat"
	"go4.org/mem"
	"tailscale.com/types/key"
)

type testIdentity struct {
	owner     string
	device    string
	server    key.NodePrivate
	master    key.NodePrivate
	addr      string
	serverPub string
	masterPub string
}

func newIdentity(t *testing.T, owner, device string) testIdentity {
	t.Helper()
	srv := key.NewNode()
	mst := key.NewNode()
	info := tailcat.ConnInfo{
		ServerPublic: tailcat.NodePublic{NodePublic: srv.Public()},
		RegionID:     1,
	}
	return testIdentity{
		owner:     owner,
		device:    device,
		server:    srv,
		master:    mst,
		addr:      string(info.Addr()),
		serverPub: srv.Public().String(),
		masterPub: mst.Public().String(),
	}
}

func (id testIdentity) sender() membership.Sender {
	return membership.Sender{
		Owner:        id.owner,
		DeviceID:     id.device,
		MasterPublic: id.masterPub,
		ServerPublic: id.serverPub,
		Address:      id.addr,
	}
}

func (id testIdentity) authority(port int) membership.Authority {
	return membership.Authority{
		Owner:        id.owner,
		DeviceID:     id.device,
		MasterPublic: id.masterPub,
		ServerPublic: id.serverPub,
		Address:      id.addr,
		ControlPort:  port,
	}
}

func (id testIdentity) derive(serverPub string) (string, error) {
	pub, err := key.ParseNodePublicUntyped(mem.S(strings.TrimPrefix(serverPub, "nodekey:")))
	if err != nil {
		return "", err
	}
	d, err := keys.DeriveClientPrivate(id.master, pub)
	if err != nil {
		return "", err
	}
	return d.Public().String(), nil
}

func mustJSON(t *testing.T, v any) json.RawMessage {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func openAuthority(t *testing.T, id testIdentity, tailnetID string) (*membership.Manager, string, membership.Authority) {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "auth")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	storePath := filepath.Join(dir, "membership.json")
	m, err := membership.Open(storePath, id.sender(), id.derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	m.SetRedemptionKeys(id.master, id.server)
	t.Cleanup(m.Close)
	auth := id.authority(7448)
	_, err = m.Execute(context.Background(), membership.Request{
		V:         membership.ProtocolVersion,
		Op:        "membership-init",
		RequestID: "init",
		Params: mustJSON(t, membership.InitParams{
			OperationID: "op-init",
			TailnetID:   tailnetID,
			Authority:   auth,
			Migration:   membership.Migration{Source: "new", SourceDigest: "", Completed: true},
			Members: []membership.Member{{
				Owner:                id.owner,
				DeviceID:             id.device,
				MasterPublic:         id.masterPub,
				ServerPublic:         id.serverPub,
				ClientPublicByServer: map[string]string{},
				Address:              id.addr,
				State:                "active",
				Revision:             1,
			}},
		}),
	})
	if err != nil {
		t.Fatal(err)
	}
	return m, storePath, auth
}

func sendRedeem(t *testing.T, authority *membership.Manager, caller testIdentity, peer, opID string, inv membership.InviteV3) membership.Response {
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
	if json.Unmarshal(resp.Data, &challenge) != nil || challenge.ProofKey != "device" {
		t.Fatal("expected approved-device challenge")
	}
	nonce, err := base64.RawURLEncoding.Strict().DecodeString(challenge.Nonce)
	if err != nil || len(nonce) != 32 {
		t.Fatal("invalid challenge")
	}
	var server key.NodePublic
	if server.UnmarshalText([]byte(inv.Authority.ServerPublic)) != nil {
		t.Fatal("invalid server key")
	}
	derived, err := keys.DeriveClientPrivate(caller.master, server)
	if err != nil {
		t.Fatal(err)
	}
	mac, err := redeemproof.ProveDevice(derived, redeemproof.Context{
		Peer: derived.Public().String(), AuthorityID: inv.Authority.DeviceID, AuthorityServer: inv.Authority.ServerPublic,
		TailnetID: inv.TailnetID, SpaceID: challenge.SpaceID, InviteID: inv.InviteID, Generation: challenge.Generation,
		OperationID: opID, Challenge: [32]byte(nonce),
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := json.NewEncoder(c1).Encode(map[string]any{"v": membership.PeerVersion, "op": "invite-proof", "requestId": req.RequestID, "mac": base64.RawURLEncoding.EncodeToString(mac[:])}); err != nil {
		t.Fatal(err)
	}
	var final membership.Response
	if err := json.NewDecoder(c1).Decode(&final); err != nil || final.RequestID != req.RequestID || final.Op != req.Op || final.V != req.V {
		t.Fatal("uncorrelated proof reply")
	}
	return final
}

func checkDecision(t *testing.T, m *membership.Manager, id, state, owner string) {
	t.Helper()
	data, err := m.Execute(context.Background(), membership.Request{V: membership.ProtocolVersion, Op: "invite-decisions", RequestID: "check", Params: mustJSON(t, membership.DecisionsParams{TailnetID: id})})
	var page membership.InviteDecisionsResult
	if err != nil || json.Unmarshal(data, &page) != nil || len(page.Decisions) != 1 {
		t.Fatal("expected one decision", err)
	}
	if page.Decisions[0].State != state || page.Decisions[0].Owner != owner {
		t.Fatal("unexpected decision state or owner")
	}
}

func TestBoundInviteCreateValidationCachedAndRestarted(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	bob := newIdentity(t, "bob", "bob-dev")
	carol := newIdentity(t, "carol", "carol-dev")
	authority, storePath, auth := openAuthority(t, alice, "tn-root")

	bobPeer, _ := bob.derive(auth.ServerPublic)
	carolPeer, _ := carol.derive(auth.ServerPublic)
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	badCases := []struct {
		name   string
		params map[string]any
	}{
		{"only boundOwner", map[string]any{"operationId": "bad-1", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry, "boundOwner": "bob"}},
		{"missing boundSubject", map[string]any{"operationId": "bad-2", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry, "boundOwner": "bob", "boundClientPublic": bobPeer}},
		{"user prefixed boundSubject", map[string]any{"operationId": "bad-3b", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry, "boundOwner": "bob", "boundSubject": "user:sub-bob-1", "boundClientPublic": bobPeer}},
		{"invalid boundClientPublic", map[string]any{"operationId": "bad-4", "tailnetId": "tn-root", "spaceId": "tn-root", "expiresAtMs": expiry, "boundOwner": "bob", "boundSubject": "sub-bob-1", "boundClientPublic": "not-a-key"}},
	}
	for _, tc := range badCases {
		t.Run(tc.name, func(t *testing.T) {
			_, err := authority.Execute(context.Background(), membership.Request{
				V: membership.ProtocolVersion, Op: "invite-create", RequestID: tc.name, Params: mustJSON(t, tc.params),
			})
			if membership.Code(err) != "BAD_REQUEST" {
				t.Fatalf("got %q, want BAD_REQUEST", membership.Code(err))
			}
		})
	}

	params := membership.CreateParams{
		OperationID:       "op-bound-1",
		TailnetID:         "tn-root",
		SpaceID:           "tn-root",
		ExpiresAtMs:       expiry,
		BoundOwner:        "bob",
		BoundSubject:      "sub-bob-9876",
		BoundClientPublic: bobPeer,
		ExistingMember:    true,
	}
	firstRaw, err := authority.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c1", Params: mustJSON(t, params),
	})
	if err != nil {
		t.Fatalf("bound invite-create failed: %v", err)
	}
	var firstOut struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(firstRaw, &firstOut); err != nil {
		t.Fatal(err)
	}
	if firstOut.Invite.Version != 3 {
		t.Fatalf("expected InviteV3, got version %d", firstOut.Invite.Version)
	}
	if string(firstRaw) != string(mustJSON(t, firstOut)) {
		t.Fatal("create result contains fields outside the v3 invite")
	}

	replayRaw, err := authority.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c2", Params: mustJSON(t, params),
	})
	if err != nil || string(replayRaw) != string(firstRaw) {
		t.Fatalf("cached invite-create replay mismatch: err=%v", err)
	}

	conflictVariants := []membership.CreateParams{
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry},
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry, BoundOwner: "carol", BoundSubject: "sub-bob-9876", BoundClientPublic: bobPeer, ExistingMember: true},
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry, BoundOwner: "bob", BoundSubject: "sub-other-1111", BoundClientPublic: bobPeer, ExistingMember: true},
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry, BoundOwner: "bob", BoundSubject: "sub-bob-9876", BoundClientPublic: carolPeer, ExistingMember: true},
	}
	ordinary := params
	ordinary.ExistingMember = false
	conflictVariants = append(conflictVariants, ordinary)
	for i, variant := range conflictVariants {
		_, err := authority.Execute(context.Background(), membership.Request{
			V: membership.ProtocolVersion, Op: "invite-create", RequestID: "cf", Params: mustJSON(t, variant),
		})
		if membership.Code(err) != "OPERATION_CONFLICT" {
			t.Fatalf("in-memory conflict variant %d got %q, want OPERATION_CONFLICT", i, membership.Code(err))
		}
	}

	authority.Close()
	reopened, err := membership.Open(storePath, alice.sender(), alice.derive, nil)
	if err != nil {
		t.Fatalf("reopen store with bound invite failed: %v", err)
	}
	defer reopened.Close()

	afterRestartRaw, err := reopened.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c3", Params: mustJSON(t, params),
	})
	if err != nil || string(afterRestartRaw) != string(firstRaw) {
		t.Fatalf("restarted cached invite-create mismatch: err=%v", err)
	}
	for i, variant := range conflictVariants {
		_, err := reopened.Execute(context.Background(), membership.Request{
			V: membership.ProtocolVersion, Op: "invite-create", RequestID: "cf-r", Params: mustJSON(t, variant),
		})
		if membership.Code(err) != "OPERATION_CONFLICT" {
			t.Fatalf("restarted conflict variant %d got %q, want OPERATION_CONFLICT", i, membership.Code(err))
		}
	}
}

func TestBoundInviteVerifiesPinnedPeerBeforeConsumptionAndReceipt(t *testing.T) {
	alice := newIdentity(t, "alice", "alice-dev")
	bob := newIdentity(t, "bob", "bob-dev")
	bobSpoofDev := newIdentity(t, "bob", "bob-other-dev")
	carol := newIdentity(t, "carol", "carol-dev")
	authority, _, auth := openAuthority(t, alice, "tn-root")

	bobPeer, _ := bob.derive(auth.ServerPublic)
	spoofPeer, _ := bobSpoofDev.derive(auth.ServerPublic)
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	raw, err := authority.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c-bind",
		Params: mustJSON(t, membership.CreateParams{
			OperationID:       "op-c-bind",
			TailnetID:         "tn-root",
			SpaceID:           "tn-root",
			ExpiresAtMs:       expiry,
			BoundOwner:        "bob",
			BoundSubject:      "sub-bob-9876",
			BoundClientPublic: bobPeer,
		}),
	})
	if err != nil {
		t.Fatal(err)
	}
	var out struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	_ = json.Unmarshal(raw, &out)

	respWrongPeerSameOwner := sendRedeem(t, authority, bobSpoofDev, spoofPeer, "op-red-1", out.Invite)
	if respWrongPeerSameOwner.Event != "error" || respWrongPeerSameOwner.Code != "INVITE_INVALID" {
		t.Fatalf("wrong peer with self-reported owner got %+v, want INVITE_INVALID", respWrongPeerSameOwner)
	}
	carolWithBobPeer := carol
	respWrongOwnerRightPeer := sendRedeem(t, authority, carolWithBobPeer, bobPeer, "op-red-2", out.Invite)
	if respWrongOwnerRightPeer.Event != "error" || respWrongOwnerRightPeer.Code != "INVITE_INVALID" {
		t.Fatalf("wrong owner with right peer got %+v, want INVITE_INVALID", respWrongOwnerRightPeer)
	}
	wrongProof := sendRedeem(t, authority, bobSpoofDev, bobPeer, "op-red-wrong-key", out.Invite)
	if wrongProof.Code != "INVITE_INVALID" {
		t.Fatal("accepted a proof from the wrong private key")
	}
	checkDecision(t, authority, "tn-root", "issued", "")

	respOK := sendRedeem(t, authority, bob, bobPeer, "op-red-ok", out.Invite)
	if respOK.Event != "membership-result" {
		t.Fatalf("bound redeem by expected peer+owner failed: %+v", respOK)
	}

	respReplayWrongPeerSameOp := sendRedeem(t, authority, bobSpoofDev, spoofPeer, "op-red-ok", out.Invite)
	if respReplayWrongPeerSameOp.Event != "error" || respReplayWrongPeerSameOp.Code != "INVITE_INVALID" {
		t.Fatalf("replay with same operationId by wrong peer must fail INVITE_INVALID before receipt, got %+v", respReplayWrongPeerSameOp)
	}
	respReplayWrongOwnerSameOp := sendRedeem(t, authority, carolWithBobPeer, bobPeer, "op-red-ok", out.Invite)
	if respReplayWrongOwnerSameOp.Event != "error" || respReplayWrongOwnerSameOp.Code != "INVITE_INVALID" {
		t.Fatalf("replay with same operationId by wrong owner must fail INVITE_INVALID before receipt, got %+v", respReplayWrongOwnerSameOp)
	}

	respReplayOK := sendRedeem(t, authority, bob, bobPeer, "op-red-ok", out.Invite)
	if respReplayOK.Event != "membership-result" || string(respReplayOK.Data) != string(respOK.Data) {
		t.Fatalf("legitimate replay failed: %+v", respReplayOK)
	}
}

func TestBoundInviteDistinctOwnerAndVerifiedSubFailClosed(t *testing.T) {
	authorityID := newIdentity(t, "root-owner", "root-dev")
	aliceDevice := newIdentity(t, "alice", "alice-dev")
	spoofedSubDevice := newIdentity(t, "sub-oidc-9876", "spoof-dev")
	authority, _, auth := openAuthority(t, authorityID, "tn-sub")

	alicePeer, _ := aliceDevice.derive(auth.ServerPublic)
	spoofPeer, _ := spoofedSubDevice.derive(auth.ServerPublic)
	expiry := time.Now().Add(30 * time.Minute).UnixMilli()

	raw, err := authority.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c-sub",
		Params: mustJSON(t, membership.CreateParams{
			OperationID:       "op-c-sub",
			TailnetID:         "tn-sub",
			SpaceID:           "tn-sub",
			ExpiresAtMs:       expiry,
			BoundOwner:        "sub-oidc-9876",
			BoundSubject:      "sub-oidc-9876",
			BoundClientPublic: alicePeer,
		}),
	})
	if err != nil {
		t.Fatalf("invite-create with verified sub failed: %v", err)
	}
	var out struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	_ = json.Unmarshal(raw, &out)

	respDistinctOwner := sendRedeem(t, authority, aliceDevice, alicePeer, "op-sub-1", out.Invite)
	if respDistinctOwner.Event != "error" || respDistinctOwner.Code != "INVITE_INVALID" {
		t.Fatalf("owner=alice != verified sub=sub-oidc-9876 must fail closed INVITE_INVALID, got %+v", respDistinctOwner)
	}

	respSelfReportedSubWrongPeer := sendRedeem(t, authority, spoofedSubDevice, spoofPeer, "op-sub-2", out.Invite)
	if respSelfReportedSubWrongPeer.Event != "error" || respSelfReportedSubWrongPeer.Code != "INVITE_INVALID" {
		t.Fatalf("self-reported owner matching sub with wrong peer must fail closed INVITE_INVALID, got %+v", respSelfReportedSubWrongPeer)
	}

	checkDecision(t, authority, "tn-sub", "issued", "")
}

func TestBoundInvitePreservesOpaqueUTF8OwnerVerbatim(t *testing.T) {
	for caseIdx, utf8Owner := range []string{"张伟 · José 🚀", "user:张伟 · José 🚀"} {
		utf8NFD := strings.ReplaceAll(utf8Owner, "José", "Jose\u0301")
		utf8Lower := strings.ToLower(utf8Owner)
		utf8Padded := utf8Owner + " "
		variants := []string{utf8NFD, utf8Lower, utf8Padded}
		if strings.HasPrefix(utf8Owner, "user:") {
			variants = append(variants, strings.TrimPrefix(utf8Owner, "user:"))
		} else {
			variants = append(variants, "user:"+utf8Owner)
		}

		alice := newIdentity(t, "alice", fmt.Sprintf("alice-dev-%d", caseIdx))
		memberExact := newIdentity(t, utf8Owner, fmt.Sprintf("utf8-dev-%d", caseIdx))
		tnID := fmt.Sprintf("tn-utf8-%d", caseIdx)
		authority, storePath, auth := openAuthority(t, alice, tnID)

		memberPeer, _ := memberExact.derive(auth.ServerPublic)
		expiry := time.Now().Add(30 * time.Minute).UnixMilli()
		params := membership.CreateParams{
			OperationID:       fmt.Sprintf("op-utf8-%d", caseIdx),
			TailnetID:         tnID,
			SpaceID:           tnID,
			ExpiresAtMs:       expiry,
			BoundOwner:        utf8Owner,
			BoundSubject:      fmt.Sprintf("sub-oidc-utf8-%d", caseIdx),
			BoundClientPublic: memberPeer,
		}
		raw, err := authority.Execute(context.Background(), membership.Request{
			V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c-utf8", Params: mustJSON(t, params),
		})
		if err != nil {
			t.Fatalf("owner=%q bound invite-create failed: %v", utf8Owner, err)
		}
		var out struct {
			Invite membership.InviteV3 `json:"invite"`
		}
		if err := json.Unmarshal(raw, &out); err != nil {
			t.Fatal(err)
		}

		for _, variant := range variants {
			conflict := params
			conflict.BoundOwner = variant
			if _, err := authority.Execute(context.Background(), membership.Request{
				V: membership.ProtocolVersion, Op: "invite-create", RequestID: "cf-utf8", Params: mustJSON(t, conflict),
			}); membership.Code(err) != "OPERATION_CONFLICT" {
				t.Fatalf("owner=%q variant=%q replay got %q, want OPERATION_CONFLICT", utf8Owner, variant, membership.Code(err))
			}
		}

		for idx, variant := range variants {
			spoof := memberExact
			spoof.owner = variant
			resp := sendRedeem(t, authority, spoof, memberPeer, fmt.Sprintf("op-bad-%d-%d", caseIdx, idx), out.Invite)
			if resp.Event != "error" || resp.Code != "INVITE_INVALID" {
				t.Fatalf("owner=%q variant=%q redeem got %+v, want INVITE_INVALID", utf8Owner, variant, resp)
			}
		}
		checkDecision(t, authority, tnID, "issued", "")
		okResp := sendRedeem(t, authority, memberExact, memberPeer, fmt.Sprintf("op-utf8-ok-%d", caseIdx), out.Invite)
		if okResp.Event != "membership-result" {
			t.Fatalf("owner=%q exact redeem failed: %+v", utf8Owner, okResp)
		}
		checkDecision(t, authority, tnID, "redeemed", utf8Owner)
		authority.Close()
		reopened, err := membership.Open(storePath, alice.sender(), alice.derive, nil)
		if err != nil {
			t.Fatalf("reopen store with owner=%q failed: %v", utf8Owner, err)
		}
		replayed, err := reopened.Execute(context.Background(), membership.Request{
			V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c-utf8-r", Params: mustJSON(t, params),
		})
		reopened.Close()
		if err != nil || string(replayed) != string(raw) {
			t.Fatalf("restarted owner=%q bound invite replay mismatch: err=%v", utf8Owner, err)
		}
	}
}

func TestRejectedInviteLeavesExistingMembershipAlone(t *testing.T) {
	for _, tc := range []struct {
		name, want string
		confirm    bool
	}{
		{"conflict", "MEMBER_CONFLICT", false},
		{"duplicate-operation", "OPERATION_CONFLICT", false},
		{"consumed", "INVITE_CONSUMED", false},
		{"withdrawn", "INVITE_INVALID", false},
		{"expired", "INVITE_EXPIRED", false},
		{"late-confirm", "MEMBER_CONFLICT", true},
		{"withdrawn-confirm", "INVITE_INVALID", true},
		{"expired-confirm", "INVITE_INVALID", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				n := newMesh(t)
				a, b := newIdentity(t, "alice", "a"), newIdentity(t, "bob", "b")
				n.found(a)
				client := n.open(b)
				first := n.invitation("a", b, "root", "", false)
				const generation = "issue-second"
				var created struct {
					Invite membership.InviteV3 `json:"invite"`
				}
				raw := n.run("a", "invite-create", membership.CreateParams{
					OperationID: generation, TailnetID: "root", SpaceID: "root", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli(),
				})
				if err := json.Unmarshal(raw, &created); err != nil {
					t.Fatal(err)
				}
				second := membership.RedeemParams{OperationID: "second", Invite: created.Invite}
				var check membership.CheckParams
				if tc.confirm {
					check = membership.CheckParams{Invite: created.Invite, Digest: strings.Repeat("ab", 32)}
					n.run("a", "invite-project-v1", membership.ProjectionParams{
						OperationID: "publish", TailnetID: "root", SpaceID: "root", InviteID: created.Invite.InviteID,
						Generation: generation, Name: "Demo", ACL: "acl", Digest: check.Digest,
					})
					var preview membership.PreviewResult
					if err := json.Unmarshal(n.run("b", "invite-preview-v1", check), &preview); err != nil || preview.Proof == "" {
						t.Fatal("missing preview", err)
					}
					check.OperationID, check.Proof = "second", preview.Proof
				}
				n.run("b", "invite-redeem", first)
				scope := membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"}
				before, err := client.RosterEvidence(scope, "a")
				if err != nil {
					t.Fatal(err)
				}
				switch tc.name {
				case "withdrawn", "withdrawn-confirm":
					n.run("a", "invite-withdraw", membership.WithdrawParams{
						OperationID: "withdraw", TailnetID: "root", InviteID: created.Invite.InviteID, Generation: generation,
					})
				case "expired", "expired-confirm":
					time.Sleep(time.Minute)
				case "duplicate-operation":
					second.OperationID = first.OperationID
				case "consumed":
					second.Invite = first.Invite
				}
				client.SetHooks(func(_ string, _ uint64, code string) { t.Errorf("unexpected membership change: %q", code) }, nil)
				if tc.confirm {
					_, err = n.call("b", "invite-confirm-v1", check)
				} else {
					_, err = n.call("b", "invite-redeem", second)
				}
				client.SetHooks(nil, nil)
				if membership.Code(err) != tc.want {
					t.Errorf("got %v, want %s", err, tc.want)
				}
				after, err := client.RosterEvidence(scope, "a")
				if err != nil || !before.SameSnapshot(after) {
					t.Fatalf("lost current roster: %v", err)
				}
				if strings.HasPrefix(tc.name, "expired") {
					time.Sleep(membership.Lease - time.Minute)
					if _, err = client.RosterEvidence(scope, "a"); membership.Code(err) != "MEMBERSHIP_LEASE_EXPIRED" {
						t.Fatalf("rejection extended lease: %v", err)
					}
				}
			})
		})
	}
}

func TestRevokedMemberCannotUseOldInvitation(t *testing.T) {
	n := newMesh(t)
	a, b := newIdentity(t, "alice", "a"), newIdentity(t, "bob", "b")
	n.found(a)
	client := n.open(b)
	first := n.invitation("a", b, "root", "", false)
	n.run("b", "invite-redeem", first)
	scope := membership.AdmissionFetchParams{TailnetID: "root", SpaceID: "root"}
	before, err := client.RosterEvidence(scope, "a")
	if err != nil {
		t.Fatal(err)
	}
	n.run("a", "member-revoke", membership.RevokeParams{
		OperationID: "remove", TailnetID: "root", DeviceIDs: []string{"b"},
		ExpectedRevision: before.Revision, Confirmed: true, Reason: "test",
	})
	if _, err = n.call("b", "invite-redeem", first); membership.Code(err) != "MEMBER_REVOKED" {
		t.Fatalf("replay after revocation: %v", err)
	}
	if _, err = client.RosterEvidence(scope, "a"); membership.Code(err) != "MEMBER_REVOKED" {
		t.Fatalf("revoked roster: %v", err)
	}
}
