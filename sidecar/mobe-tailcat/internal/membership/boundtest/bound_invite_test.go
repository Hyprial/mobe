// P2 bound invite-create and binding-before-receipt invite-redeem tests.
package boundtest

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
	sender := caller.sender()
	req := membership.Request{
		V:         1,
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
	return resp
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

	replayRaw, err := authority.Execute(context.Background(), membership.Request{
		V: membership.ProtocolVersion, Op: "invite-create", RequestID: "c2", Params: mustJSON(t, params),
	})
	if err != nil || string(replayRaw) != string(firstRaw) {
		t.Fatalf("cached invite-create replay mismatch: err=%v", err)
	}

	conflictVariants := []membership.CreateParams{
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry},
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry, BoundOwner: "carol", BoundSubject: "sub-bob-9876", BoundClientPublic: bobPeer},
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry, BoundOwner: "bob", BoundSubject: "sub-other-1111", BoundClientPublic: bobPeer},
		{OperationID: "op-bound-1", TailnetID: "tn-root", SpaceID: "tn-root", ExpiresAtMs: expiry, BoundOwner: "bob", BoundSubject: "sub-bob-9876", BoundClientPublic: carolPeer},
	}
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

func TestBoundInviteRedeemChecksBindingBeforeReceiptAndPreservesOnRelease(t *testing.T) {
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

	admitCalled := 0
	authority.SetMemberAdmitProvider(func(ctx context.Context, p membership.MemberAdmitParams) error {
		admitCalled++
		if admitCalled == 1 {
			return &membership.Error{Value: "NO_WRITE_MEMBER_CONFLICT"}
		}
		return nil
	})

	respWrongPeerSameOwner := sendRedeem(t, authority, bobSpoofDev, spoofPeer, "op-red-1", out.Invite)
	if respWrongPeerSameOwner.Event != "error" || respWrongPeerSameOwner.Code != "INVITE_INVALID" {
		t.Fatalf("wrong peer with self-reported owner got %+v, want INVITE_INVALID", respWrongPeerSameOwner)
	}
	carolWithBobPeer := carol
	respWrongOwnerRightPeer := sendRedeem(t, authority, carolWithBobPeer, bobPeer, "op-red-2", out.Invite)
	if respWrongOwnerRightPeer.Event != "error" || respWrongOwnerRightPeer.Code != "INVITE_INVALID" {
		t.Fatalf("wrong owner with right peer got %+v, want INVITE_INVALID", respWrongOwnerRightPeer)
	}
	if admitCalled != 0 {
		t.Fatalf("binding mismatch must reject before admit callback, calls=%d", admitCalled)
	}

	respNoWrite := sendRedeem(t, authority, bob, bobPeer, "op-red-nw", out.Invite)
	if respNoWrite.Event != "error" || respNoWrite.Code != "MEMBER_CONFLICT" {
		t.Fatalf("NO_WRITE_MEMBER_CONFLICT got %+v, want MEMBER_CONFLICT", respNoWrite)
	}
	respAfterReleaseWrongPeer := sendRedeem(t, authority, bobSpoofDev, spoofPeer, "op-red-after-rel", out.Invite)
	if respAfterReleaseWrongPeer.Event != "error" || respAfterReleaseWrongPeer.Code != "INVITE_INVALID" {
		t.Fatalf("released bound invite must stay bound to original peer, got %+v", respAfterReleaseWrongPeer)
	}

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

	admitCalled := 0
	authority.SetMemberAdmitProvider(func(ctx context.Context, p membership.MemberAdmitParams) error {
		admitCalled++
		return nil
	})

	respDistinctOwner := sendRedeem(t, authority, aliceDevice, alicePeer, "op-sub-1", out.Invite)
	if respDistinctOwner.Event != "error" || respDistinctOwner.Code != "INVITE_INVALID" {
		t.Fatalf("owner=alice != verified sub=sub-oidc-9876 must fail closed INVITE_INVALID, got %+v", respDistinctOwner)
	}

	respSelfReportedSubWrongPeer := sendRedeem(t, authority, spoofedSubDevice, spoofPeer, "op-sub-2", out.Invite)
	if respSelfReportedSubWrongPeer.Event != "error" || respSelfReportedSubWrongPeer.Code != "INVITE_INVALID" {
		t.Fatalf("self-reported owner matching sub with wrong peer must fail closed INVITE_INVALID, got %+v", respSelfReportedSubWrongPeer)
	}

	if admitCalled != 0 {
		t.Fatalf("fail-closed sub/owner mismatch must never invoke org-member-admit, calls=%d", admitCalled)
	}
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

		admitOwners := []string{}
		authority.SetMemberAdmitProvider(func(ctx context.Context, p membership.MemberAdmitParams) error {
			admitOwners = append(admitOwners, p.Owner)
			return nil
		})

		for idx, variant := range variants {
			spoof := memberExact
			spoof.owner = variant
			resp := sendRedeem(t, authority, spoof, memberPeer, fmt.Sprintf("op-bad-%d-%d", caseIdx, idx), out.Invite)
			if resp.Event != "error" || resp.Code != "INVITE_INVALID" {
				t.Fatalf("owner=%q variant=%q redeem got %+v, want INVITE_INVALID", utf8Owner, variant, resp)
			}
		}
		if len(admitOwners) != 0 {
			t.Fatalf("mismatched owner variants must not invoke admit, calls=%d", len(admitOwners))
		}

		okResp := sendRedeem(t, authority, memberExact, memberPeer, fmt.Sprintf("op-utf8-ok-%d", caseIdx), out.Invite)
		if okResp.Event != "membership-result" {
			t.Fatalf("owner=%q exact redeem failed: %+v", utf8Owner, okResp)
		}
		if len(admitOwners) != 1 || admitOwners[0] != utf8Owner {
			t.Fatalf("admit callback saw %v, want exact %q", admitOwners, utf8Owner)
		}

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
