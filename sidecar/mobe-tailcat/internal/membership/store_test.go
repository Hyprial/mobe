package membership

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/redeemproof"
	"github.com/tailscale/tailcat"
	"tailscale.com/types/key"
)

func identity(id string) Sender {
	server := key.NewNode()
	addr := tailcat.ConnInfo{ServerPublic: tailcat.NodePublic{NodePublic: server.Public()}, RegionID: 1}
	return Sender{Owner: "owner-" + id, DeviceID: id, MasterPublic: key.NewNode().Public().String(), ServerPublic: server.Public().String(), Address: string(addr.Addr())}
}
func row(s Sender) Member {
	return Member{Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Address: s.Address, ClientPublicByServer: map[string]string{}, State: "active", Revision: 1}
}
func authority(s Sender) Authority {
	return Authority{Owner: s.Owner, DeviceID: s.DeviceID, MasterPublic: s.MasterPublic, ServerPublic: s.ServerPublic, Address: s.Address, ControlPort: 7448}
}
func request(op string, p any) Request {
	b, _ := json.Marshal(p)
	return Request{V: 7, Op: op, RequestID: "test", Params: b}
}
func invoke(t *testing.T, m *Manager, op string, p any) json.RawMessage {
	t.Helper()
	b, err := m.Execute(context.Background(), request(op, p))
	if err != nil {
		t.Fatalf("%s: %v", op, err)
	}
	return b
}
func initStore(t *testing.T, m *Manager, a Sender, members ...Sender) {
	t.Helper()
	rows := []Member{}
	for _, s := range members {
		rows = append(rows, row(s))
	}
	invoke(t, m, "membership-init", InitParams{OperationID: "init", TailnetID: "tn", Authority: authority(a), Migration: Migration{Source: "directory-0.5.5", SourceDigest: "digest", Completed: true}, Members: rows})
}
func openTest(t *testing.T, s Sender) *Manager {
	t.Helper()
	derived := map[string]string{}
	derive := func(server string) (string, error) {
		if derived[server] == "" {
			derived[server] = key.NewNode().Public().String()
		}
		return derived[server], nil
	}
	m, err := Open(filepath.Join(t.TempDir(), "state", "membership.json"), s, derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { m.Close() })
	return m
}
func TestStoreImportReceiptRevokeAndRestart(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	initStore(t, m, a, a, b) // lost-reply retry
	p := RevokeParams{OperationID: "remove", TailnetID: "tn", DeviceIDs: []string{"b"}, ExpectedRevision: 1, Confirmed: true, Reason: "test"}
	first := invoke(t, m, "member-revoke", p)
	second := invoke(t, m, "member-revoke", p)
	if string(first) != string(second) {
		t.Fatal("replay differs")
	}
	var result RevokeResult
	json.Unmarshal(first, &result)
	if st, err := os.Stat(result.BackupPath); err != nil || st.Mode().Perm() != 0600 {
		t.Fatal("no private backup", err)
	}
	path := m.path
	m.Close()
	m2, err := Open(path, a, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer m2.Close()
	r := invoke(t, m2, "roster-fetch", FetchParams{TailnetID: "tn"})
	var roster Roster
	json.Unmarshal(r, &roster)
	if roster.Revision != 2 || roster.Members[1].State != "tombstone" {
		t.Fatal("lost tombstone")
	}
	p.Reason = "different"
	_, err = m2.Execute(context.Background(), request("member-revoke", p))
	if Code(err) != "OPERATION_CONFLICT" {
		t.Fatal(err)
	}
}
func TestStoreLockAndCorruption(t *testing.T) {
	a := identity("a")
	m := openTest(t, a)
	if other, err := Open(m.path, a, nil, nil); err == nil {
		other.Close()
		t.Fatal("second writer acquired store")
	}
	m.Close()
	os.WriteFile(m.path, []byte(`{"schemaVersion":99}`), 0600)
	if _, err := Open(m.path, a, nil, nil); Code(err) != "MEMBERSHIP_STORE_INVALID" {
		t.Fatal(err)
	}
}
func TestRosterLeaseRollbackAndNoMasterAdmission(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	roster := Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}
	start := time.Now()
	if err := m.ApplyRoster(roster, start); err != nil {
		t.Fatal(err)
	}
	if m.Admits(a.MasterPublic) {
		t.Fatal("master admitted")
	}
	if !m.Readiness().Member {
		t.Fatal("fresh roster not ready")
	}
	if err := m.ApplyRoster(roster, start.Add(-301*time.Second)); err != nil {
		t.Fatal(err)
	}
	if m.Readiness().Member {
		t.Fatal("expired roster ready")
	}
	roster.Revision = 0
	if err := m.ApplyRoster(roster, start); Code(err) != "ROSTER_ROLLBACK" {
		t.Fatal(err)
	}
}
func TestRevokeGuards(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	for _, tc := range []struct {
		ids       []string
		confirmed bool
		code      string
	}{{[]string{"b"}, false, "CONFIRMATION_REQUIRED"}, {[]string{"a"}, true, "LAST_AUTHORITY_REFUSED"}, {[]string{"missing"}, true, "MEMBER_UNKNOWN"}} {
		_, err := m.Execute(context.Background(), request("member-revoke", RevokeParams{OperationID: tc.code, TailnetID: "tn", DeviceIDs: tc.ids, ExpectedRevision: 1, Confirmed: tc.confirmed, Reason: "test"}))
		if Code(err) != tc.code {
			t.Fatalf("want %s got %v", tc.code, err)
		}
	}
}
func TestStrictWire(t *testing.T) {
	for _, data := range []string{`{"v":7,"op":"roster-fetch","params":{"tailnetId":"tn"}}`, `{"v":7,"op":"roster-fetch","requestId":"r","params":{"tailnetId":"tn","tailnetId":"other"}}`, `{"v":7,"op":"roster-fetch","requestId":"r","params":{"tailnetId":"tn","extra":1}}`} {
		if _, err := Parse([]byte(data), false); err == nil {
			t.Fatal("accepted malformed request")
		}
	}
}

func sendControlRedeem(t *testing.T, server *Manager, sender Sender, peer string, params RedeemParams) Response {
	t.Helper()
	client, srv := net.Pipe()
	defer client.Close()
	_ = client.SetDeadline(time.Now().Add(5 * time.Second))
	done := make(chan struct{})
	go func() {
		defer close(done)
		server.ServeControl(srv, peer)
	}()
	req := Request{
		V:         1,
		Op:        "invite-redeem",
		RequestID: "redeem-" + params.OperationID,
		Params:    marshal(params),
		Sender:    &sender,
	}
	if err := json.NewEncoder(client).Encode(req); err != nil {
		t.Fatalf("encode control redeem: %v", err)
	}
	var resp Response
	if err := json.NewDecoder(client).Decode(&resp); err != nil {
		t.Fatalf("decode control redeem: %v", err)
	}
	<-done
	return resp
}

func createInviteV3(t *testing.T, m *Manager, op, tailnetID, spaceID string, expiresAtMs int64) InviteV3 {
	t.Helper()
	raw := invoke(t, m, "invite-create", CreateParams{
		OperationID: op,
		TailnetID:   tailnetID,
		SpaceID:     spaceID,
		ExpiresAtMs: expiresAtMs,
	})
	var out struct {
		Invite InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatalf("unmarshal InviteV3: %v", err)
	}
	return out.Invite
}

func TestInviteV3CreateStrictValidationAndExpiry(t *testing.T) {
	a := identity("a")
	m := openTest(t, a)
	initStore(t, m, a, a)

	for _, bad := range []string{
		`{"v":7,"op":"invite-create","requestId":"r","params":{"operationId":"op1","tailnetId":"tn","owner":"bob","expiresAtMs":1793076000000}}`,
		`{"v":7,"op":"invite-create","requestId":"r","params":{"operationId":"op1","tailnetId":"tn","spaceId":"tn","owner":"bob","expiresAtMs":1793076000000}}`,
		`{"v":7,"op":"invite-create","requestId":"r","params":{"operationId":"op1","tailnetId":"tn","expiresAtMs":1793076000000}}`,
		`{"v":7,"op":"invite-create","requestId":"r","params":{"operationId":"op1","tailnetId":"tn","spaceId":"","expiresAtMs":1793076000000}}`,
	} {
		if _, err := Parse([]byte(bad), false); err == nil {
			t.Fatalf("accepted invalid invite-create: %s", bad)
		}
	}

	now := time.Now()
	if _, err := m.Execute(context.Background(), request("invite-create", CreateParams{
		OperationID: "past", TailnetID: "tn", SpaceID: "tn", ExpiresAtMs: now.Add(-time.Second).UnixMilli(),
	})); Code(err) != "BAD_REQUEST" {
		t.Fatalf("past expiry accepted: %v", err)
	}
	if _, err := m.Execute(context.Background(), request("invite-create", CreateParams{
		OperationID: "over-1h", TailnetID: "tn", SpaceID: "tn", ExpiresAtMs: now.Add(time.Hour + 5*time.Second).UnixMilli(),
	})); Code(err) != "BAD_REQUEST" {
		t.Fatalf("over-1h expiry accepted: %v", err)
	}

	exp := now.Add(30 * time.Minute).UnixMilli()
	raw := invoke(t, m, "invite-create", CreateParams{
		OperationID: "create-sub", TailnetID: "tn", SpaceID: "sub-space", ExpiresAtMs: exp,
	})
	var envelope map[string]map[string]json.RawMessage
	if err := json.Unmarshal(raw, &envelope); err != nil {
		t.Fatal(err)
	}
	invFields := envelope["invite"]
	if _, hasOwner := invFields["owner"]; hasOwner {
		t.Fatalf("InviteV3 must not contain owner: %s", raw)
	}
	if _, hasSpace := invFields["spaceId"]; hasSpace {
		t.Fatalf("InviteV3 must not contain spaceId on wire: %s", raw)
	}
	var created struct {
		Invite InviteV3 `json:"invite"`
	}
	if err := json.Unmarshal(raw, &created); err != nil {
		t.Fatal(err)
	}
	if created.Invite.Version != 3 || created.Invite.Authority.Owner != a.Owner || created.Invite.TailnetID != "tn" {
		t.Fatalf("unexpected InviteV3: %+v", created.Invite)
	}
	if got := m.store.Tailnets["tn"].Invites[created.Invite.InviteID].SpaceID; got != "sub-space" {
		t.Fatalf("durable spaceId = %q, want sub-space", got)
	}

	v2Wire := `{"v":7,"op":"invite-redeem","requestId":"r","params":{"operationId":"red","invite":{"version":2,"tailnetId":"tn","authority":` + string(marshal(authority(a))) + `,"inviteId":"id","token":"tok","owner":"bob","expiresAtMs":1793076000000}}}`
	if _, err := Parse([]byte(v2Wire), false); err == nil {
		t.Fatal("accepted v2 invite with owner field")
	}
	badVer := created.Invite
	badVer.Version = 2
	b := identity("b")
	peerB := key.NewNode().Public().String()
	resp := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID:          "bad-ver",
		Invite:               badVer,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if resp.Event != "error" || resp.Code != "INVITE_VERSION_UNSUPPORTED" {
		t.Fatalf("version=2 redeem = %+v, want INVITE_VERSION_UNSUPPORTED", resp)
	}
}

func TestInviteV3FirstClaimCompetingPeerAndReplayAuth(t *testing.T) {
	a, b, c := identity("a"), identity("b"), identity("c")
	m := openTest(t, a)
	initStore(t, m, a, a)

	inv := createInviteV3(t, m, "inv-root", "tn", "tn", time.Now().Add(30*time.Minute).UnixMilli())
	peerB := key.NewNode().Public().String()
	peerC := key.NewNode().Public().String()

	inCallback := make(chan MemberAdmitParams, 1)
	release := make(chan error, 1)
	var admitCalls atomic.Int32
	m.SetMemberAdmitProvider(func(_ context.Context, req MemberAdmitParams) error {
		admitCalls.Add(1)
		inCallback <- req
		return <-release
	})

	var wg sync.WaitGroup
	var respB Response
	wg.Add(1)
	go func() {
		defer wg.Done()
		respB = sendControlRedeem(t, m, b, peerB, RedeemParams{
			OperationID:          "op-b",
			Invite:               inv,
			ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
		})
	}()

	gotReq := <-inCallback
	if gotReq.TailnetID != "tn" || gotReq.SpaceID != "tn" || gotReq.InviteID != inv.InviteID ||
		gotReq.Owner != b.Owner || gotReq.DeviceID != b.DeviceID || gotReq.Peer != peerB {
		t.Fatalf("unexpected callback payload: %+v", gotReq)
	}

	respC := sendControlRedeem(t, m, c, peerC, RedeemParams{
		OperationID:          "op-c",
		Invite:               inv,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	})
	if respC.Event != "error" || respC.Code != "INVITE_CONSUMED" {
		t.Fatalf("competing peer during callback = %+v, want INVITE_CONSUMED", respC)
	}

	release <- nil
	wg.Wait()
	if respB.Event != "membership-result" {
		t.Fatalf("first claimant failed: %+v", respB)
	}
	if admitCalls.Load() != 1 {
		t.Fatalf("admit calls = %d, want 1", admitCalls.Load())
	}

	respCAfter := sendControlRedeem(t, m, c, peerC, RedeemParams{
		OperationID:          "op-b",
		Invite:               inv,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	})
	if respCAfter.Event != "error" || respCAfter.Code != "INVITE_CONSUMED" {
		t.Fatalf("different peer after commit = %+v, want INVITE_CONSUMED", respCAfter)
	}

	respSpoof := sendControlRedeem(t, m, b, peerC, RedeemParams{
		OperationID:          "op-b",
		Invite:               inv,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if respSpoof.Event != "error" || respSpoof.Code != "MEMBER_CONFLICT" {
		t.Fatalf("wrong transport peer replay = %+v, want MEMBER_CONFLICT", respSpoof)
	}

	badTok := inv
	badTok.Token = "wrong-token"
	respBadTok := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID:          "op-b",
		Invite:               badTok,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if respBadTok.Event != "error" || respBadTok.Code != "INVITE_INVALID" {
		t.Fatalf("wrong token replay = %+v, want INVITE_INVALID", respBadTok)
	}

	replaySame := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID:          "op-b",
		Invite:               inv,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if replaySame.Event != "membership-result" || string(replaySame.Data) != string(respB.Data) {
		t.Fatalf("same-op replay mismatch: %+v", replaySame)
	}
	replayNewOp := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID:          "op-b-retry",
		Invite:               inv,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if replayNewOp.Event != "membership-result" || string(replayNewOp.Data) != string(respB.Data) {
		t.Fatalf("new-op replay mismatch: %+v", replayNewOp)
	}
	if admitCalls.Load() != 1 {
		t.Fatalf("replay re-invoked daemon callback: %d", admitCalls.Load())
	}

	invoke(t, m, "member-revoke", RevokeParams{
		OperationID:      "revoke-b",
		TailnetID:        "tn",
		DeviceIDs:        []string{b.DeviceID},
		ExpectedRevision: m.store.Tailnets["tn"].Revision,
		Confirmed:        true,
		Reason:           "test",
	})
	respRevoked := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID:          "op-b",
		Invite:               inv,
		ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if respRevoked.Event != "error" || respRevoked.Code != "MEMBER_REVOKED" {
		t.Fatalf("revoked replay = %+v, want MEMBER_REVOKED", respRevoked)
	}
}

func TestInviteV3RootRejectsAlreadyPresentOwner(t *testing.T) {
	a, b, c := identity("a"), identity("b"), identity("c")
	m := openTest(t, a)
	initStore(t, m, a, a, b)

	var calls atomic.Int32
	m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error {
		calls.Add(1)
		return nil
	})

	inv := createInviteV3(t, m, "inv-root-check", "tn", "tn", time.Now().Add(30*time.Minute).UnixMilli())

	a2 := identity("a2")
	a2.Owner = a.Owner
	peerA2 := key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, a2, peerA2, RedeemParams{
		OperationID: "a2-join", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerA2},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("authority owner second device = %+v, want MEMBER_CONFLICT", resp)
	}

	b2 := identity("b2")
	b2.Owner = b.Owner
	peerB2 := key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, b2, peerB2, RedeemParams{
		OperationID: "b2-join", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB2},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("existing active owner second device = %+v, want MEMBER_CONFLICT", resp)
	}

	invoke(t, m, "member-revoke", RevokeParams{
		OperationID: "rev-b", TailnetID: "tn", DeviceIDs: []string{b.DeviceID},
		ExpectedRevision: m.store.Tailnets["tn"].Revision, Confirmed: true, Reason: "test",
	})
	if resp := sendControlRedeem(t, m, b2, peerB2, RedeemParams{
		OperationID: "b2-after-revoke", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB2},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("tombstoned owner on root = %+v, want MEMBER_CONFLICT", resp)
	}

	if calls.Load() != 0 {
		t.Fatalf("callback invoked %d times on rejected root owners", calls.Load())
	}
	if state := m.store.Tailnets["tn"].Invites[inv.InviteID].State; state != "issued" {
		t.Fatalf("invite state = %q, want issued", state)
	}

	peerC := key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, c, peerC, RedeemParams{
		OperationID: "c-join", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	}); resp.Event != "membership-result" {
		t.Fatalf("fresh owner C failed: %+v", resp)
	}
	if calls.Load() != 1 {
		t.Fatalf("callback calls = %d, want 1", calls.Load())
	}
}

func TestInviteV3SuborgRequiresActiveRootSameDeviceAndBoundPeer(t *testing.T) {
	a, b, d, e := identity("a"), identity("b"), identity("d"), identity("e")
	m := openTest(t, a)
	initStore(t, m, a, a, b, d, e)

	peerB := key.NewNode().Public().String()
	peerD := key.NewNode().Public().String()
	peerE := key.NewNode().Public().String()
	for _, item := range []struct {
		s    Sender
		peer string
		op   string
	}{
		{b, peerB, "ann-b"},
		{d, peerD, "ann-d"},
		{e, peerE, "ann-e"},
	} {
		req := request("member-announce", AnnounceParams{
			OperationID:          item.op,
			TailnetID:            "tn",
			Address:              item.s.Address,
			ClientPublicByServer: map[string]string{a.ServerPublic: item.peer},
		})
		m.mu.Lock()
		_, err := m.localLocked(req, item.s, item.peer, true)
		m.mu.Unlock()
		if err != nil {
			t.Fatal(err)
		}
	}
	invoke(t, m, "member-revoke", RevokeParams{
		OperationID: "rev-d", TailnetID: "tn", DeviceIDs: []string{d.DeviceID},
		ExpectedRevision: m.store.Tailnets["tn"].Revision, Confirmed: true, Reason: "test",
	})

	var calls []MemberAdmitParams
	var admitErr error
	m.SetMemberAdmitProvider(func(_ context.Context, req MemberAdmitParams) error {
		calls = append(calls, req)
		return admitErr
	})

	subInv := createInviteV3(t, m, "inv-sub", "tn", "suborg-1", time.Now().Add(30*time.Minute).UnixMilli())

	outsider := identity("outsider")
	peerOut := key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, outsider, peerOut, RedeemParams{
		OperationID: "out-sub", Invite: subInv, ClientPublicByServer: map[string]string{a.ServerPublic: peerOut},
	}); resp.Event != "error" || resp.Code != "MEMBER_UNKNOWN" {
		t.Fatalf("outsider on suborg = %+v, want MEMBER_UNKNOWN", resp)
	}

	b2 := identity("b2")
	b2.Owner = b.Owner
	peerB2 := key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, b2, peerB2, RedeemParams{
		OperationID: "b2-sub", Invite: subInv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB2},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("different device of root owner = %+v, want MEMBER_CONFLICT", resp)
	}

	bRotatedMaster := b
	bRotatedMaster.MasterPublic = key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, bRotatedMaster, peerB, RedeemParams{
		OperationID: "b-rot-master", Invite: subInv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("same device with rotated master key = %+v, want MEMBER_CONFLICT", resp)
	}

	bRotatedServer := identity(b.DeviceID)
	bRotatedServer.Owner = b.Owner
	bRotatedServer.MasterPublic = b.MasterPublic
	if resp := sendControlRedeem(t, m, bRotatedServer, peerB, RedeemParams{
		OperationID: "b-rot-server", Invite: subInv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("same device with rotated server key = %+v, want MEMBER_CONFLICT", resp)
	}

	if resp := sendControlRedeem(t, m, d, peerD, RedeemParams{
		OperationID: "d-sub", Invite: subInv, ClientPublicByServer: map[string]string{a.ServerPublic: peerD},
	}); resp.Event != "error" || resp.Code != "MEMBER_REVOKED" {
		t.Fatalf("revoked root member on suborg = %+v, want MEMBER_REVOKED", resp)
	}

	otherPeer := key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, b, otherPeer, RedeemParams{
		OperationID: "b-unbound", Invite: subInv, ClientPublicByServer: map[string]string{a.ServerPublic: otherPeer},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("unbound peer on suborg = %+v, want MEMBER_CONFLICT", resp)
	}

	if len(calls) != 0 || m.store.Tailnets["tn"].Invites[subInv.InviteID].State != "issued" {
		t.Fatalf("invalid suborg attempts called daemon (%d) or claimed invite", len(calls))
	}

	admitErr = fail("MEMBER_CONFLICT")
	if resp := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID: "b-sub-conflict", Invite: subInv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("daemon target conflict = %+v, want MEMBER_CONFLICT", resp)
	}
	if len(calls) != 1 || calls[0].SpaceID != "suborg-1" || calls[0].Peer != peerB {
		t.Fatalf("unexpected callback args: %+v", calls)
	}

	admitErr = nil
	subInv2 := createInviteV3(t, m, "inv-sub-2", "tn", "suborg-2", time.Now().Add(30*time.Minute).UnixMilli())
	respOK := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID: "b-sub-ok", Invite: subInv2, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if respOK.Event != "membership-result" {
		t.Fatalf("suborg redeem failed: %+v", respOK)
	}
	if respE := sendControlRedeem(t, m, e, peerE, RedeemParams{
		OperationID: "e-sub", Invite: subInv2, ClientPublicByServer: map[string]string{a.ServerPublic: peerE},
	}); respE.Event != "error" || respE.Code != "INVITE_CONSUMED" {
		t.Fatalf("competing active root peer on suborg = %+v, want INVITE_CONSUMED", respE)
	}
	beforeCalls := len(calls)
	if replay := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID: "b-sub-ok", Invite: subInv2, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); replay.Event != "membership-result" || string(replay.Data) != string(respOK.Data) || len(calls) != beforeCalls {
		t.Fatalf("suborg replay failed or re-invoked daemon: %+v calls=%d/%d", replay, len(calls), beforeCalls)
	}
}

func TestInviteV3CallbackFailureRepeatableClaimAndRestartRecovery(t *testing.T) {
	a, b, c := identity("a"), identity("b"), identity("c")
	m := openTest(t, a)
	initStore(t, m, a, a)
	storePath := m.path

	inv := createInviteV3(t, m, "inv-recover", "tn", "tn", time.Now().Add(30*time.Minute).UnixMilli())
	peerB := key.NewNode().Public().String()
	peerC := key.NewNode().Public().String()

	if resp := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID: "op-b-1", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); resp.Event != "error" || resp.Code != "AUTHORITY_UNREACHABLE" {
		t.Fatalf("nil callback = %+v, want AUTHORITY_UNREACHABLE", resp)
	}
	if _, exists := m.store.Tailnets["tn"].Members[b.DeviceID]; exists {
		t.Fatal("failed callback added member to roster")
	}
	if got := m.store.Tailnets["tn"].Invites[inv.InviteID]; got.State != "claimed" || got.Peer != peerB || got.Owner != b.Owner || got.DeviceID != b.DeviceID {
		t.Fatalf("claim not persisted: %+v", got)
	}

	if resp := sendControlRedeem(t, m, c, peerC, RedeemParams{
		OperationID: "op-c-1", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	}); resp.Event != "error" || resp.Code != "INVITE_CONSUMED" {
		t.Fatalf("competing peer during failed claim = %+v, want INVITE_CONSUMED", resp)
	}

	derive := m.derive
	m.Close()
	m2, err := Open(storePath, a, derive, nil)
	if err != nil {
		t.Fatalf("reopen after claimed invite: %v", err)
	}
	defer m2.Close()

	if resp := sendControlRedeem(t, m2, c, peerC, RedeemParams{
		OperationID: "op-c-2", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	}); resp.Event != "error" || resp.Code != "INVITE_CONSUMED" {
		t.Fatalf("competing peer after restart = %+v, want INVITE_CONSUMED", resp)
	}

	bWrongOwner := b
	bWrongOwner.Owner = "owner-impostor"
	if resp := sendControlRedeem(t, m2, bWrongOwner, peerB, RedeemParams{
		OperationID: "op-b-mut", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); resp.Event != "error" || resp.Code != "MEMBER_CONFLICT" {
		t.Fatalf("mutated owner on claimed invite = %+v, want MEMBER_CONFLICT", resp)
	}

	var admitCount atomic.Int32
	m2.SetMemberAdmitProvider(func(_ context.Context, req MemberAdmitParams) error {
		admitCount.Add(1)
		if req.TailnetID != "tn" || req.SpaceID != "tn" || req.InviteID != inv.InviteID || req.Owner != b.Owner || req.DeviceID != b.DeviceID || req.Peer != peerB {
			return fail("BAD_REQUEST")
		}
		return nil
	})
	respOK := sendControlRedeem(t, m2, b, peerB, RedeemParams{
		OperationID: "op-b-1", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if respOK.Event != "membership-result" || admitCount.Load() != 1 {
		t.Fatalf("retry after restart failed: %+v calls=%d", respOK, admitCount.Load())
	}

	m2.Close()
	m3, err := Open(storePath, a, derive, nil)
	if err != nil {
		t.Fatalf("reopen after redeemed invite: %v", err)
	}
	defer m3.Close()
	m3.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error {
		t.Fatal("callback must not run on redeemed replay after restart")
		return nil
	})
	respReplay := sendControlRedeem(t, m3, b, peerB, RedeemParams{
		OperationID: "op-b-1", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if respReplay.Event != "membership-result" || string(respReplay.Data) != string(respOK.Data) {
		t.Fatalf("replay after second restart failed: %+v", respReplay)
	}
}

func TestInviteV3ExpiredUnclaimedRejected(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a)

	var called atomic.Int32
	m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error {
		called.Add(1)
		return nil
	})

	inv := createInviteV3(t, m, "inv-exp", "tn", "tn", time.Now().Add(15*time.Millisecond).UnixMilli())
	time.Sleep(30 * time.Millisecond)

	peerB := key.NewNode().Public().String()
	resp := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID: "op-exp", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	})
	if resp.Event != "error" || resp.Code != "INVITE_EXPIRED" || called.Load() != 0 {
		t.Fatalf("expired invite = %+v calls=%d, want INVITE_EXPIRED", resp, called.Load())
	}
}

func TestLegacyStoreCompatibleReadPreservesMembershipAndRejectsV2Wire(t *testing.T) {
	a, b, c := identity("a"), identity("b"), identity("c")
	dir := filepath.Join(t.TempDir(), "state")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	storePath := filepath.Join(dir, "membership.json")

	derivedB := key.NewNode().Public().String()
	rowA := row(a)
	rowB := row(b)
	rowB.ClientPublicByServer[a.ServerPublic] = derivedB
	rowB.Revision = 2
	rowC := Member{
		Owner: c.Owner, DeviceID: c.DeviceID, MasterPublic: c.MasterPublic, ServerPublic: c.ServerPublic,
		ClientPublicByServer: map[string]string{}, Address: "", State: "tombstone", Revision: 3,
	}

	initResult := marshal(map[string]any{"tailnetId": "tn", "revision": 1, "initialized": true})
	initReq := marshal(map[string]any{"op": "membership-init", "params": map[string]any{"operationId": "init-op"}, "sender": Sender{Owner: a.Owner, DeviceID: a.DeviceID, MasterPublic: a.MasterPublic, ServerPublic: a.ServerPublic}})
	v2InviteResult := marshal(map[string]any{
		"invite": map[string]any{
			"version":     2,
			"tailnetId":   "tn",
			"authority":   authority(a),
			"inviteId":    "old-inv-1",
			"token":       "old-token-1",
			"owner":       "owner-d",
			"expiresAtMs": time.Now().Add(10 * time.Minute).UnixMilli(),
		},
	})
	redeemResult := marshal(Roster{
		TailnetID: "tn", Authority: authority(a), Revision: 2,
		Members: []Member{rowA, rowB}, LeaseSeconds: 300, DeviceID: b.DeviceID,
	})

	legacyExp := time.Now().Add(10 * time.Minute).UnixMilli()
	legacy := map[string]any{
		"schemaVersion": 1,
		"tailnets": map[string]any{
			"tn": map[string]any{
				"tailnetId": "tn",
				"authority": authority(a),
				"revision":  3,
				"members": map[string]any{
					a.DeviceID: rowA,
					b.DeviceID: rowB,
					c.DeviceID: rowC,
				},
				"migration": map[string]any{"source": "directory-0.5.5", "sourceDigest": "dig", "completed": true},
				"invites": map[string]any{
					"old-inv-1": map[string]any{"inviteId": "old-inv-1", "token": "old-token-1", "owner": "owner-d", "expiresAtMs": legacyExp, "state": "issued", "deviceId": ""},
					"old-inv-2": map[string]any{"inviteId": "old-inv-2", "token": "old-token-2", "owner": b.Owner, "expiresAtMs": legacyExp, "state": "redeemed", "deviceId": b.DeviceID},
				},
			},
			"closed-tn": map[string]any{
				"tailnetId": "closed-tn",
				"authority": authority(a),
				"revision":  2,
				"members": map[string]any{
					a.DeviceID: Member{Owner: a.Owner, DeviceID: a.DeviceID, MasterPublic: a.MasterPublic, ServerPublic: a.ServerPublic, ClientPublicByServer: map[string]string{}, Address: "", State: "tombstone", Revision: 2},
				},
				"migration":  map[string]any{"source": "new", "sourceDigest": "", "completed": true},
				"invites":    map[string]any{},
				"closed":     true,
				"closedAtMs": 1793000000000,
			},
		},
		"operations": map[string]any{
			"init-op":    map[string]any{"operationId": "init-op", "op": "membership-init", "tailnetId": "tn", "request": json.RawMessage(initReq), "result": json.RawMessage(initResult)},
			"old-inv-op": map[string]any{"operationId": "old-inv-op", "op": "invite-create", "tailnetId": "tn", "request": json.RawMessage(`{}`), "result": json.RawMessage(v2InviteResult)},
			"old-redeem": map[string]any{"operationId": "old-redeem", "op": "invite-redeem", "tailnetId": "tn", "request": json.RawMessage(`{}`), "result": json.RawMessage(redeemResult)},
		},
	}
	legacyBytes := marshal(legacy)
	if err := os.WriteFile(storePath, legacyBytes, 0600); err != nil {
		t.Fatal(err)
	}

	derived := map[string]string{}
	derive := func(server string) (string, error) {
		if derived[server] == "" {
			derived[server] = key.NewNode().Public().String()
		}
		return derived[server], nil
	}
	m, err := Open(storePath, a, derive, nil)
	if err != nil {
		t.Fatalf("legacy store compatible open failed: %v", err)
	}
	defer m.Close()

	if m.store.SchemaVersion != 1 {
		t.Fatalf("schemaVersion = %d, want 1", m.store.SchemaVersion)
	}
	rawDisk, err := os.ReadFile(storePath)
	if err != nil {
		t.Fatal(err)
	}
	if string(rawDisk) != string(legacyBytes) {
		t.Fatal("Open rewrote legacy store file")
	}

	tn := m.store.Tailnets["tn"]
	if tn == nil || tn.Revision != 3 || len(tn.Members) != 3 {
		t.Fatalf("opened store lost membership: %+v", tn)
	}
	if !m.Admits(derivedB) {
		t.Fatal("opened store stopped admitting existing active member derived key")
	}
	if tn.Members[c.DeviceID].State != "tombstone" {
		t.Fatal("opened store lost tombstone")
	}
	if closed := m.store.Tailnets["closed-tn"]; closed == nil || !closed.Closed || closed.ClosedAtMs != 1793000000000 {
		t.Fatalf("opened store lost closed tailnet: %+v", closed)
	}
	if _, ok := tn.Invites["old-inv-1"]; !ok {
		t.Fatal("legacy invite row was auto-cleaned")
	}
	if _, ok := m.store.Operations["old-inv-op"]; !ok {
		t.Fatal("legacy operation receipt was auto-cleaned")
	}
	if _, ok := m.store.Operations["init-op"]; !ok {
		t.Fatal("non-invite operation receipt missing")
	}

	if err := ValidateResult("invite-create", v2InviteResult); err == nil {
		t.Fatal("ValidateResult accepted legacy v2 invite-create on wire")
	}
	if _, err := m.Execute(context.Background(), request("invite-create", CreateParams{
		OperationID: "old-inv-op", TailnetID: "tn", SpaceID: "tn", ExpiresAtMs: time.Now().Add(10 * time.Minute).UnixMilli(),
	})); Code(err) != "OPERATION_CONFLICT" {
		t.Fatalf("reusing legacy invite-create opId = %v, want OPERATION_CONFLICT", err)
	}
	d := identity("d")
	peerD := key.NewNode().Public().String()
	m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error { return nil })
	forgedLegacyV3 := InviteV3{
		Version:     3,
		TailnetID:   "tn",
		Authority:   authority(a),
		InviteID:    "old-inv-1",
		Token:       "old-token-1",
		ExpiresAtMs: legacyExp,
	}
	if resp := sendControlRedeem(t, m, d, peerD, RedeemParams{
		OperationID: "redeem-legacy", Invite: forgedLegacyV3, ClientPublicByServer: map[string]string{a.ServerPublic: peerD},
	}); resp.Event != "error" || resp.Code != "INVITE_INVALID" {
		t.Fatalf("forged v3 redeem against legacy invite = %+v, want INVITE_INVALID", resp)
	}

	inv := createInviteV3(t, m, "v3-after-open", "tn", "tn", time.Now().Add(20*time.Minute).UnixMilli())
	if resp := sendControlRedeem(t, m, d, peerD, RedeemParams{
		OperationID: "redeem-d", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerD},
	}); resp.Event != "membership-result" {
		t.Fatalf("v3 redeem on legacy store failed: %+v", resp)
	}
	m.Close()
	m2, err := Open(storePath, a, derive, nil)
	if err != nil {
		t.Fatalf("reopen after v3 commit on legacy store failed: %v", err)
	}
	defer m2.Close()
	if _, ok := m2.store.Tailnets["tn"].Invites["old-inv-1"]; !ok {
		t.Fatal("legacy invite row lost after subsequent v3 commit")
	}
	if _, ok := m2.store.Tailnets["tn"].Members[d.DeviceID]; !ok {
		t.Fatal("new v3 member lost after reopen")
	}

	badPath := filepath.Join(dir, "bad-v1.json")
	if err := os.WriteFile(badPath, []byte(`{"schemaVersion":1,"tailnets":{"tn":{"tailnetId":"tn","authority":{"owner":""}}},"operations":{}}`), 0600); err != nil {
		t.Fatal(err)
	}
	if bad, err := Open(badPath, a, nil, nil); Code(err) != "MEMBERSHIP_STORE_INVALID" {
		if bad != nil {
			bad.Close()
		}
		t.Fatalf("corrupt v1 store accepted: %v", err)
	}
}

func TestRedemptionProofHelpers(t *testing.T) {
	nonce := [32]byte{1, 2, 3}
	enc := base64.RawURLEncoding.EncodeToString(nonce[:])
	if got, ok := decodeProofBytes(enc); !ok || got != nonce || proofKey(Invite{}) != masterProof || proofKey(Invite{BoundClientPublic: "p"}) != deviceProof {
		t.Fatalf("proofKey or decodeProofBytes valid failed (ok=%v)", ok)
	}
	for i, bad := range []string{"", enc + "=", enc[:42], enc[:42] + "B", "!" + enc[1:]} {
		if _, ok := decodeProofBytes(bad); ok {
			t.Fatalf("decodeProofBytes accepted invalid case %d", i)
		}
	}
	masterPriv, serverPriv := key.NewNode(), key.NewNode()
	derived, err := keys.DeriveClientPrivate(masterPriv, serverPriv.Public())
	if err != nil {
		t.Fatal(err)
	}
	a, b := identity("a"), identity("b")
	a.ServerPublic, b.MasterPublic = serverPriv.Public().String(), masterPriv.Public().String()
	pin, peer := authority(a), derived.Public().String()
	p := RedeemParams{OperationID: "op-1", Invite: InviteV3{Version: 3, TailnetID: "tn", Authority: pin, InviteID: "inv-1", Token: "tok", ExpiresAtMs: 1}, ClientPublicByServer: map[string]string{pin.ServerPublic: peer}}
	req := Request{V: PeerVersion, Op: "invite-redeem", RequestID: "req-1", Params: marshal(p)}
	m := openTest(t, b)
	mk := func(k, sp, gen, n string) json.RawMessage { return marshal(challengeData{k, sp, gen, n}) }
	okMaster := mk(masterProof, "sp-1", "gen-1", enc)
	pipe := func() (net.Conn, net.Conn) {
		t.Helper()
		left, right := net.Pipe()
		t.Cleanup(func() { left.Close(); right.Close() })
		for _, end := range []net.Conn{left, right} {
			if err := end.SetDeadline(time.Now().Add(2 * time.Second)); err != nil {
				t.Fatal(err)
			}
		}
		return left, right
	}
	c0, _ := pipe()
	if Code(m.answerChallenge(c0, req, pin, b, okMaster)) != "INVITE_INVALID" {
		t.Fatal("missing keys must fail INVITE_INVALID")
	}
	m.SetRedemptionKeys(masterPriv, serverPriv)
	if !m.proofKeys.master.Equal(masterPriv) || !m.proofKeys.server.Equal(serverPriv) {
		t.Fatal("SetRedemptionKeys mismatch")
	}
	for _, kind := range []string{masterProof, deviceProof} {
		client, server := pipe()
		done := make(chan struct{})
		var frame []byte
		var readErr error
		go func() {
			defer close(done)
			defer server.Close()
			frame, _, readErr = readControlFrame(server)
		}()
		writeErr := m.answerChallenge(client, req, pin, b, mk(kind, "sp-1", "gen-1", enc))
		_ = client.Close()
		<-done
		var pf proofFrame
		if writeErr != nil || readErr != nil || DecodeFields(frame, &pf) != nil || pf.V != PeerVersion || pf.Op != "invite-proof" || pf.RequestID != req.RequestID {
			t.Fatalf("answerChallenge(%s): writeErr=%v readErr=%v v=%d op=%q reqId=%q", kind, writeErr, readErr, pf.V, pf.Op, pf.RequestID)
		}
		mac, ok := decodeProofBytes(pf.MAC)
		ctx, devCtx := proofContext(p, peer, b.MasterPublic, "sp-1", "gen-1", nonce), proofContext(p, peer, "", "sp-1", "gen-1", nonce)
		if !ok || (kind == masterProof && !redeemproof.Verify(serverPriv, ctx, mac)) || (kind == deviceProof && !redeemproof.VerifyDevice(serverPriv, devCtx, mac)) {
			t.Fatalf("%s proof verify failed (ok=%v)", kind, ok)
		}
	}
	for i, d := range []json.RawMessage{json.RawMessage(`{`), mk(masterProof, "", "gen-1", enc), mk(masterProof, "sp-1", "", enc), mk(masterProof, "sp-1", "gen-1", "short"), mk("other", "sp-1", "gen-1", enc)} {
		if got := Code(m.answerChallenge(c0, req, pin, b, d)); got != "BAD_REQUEST" {
			t.Fatalf("bad challenge case %d: code=%q", i, got)
		}
	}
	if Code(m.answerChallenge(c0, req, authority(b), b, okMaster)) != "BAD_REQUEST" {
		t.Fatal("mismatched authority accepted")
	}
	if Code(m.answerChallenge(c0, req, pin, identity("x"), okMaster)) != "INVITE_INVALID" {
		t.Fatal("mismatched master accepted")
	}
	badPin, badRequest := pin, req
	badPin.ServerPublic = "bad-key"
	p.Invite.Authority = badPin
	badRequest.Params = marshal(p)
	if Code(m.answerChallenge(c0, badRequest, badPin, b, mk(deviceProof, "sp-1", "gen-1", enc))) != "BAD_REQUEST" {
		t.Fatal("malformed authority key accepted")
	}
	_ = c0.Close()
	if Code(m.answerChallenge(c0, req, pin, b, okMaster)) != "AUTHORITY_UNREACHABLE" {
		t.Fatal("closed conn must return AUTHORITY_UNREACHABLE")
	}
}

func TestWithdrawResultValidation(t *testing.T) {
	c := identity("member")
	unconsumed := WithdrawResult{TailnetID: "tn", SpaceID: "sp", InviteID: "inv-1", Generation: "gen-1", State: InviteStateWithdrawn, Withdrawn: true}
	consumed := unconsumed
	consumed.Consumed, consumed.Owner, consumed.DeviceID = true, c.Owner, c.DeviceID
	consumed.MasterPublic, consumed.ServerPublic, consumed.Peer = c.MasterPublic, c.ServerPublic, key.NewNode().Public().String()
	if !validWithdrawResult(unconsumed) || !validWithdrawResult(consumed) {
		t.Fatal("rejected valid withdraw result")
	}
	for name, edit := range map[string]func(*WithdrawResult){
		"not withdrawn":      func(r *WithdrawResult) { r.Withdrawn = false },
		"wrong state":        func(r *WithdrawResult) { r.State = InviteStateRedeemed },
		"missing tailnet":    func(r *WithdrawResult) { r.TailnetID = "" },
		"missing space":      func(r *WithdrawResult) { r.SpaceID = "" },
		"missing invite":     func(r *WithdrawResult) { r.InviteID = "" },
		"missing generation": func(r *WithdrawResult) { r.Generation = "" },
		"unconsumed full":    func(r *WithdrawResult) { r.Consumed = false },
		"unconsumed partial": func(r *WithdrawResult) { *r = unconsumed; r.Owner = c.Owner },
		"unconsumed flag":    func(r *WithdrawResult) { *r = unconsumed; r.Withdrawn = false },
		"consumed partial":   func(r *WithdrawResult) { r.Peer = "" },
		"malformed peer":     func(r *WithdrawResult) { r.Peer = "bad-key" },
		"aliased peer":       func(r *WithdrawResult) { r.Peer = r.MasterPublic },
		"aliased server":     func(r *WithdrawResult) { r.MasterPublic = r.ServerPublic },
	} {
		r := consumed
		edit(&r)
		if validWithdrawResult(r) {
			t.Errorf("accepted invalid withdraw result: %s", name)
		}
	}
}
