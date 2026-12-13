package membership

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"tailscale.com/types/key"
)

func TestRetiredOrgLeaveNoticeIsRejected(t *testing.T) {
	if IsOp("org-leave-notice") {
		t.Fatal("org-leave-notice must be retired")
	}
	local := []byte(`{"v":7,"op":"org-leave-notice","requestId":"notice","params":{"tailnetId":"tn","spaceId":"tn"}}`)
	if _, err := Parse(local, false); Code(err) != "BAD_REQUEST" {
		t.Fatalf("local parse code = %q, want BAD_REQUEST", Code(err))
	}
	sender := identity("b")
	remote, _ := json.Marshal(Request{
		V:         1,
		Op:        "org-leave-notice",
		RequestID: "notice",
		Sender:    &sender,
		Params:    marshal(map[string]string{"tailnetId": "tn", "spaceId": "tn"}),
	})
	if _, err := Parse(remote, true); Code(err) != "BAD_REQUEST" {
		t.Fatalf("remote parse code = %q, want BAD_REQUEST", Code(err))
	}
}

func TestControlResponseRequiresCompleteFrame(t *testing.T) {
	for _, mode := range []string{"deadline-partial", "eof-partial", "eof-valid-json", "complete", "malformed-complete"} {
		t.Run(mode, func(t *testing.T) {
			a, b := identity("a"), identity("b")
			m := openTest(t, b)
			data, _ := json.Marshal(Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300})
			full, _ := json.Marshal(Response{V: 1, Event: "membership-result", RequestID: "framing", Op: "roster-fetch", Data: data})
			payload := []byte(`{"v":1,"event":"membership-result",`)
			if mode == "eof-valid-json" || mode == "complete" {
				payload = full
			}
			if mode == "complete" {
				payload = append(payload, '\n')
			}
			if mode == "malformed-complete" {
				payload = []byte("{broken}\n")
			}
			done := make(chan struct{})
			m.dial = func(ctx context.Context, _ Authority) (net.Conn, error) {
				client, server := net.Pipe()
				go func() {
					defer close(done)
					defer server.Close()
					server.SetDeadline(time.Now().Add(time.Second))
					bufio.NewReader(server).ReadString('\n')
					server.Write(payload)
					if mode == "deadline-partial" {
						<-ctx.Done()
					}
				}()
				return client, nil
			}
			ctx, cancel := context.WithTimeout(context.Background(), 100*time.Millisecond)
			defer cancel()
			_, err := m.exchange(ctx, authority(a), Request{V: 7, Op: "roster-fetch", RequestID: "framing", Params: json.RawMessage(`{"tailnetId":"tn"}`)}, b)
			if mode == "complete" {
				if err != nil {
					t.Fatal(err)
				}
			} else if mode == "malformed-complete" {
				if Code(err) != "BAD_REQUEST" {
					t.Fatalf("complete malformed response: %v", err)
				}
			} else {
				if Code(err) != "AUTHORITY_UNREACHABLE" {
					t.Fatalf("incomplete response classified as %s", Code(err))
				}
				raw, message := Diagnostic(err)
				var detail map[string]any
				json.Unmarshal(raw, &detail)
				if detail["bytesReceived"] != float64(len(payload)) || !ValidateDiagnostic(raw) {
					t.Fatalf("missing safe byte count: %s %s", raw, message)
				}
				want := "transport-failed"
				if mode == "deadline-partial" {
					want = "deadline-exceeded"
				}
				if detail["cause"] != want {
					t.Fatalf("wrong incomplete frame cause: %s", raw)
				}
			}
			select {
			case <-done:
			case <-time.After(time.Second):
				t.Fatal("fixture peer did not stop")
			}
		})
	}
}

func TestInvitationDecisionConsumerStates(t *testing.T) {
	issued := InviteDecision{TailnetID: "root", SpaceID: "child", InviteID: "i",
		Generation: "g", State: InviteStateIssued, BoundSubject: "uid"}
	consumer := identity("member")
	redeemed, expired := issued, issued
	redeemed.State, expired.State = InviteStateRedeemed, InviteStateExpired
	redeemed.Owner, redeemed.DeviceID = consumer.Owner, consumer.DeviceID
	redeemed.MasterPublic, redeemed.ServerPublic = consumer.MasterPublic, consumer.ServerPublic
	redeemed.Peer = key.NewNode().Public().String()
	for _, decision := range []InviteDecision{issued, redeemed, expired} {
		if !validInviteDecision(decision) {
			t.Fatalf("rejected complete %s decision", decision.State)
		}
		decision.State = InviteStateWithdrawn
		if !validInviteDecision(decision) {
			t.Fatal("withdrawal lost the original consumption state")
		}
		decision.Peer = decision.MasterPublic
		decision.DeviceID = "incomplete"
		if validInviteDecision(decision) {
			t.Fatal("withdrawal accepted an incomplete or aliased consumer")
		}
	}
	for name, change := range map[string]func(*InviteDecision){
		"missing generation": func(d *InviteDecision) { d.Generation = "" },
		"missing scope":      func(d *InviteDecision) { d.SpaceID = "" },
		"prefixed subject":   func(d *InviteDecision) { d.BoundSubject = "user:uid" },
		"issued with owner":  func(d *InviteDecision) { d.State = InviteStateIssued },
		"expired with owner": func(d *InviteDecision) { d.State = InviteStateExpired },
		"partial consumer":   func(d *InviteDecision) { d.Peer = "" },
		"reused server key":  func(d *InviteDecision) { d.Peer = d.ServerPublic },
		"retired state":      func(d *InviteDecision) { d.State = "claimed" },
	} {
		decision := redeemed
		change(&decision)
		if validInviteDecision(decision) {
			t.Errorf("accepted %s", name)
		}
	}
}

func TestRejectIdentityReplacementAndMissingTombstone(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	original := Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}
	if err := m.ApplyRoster(original, time.Now()); err != nil {
		t.Fatal(err)
	}
	changed := original
	changed.Revision = 2
	changed.Members = []Member{row(a), row(b)}
	changed.Members[1].MasterPublic = key.NewNode().Public().String()
	if err := m.ApplyRoster(changed, time.Now()); Code(err) != "MEMBER_CONFLICT" {
		t.Fatal("implicit key replacement", err)
	}
	changed.Members = []Member{row(a)}
	if err := m.ApplyRoster(changed, time.Now()); Code(err) != "ROSTER_ROLLBACK" {
		t.Fatal("missing prior row accepted", err)
	}
}
func TestLeaseDeadlineEmitsWithoutRefreshTick(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	expired := make(chan struct{}, 1)
	m.SetHooks(func(_ string, _ uint64, code string) {
		if code == "MEMBERSHIP_LEASE_EXPIRED" {
			expired <- struct{}{}
		}
	}, nil)
	if err := m.ApplyRoster(Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}, time.Now().Add(-Lease+100*time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	select {
	case <-expired:
	case <-time.After(500 * time.Millisecond):
		t.Fatal("lease expiry waits for maintenance tick")
	}
}

func TestRepinRequiresRestart(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	m.SetHooks(nil, func() bool { return true })
	invoke(t, m, "authority-repin", RepinParams{"repin", "tn", authority(a), 1, true})
	if m.Readiness().Member {
		t.Fatal("repin reopened networking before restart")
	}
}
func TestRejectNullSenderAndOversizedRevision(t *testing.T) {
	for _, s := range []string{`{"v":7,"op":"roster-fetch","requestId":"r","params":{"tailnetId":"tn"},"sender":null}`, `{"v":7,"op":"member-revoke","requestId":"r","params":{"operationId":"op","tailnetId":"tn","deviceIds":["b"],"expectedRevision":9007199254740992,"confirmed":true,"reason":"test"}}`} {
		if _, err := Parse([]byte(s), false); err == nil {
			t.Fatal("invalid shape accepted")
		}
	}
}

func TestRemoteSelfLeaveLostReply(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	r := request("member-revoke", RevokeParams{OperationID: "leave", TailnetID: "tn", DeviceIDs: []string{"b"}, ExpectedRevision: 1, Confirmed: true, Reason: "leave"})
	m.mu.Lock()
	first, err := m.localLocked(r, b, "", true)
	second, again := m.localLocked(r, b, "", true)
	m.mu.Unlock()
	if err != nil || again != nil || string(first) != string(second) {
		t.Fatalf("lost reply cannot retry: %v %v", err, again)
	}
}
func TestCorruptStoreDuplicateKeys(t *testing.T) {
	a := identity("a")
	m := openTest(t, a)
	m.Close()
	os.WriteFile(m.path, []byte(`{"schemaVersion":9,"schemaVersion":1,"tailnets":{},"operations":{}}`), 0600)
	if reopened, err := Open(m.path, a, nil, nil); err == nil {
		reopened.Close()
		t.Fatal("accepted duplicate store keys")
	}
}
func TestRemoteControlBootstrapInviteAndTransportBinding(t *testing.T) {
	a, b := identity("a"), identity("b")
	authority := openTest(t, a)
	initStore(t, authority, a, a, b)
	derived := key.NewNode().Public().String()
	dial := func(ctx context.Context, pin Authority) (net.Conn, error) {
		client, server := net.Pipe()
		go authority.ServeControl(server, derived)
		return client, nil
	}
	member, err := Open(filepath.Join(t.TempDir(), "state", "membership.json"), b, func(string) (string, error) { return derived, nil }, dial)
	if err != nil {
		t.Fatal(err)
	}
	defer member.Close()
	initStore(t, member, a)
	invoke(t, member, "roster-fetch", FetchParams{"tn"})
	if !member.Readiness().Member || authority.Admits(b.MasterPublic) {
		t.Fatal("invalid bootstrap readiness/admission")
	}
	invoke(t, member, "member-announce", AnnounceParams{"announce", "tn", b.Address, map[string]string{}})
	if !authority.Admits(derived) {
		t.Fatal("announced derived key denied")
	}
	authority.SetMemberAdmitProvider(func(context.Context, MemberAdmitParams) error { return nil })
	var created struct {
		Invite InviteV3 `json:"invite"`
	}
	json.Unmarshal(invoke(t, authority, "invite-create", CreateParams{OperationID: "invite", TailnetID: "tn", SpaceID: "tn", ExpiresAtMs: time.Now().Add(time.Hour - time.Second).UnixMilli()}), &created)
	c := identity("c")
	wrongResp := sendControlRedeem(t, authority, c, "wrong-peer", RedeemParams{OperationID: "redeem", Invite: created.Invite, ClientPublicByServer: map[string]string{a.ServerPublic: key.NewNode().Public().String()}})
	if wrongResp.Event != "error" || wrongResp.Code != "MEMBER_CONFLICT" {
		t.Fatal("wrong transport admitted", wrongResp)
	}
	peerC := key.NewNode().Public().String()
	okResp := sendControlRedeem(t, authority, c, peerC, RedeemParams{OperationID: "redeem", Invite: created.Invite, ClientPublicByServer: map[string]string{a.ServerPublic: peerC}})
	if okResp.Event != "membership-result" {
		t.Fatal(okResp)
	}
	var roster Roster
	json.Unmarshal(okResp.Data, &roster)
	if roster.DeviceID != "c" || len(roster.Members) != 3 {
		t.Fatal("bad redemption")
	}
}
func TestRedeemedInviteCannotRenewRevokedMember(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	m.SetMemberAdmitProvider(func(context.Context, MemberAdmitParams) error { return nil })
	initStore(t, m, a, a)
	var out struct {
		Invite InviteV3 `json:"invite"`
	}
	json.Unmarshal(invoke(t, m, "invite-create", CreateParams{OperationID: "invite", TailnetID: "tn", SpaceID: "tn", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli()}), &out)
	derived := key.NewNode().Public().String()
	if resp := sendControlRedeem(t, m, b, derived, RedeemParams{"redeem", out.Invite, map[string]string{a.ServerPublic: derived}}); resp.Event != "membership-result" {
		t.Fatal(resp)
	}
	invoke(t, m, "member-revoke", RevokeParams{"remove", "tn", []string{"b"}, 2, true, "test"})
	if resp := sendControlRedeem(t, m, b, derived, RedeemParams{"redeem", out.Invite, map[string]string{a.ServerPublic: derived}}); resp.Event != "error" || resp.Code != "MEMBER_REVOKED" {
		t.Fatal("old invite renewed revoked member", resp)
	}
}

func TestAutomaticAnnouncementFrozenAcrossRestart(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	m.derive = func(string) (string, error) { return key.NewNode().Public().String(), nil }
	req := request("member-announce", AnnounceParams{"frozen", "tn", a.Address, map[string]string{}})
	m.mu.Lock()
	first, err := m.expandLocked(req, m.store.Tailnets["tn"])
	m.mu.Unlock()
	if err != nil {
		t.Fatal(err)
	}
	path := m.path
	m.Close()
	again, err := Open(path, a, func(string) (string, error) { return "", fail("DERIVED_AGAIN") }, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer again.Close()
	again.mu.Lock()
	second, err := again.expandLocked(req, again.store.Tailnets["tn"])
	again.mu.Unlock()
	if err != nil || string(first.Params) != string(second.Params) {
		t.Fatal("announcement was not durable", err)
	}
}

func TestUncertainWriteFailsClosedUntilReopen(t *testing.T) {
	a := identity("a")
	m := openTest(t, a)
	initStore(t, m, a, a)
	if !m.Readiness().Member {
		t.Fatal("authority not ready")
	}
	if err := os.Chmod(filepath.Dir(m.path), 0755); err != nil {
		t.Fatal(err)
	}
	m.mu.Lock()
	err := m.commit(cloneStore(m.store))
	m.mu.Unlock()
	os.Chmod(filepath.Dir(m.path), 0700)
	if Code(err) != "MEMBERSHIP_STORE_INVALID" || m.Readiness().Member {
		t.Fatal("failed write kept admission", err)
	}
	if _, err := m.Execute(context.Background(), request("roster-fetch", FetchParams{"tn"})); Code(err) != "MEMBERSHIP_STORE_INVALID" {
		t.Fatal("uncertain store served roster", err)
	}
}

func TestBackupFailureAndAtomicRevoke(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	os.Chmod(filepath.Dir(m.path), 0755)
	defer os.Chmod(filepath.Dir(m.path), 0700)
	_, err := m.Execute(context.Background(), request("member-revoke", RevokeParams{"revoke", "tn", []string{"b"}, 1, true, "test"}))
	if Code(err) != "MEMBERSHIP_BACKUP_FAILED" {
		t.Fatal(err)
	}
	if m.store.Tailnets["tn"].Members["b"].State != "active" || m.store.Tailnets["tn"].Revision != 1 {
		t.Fatal("failed backup mutated store")
	}
}
func TestMultiTailnetAdmissionAndExpiry(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	d := key.NewNode().Public().String()
	ra := row(a)
	ra.ClientPublicByServer[b.ServerPublic] = d
	roster := Roster{"tn", authority(a), 1, []Member{ra, row(b)}, 300, "", false, 0}
	if err := m.ApplyRoster(roster, time.Now()); err != nil {
		t.Fatal(err)
	}
	invoke(t, m, "membership-init", InitParams{"second", "other", authority(a), Migration{"new", "", true}, []Member{}})
	roster.TailnetID = "other"
	if err := m.ApplyRoster(roster, time.Now()); err != nil {
		t.Fatal(err)
	}
	m.mu.Lock()
	m.leases["tn"] = time.Now().Add(-time.Second)
	m.mu.Unlock()
	m.Expire()
	if !m.Admits(d) {
		t.Fatal("one expiry cut off other membership")
	}
	m.mu.Lock()
	m.leases["other"] = time.Now().Add(-time.Second)
	m.mu.Unlock()
	m.Expire()
	if m.Admits(d) || m.Readiness().Member {
		t.Fatal("expiry did not close admission")
	}
	path := m.path
	m.Close()
	again, err := Open(path, b, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer again.Close()
	if again.Readiness().Member || again.Admits(d) {
		t.Fatal("restart restored lease")
	}
}

func TestTailnetShutdownIsConfirmedAuthorityTerminalAndRevokesMembers(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	ctx := context.Background()
	if _, err := m.Execute(ctx, request("tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: 1, Confirmed: false, Reason: "org-delete"})); Code(err) != "CONFIRMATION_REQUIRED" {
		t.Fatal("unconfirmed shutdown accepted", err)
	}
	if _, err := m.Execute(ctx, request("tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: 7, Confirmed: true, Reason: "org-delete"})); Code(err) != "REVISION_CONFLICT" {
		t.Fatal("stale shutdown accepted", err)
	}
	if m.store.Tailnets["tn"].Revision != 1 {
		t.Fatal("refused shutdown mutated the store")
	}
	member := openTest(t, b)
	initStore(t, member, a)
	if err := member.ApplyRoster(Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}, time.Now()); err != nil {
		t.Fatal(err)
	}
	if _, err := member.Execute(ctx, request("tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: 1, Confirmed: true, Reason: "org-delete"})); Code(err) != "AUTHORITY_REQUIRED" {
		t.Fatal("non-authority shutdown accepted", err)
	}
	data := invoke(t, m, "tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: 1, Confirmed: true, Reason: "org-delete"})
	var shutdown struct {
		TailnetID   string `json:"tailnetId"`
		Revision    uint64 `json:"revision"`
		Closed      bool   `json:"closed"`
		ClosedAtMs  int64  `json:"closedAtMs"`
		BackupPath  string `json:"backupPath"`
		Propagation string `json:"propagation"`
	}
	json.Unmarshal(data, &shutdown)
	if !shutdown.Closed || shutdown.Revision != 2 || shutdown.ClosedAtMs <= 0 || shutdown.BackupPath == "" || shutdown.Propagation != "lease-bounded" {
		t.Fatalf("bad shutdown receipt: %s", data)
	}
	tn := m.store.Tailnets["tn"]
	if !tn.Closed || tn.Revision != 2 {
		t.Fatal("shutdown did not close the tailnet terminally")
	}
	for _, row := range tn.Members {
		if row.State != "tombstone" || row.Address != "" || len(row.ClientPublicByServer) != 0 {
			t.Fatal("shutdown left an active member row", row.DeviceID)
		}
	}
	if m.Readiness().Member {
		t.Fatal("closed authority kept admitting")
	}
	replayed, err := m.Execute(ctx, request("tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: 1, Confirmed: true, Reason: "org-delete"}))
	if err != nil || string(replayed) != string(data) {
		t.Fatal("shutdown receipt is not replayable", err)
	}
	if _, err := m.Execute(ctx, request("member-announce", AnnounceParams{OperationID: "after", TailnetID: "tn", Address: a.Address, ClientPublicByServer: map[string]string{}})); Code(err) != "MEMBER_REVOKED" {
		t.Fatal("announce survived shutdown", err)
	}
	if _, err := m.Execute(ctx, request("invite-create", CreateParams{OperationID: "invite", TailnetID: "tn", SpaceID: "tn", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli()})); Code(err) != "MEMBER_REVOKED" {
		t.Fatal("invite creation survived shutdown", err)
	}
	fetched := invoke(t, m, "roster-fetch", FetchParams{TailnetID: "tn"})
	var roster Roster
	json.Unmarshal(fetched, &roster)
	if !roster.Closed || roster.Revision != 2 {
		t.Fatal("closed roster no longer answers roster-fetch")
	}
	var status Status
	json.Unmarshal(invoke(t, m, "membership-status", struct {
		TailnetID string `json:"tailnetId,omitempty"`
	}{}), &status)
	if len(status.Tailnets) != 1 || !status.Tailnets[0].Closed {
		t.Fatal("status does not report the closed tailnet")
	}
}

func TestTailnetForgetRequiresClosedRosterOrDeletedProof(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	if err := m.ApplyRoster(Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}, time.Now()); err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	if _, err := m.Execute(ctx, request("tailnet-forget", ForgetParams{OperationID: "forget", TailnetID: "tn", OrgDeleted: false})); Code(err) != "CONFIRMATION_REQUIRED" {
		t.Fatal("forget without proof accepted", err)
	}
	if m.store.Tailnets["tn"] == nil {
		t.Fatal("refused forget deleted the tailnet")
	}
	invoke(t, m, "tailnet-forget", ForgetParams{OperationID: "forget", TailnetID: "tn", OrgDeleted: true})
	if m.store.Tailnets["tn"] != nil {
		t.Fatal("forget did not remove the local tailnet entry")
	}
	for _, receipt := range m.store.Operations {
		if receipt.TailnetID == "tn" {
			t.Fatal("forget left a receipt referencing the removed tailnet")
		}
	}
	if _, err := m.Execute(ctx, request("roster-fetch", FetchParams{TailnetID: "tn"})); Code(err) != "MEMBERSHIP_NOT_INITIALIZED" {
		t.Fatal("forgotten tailnet still serves rosters", err)
	}
}

func TestClosedRosterStopsMemberAdmissionAndAnnounce(t *testing.T) {
	a, b := identity("a"), identity("b")
	authorityManager := openTest(t, a)
	initStore(t, authorityManager, a, a, b)
	m := openTest(t, b)
	initStore(t, m, a)
	if err := m.ApplyRoster(Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}, time.Now()); err != nil {
		t.Fatal(err)
	}
	invoke(t, authorityManager, "tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: 1, Confirmed: true, Reason: "org-delete"})
	var closed Roster
	json.Unmarshal(invoke(t, authorityManager, "roster-fetch", FetchParams{TailnetID: "tn"}), &closed)
	if !closed.Closed {
		t.Fatal("authority did not publish a closed roster")
	}
	if err := m.ApplyRoster(closed, time.Now()); err != nil {
		t.Fatal("member rejected the closed roster", err)
	}
	if !m.store.Tailnets["tn"].Closed || m.Readiness().Member {
		t.Fatal("closed roster did not stop member admission")
	}
	if _, err := m.Execute(context.Background(), request("member-announce", AnnounceParams{OperationID: "announce", TailnetID: "tn", Address: b.Address, ClientPublicByServer: map[string]string{}})); Code(err) != "MEMBER_REVOKED" {
		t.Fatal("announce survived a closed roster", err)
	}
	invoke(t, m, "tailnet-forget", ForgetParams{OperationID: "forget", TailnetID: "tn", OrgDeleted: false})
	if m.store.Tailnets["tn"] != nil {
		t.Fatal("member could not forget a closed tailnet")
	}
}

func TestTailnetForgetRefusesTheAuthorityOfAnOpenTailnet(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	ctx := context.Background()
	if _, err := m.Execute(ctx, request("tailnet-forget", ForgetParams{OperationID: "forget", TailnetID: "tn", OrgDeleted: true})); Code(err) != "LAST_AUTHORITY_REFUSED" {
		t.Fatal("authority forgot its open tailnet", err)
	}
	if tn := m.store.Tailnets["tn"]; tn == nil || tn.Closed {
		t.Fatal("refused forget changed the open tailnet")
	}
	invoke(t, m, "tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: m.store.Tailnets["tn"].Revision, Confirmed: true, Reason: "org-delete"})
	invoke(t, m, "tailnet-forget", ForgetParams{OperationID: "forget", TailnetID: "tn", OrgDeleted: false})
	if m.store.Tailnets["tn"] != nil {
		t.Fatal("authority could not forget its closed tailnet")
	}
}

func redeemIntoTailnet(t *testing.T) (*Manager, string) {
	t.Helper()
	a, b := identity("a"), identity("b")
	auth := openTest(t, a)
	initStore(t, auth, a, a)
	auth.SetMemberAdmitProvider(func(context.Context, MemberAdmitParams) error { return nil })
	inv := createInviteV3(t, auth, "inv-left", "tn", "tn", time.Now().Add(time.Hour).UnixMilli())
	memberPeer := key.NewNode().Public().String()
	dial := func(context.Context, Authority) (net.Conn, error) {
		client, server := net.Pipe()
		go auth.ServeControl(server, memberPeer)
		return client, nil
	}
	member, err := Open(filepath.Join(t.TempDir(), "state", "membership.json"), b, func(string) (string, error) { return memberPeer, nil }, dial)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { member.Close() })
	invoke(t, member, "invite-redeem", RedeemParams{OperationID: "redeem-left", Invite: inv})
	authPeer := member.store.Tailnets["tn"].Members[a.DeviceID].ClientPublicByServer[b.ServerPublic]
	if authPeer == "" || !member.Admits(authPeer) || member.leases["tn"].IsZero() {
		t.Fatal("redeemed member is not admitting the authority")
	}
	return member, authPeer
}

func TestTailnetForgetLeftAllowsMemberToForgetOpenTailnet(t *testing.T) {
	m, authPeer := redeemIntoTailnet(t)
	data, err := m.Execute(context.Background(), request("tailnet-forget", map[string]any{"operationId": "forget-left", "tailnetId": "tn", "left": true}))
	if err != nil {
		t.Fatalf("tailnet-forget left failed: %v", err)
	}
	var out struct {
		TailnetID string `json:"tailnetId"`
		Forgotten bool   `json:"forgotten"`
	}
	if err := json.Unmarshal(data, &out); err != nil || out.TailnetID != "tn" || !out.Forgotten {
		t.Fatalf("unexpected forget result: %s (%v)", data, err)
	}
	var status Status
	json.Unmarshal(invoke(t, m, "membership-status", struct {
		TailnetID string `json:"tailnetId,omitempty"`
	}{}), &status)
	if len(status.Tailnets) != 0 {
		t.Fatalf("membership-status still lists tailnets: %+v", status.Tailnets)
	}
	if m.Admits(authPeer) {
		t.Fatal("former authority peer is still admitted")
	}
	if _, ok := m.leases["tn"]; ok {
		t.Fatal("lease for forgotten tailnet still exists")
	}
}

func TestTailnetForgetLeftRefusesAuthorityOfOpenTailnet(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	if _, err := m.Execute(context.Background(), request("tailnet-forget", map[string]any{"operationId": "forget-auth-left", "tailnetId": "tn", "left": true})); Code(err) != "LAST_AUTHORITY_REFUSED" {
		t.Fatalf("authority forget with left=true = %v, want LAST_AUTHORITY_REFUSED", err)
	}
	if tn := m.store.Tailnets["tn"]; tn == nil || tn.Closed {
		t.Fatal("refused forget changed the open tailnet")
	}
}

func TestTailnetForgetWithoutProofRefusesOpenTailnet(t *testing.T) {
	m, _ := redeemIntoTailnet(t)
	if _, err := m.Execute(context.Background(), request("tailnet-forget", map[string]any{"operationId": "forget-none", "tailnetId": "tn", "orgDeleted": false})); Code(err) != "CONFIRMATION_REQUIRED" {
		t.Fatalf("forget without flags = %v, want CONFIRMATION_REQUIRED", err)
	}
	if m.store.Tailnets["tn"] == nil {
		t.Fatal("refused forget removed the tailnet")
	}
}

func TestTailnetForgetLeftRepeatReturnsNotInitialized(t *testing.T) {
	m, _ := redeemIntoTailnet(t)
	ctx := context.Background()
	if _, err := m.Execute(ctx, request("tailnet-forget", map[string]any{"operationId": "forget-left-1", "tailnetId": "tn", "left": true})); err != nil {
		t.Fatalf("initial forget failed: %v", err)
	}
	if _, err := m.Execute(ctx, request("tailnet-forget", map[string]any{"operationId": "forget-left-2", "tailnetId": "tn", "left": true})); Code(err) != "MEMBERSHIP_NOT_INITIALIZED" {
		t.Fatalf("repeat forget = %v, want MEMBERSHIP_NOT_INITIALIZED", err)
	}
}

func TestTailnetForgetValidationRejectsUnknownKeysAndBothFalse(t *testing.T) {
	m, _ := redeemIntoTailnet(t)
	ctx := context.Background()
	if _, err := m.Execute(ctx, request("tailnet-forget", map[string]any{"operationId": "forget-both-false", "tailnetId": "tn", "orgDeleted": false, "left": false})); Code(err) != "CONFIRMATION_REQUIRED" {
		t.Fatalf("both flags false = %v, want CONFIRMATION_REQUIRED", err)
	}
	if _, err := m.Execute(ctx, request("tailnet-forget", map[string]any{"operationId": "forget-extra", "tailnetId": "tn", "left": true, "extra": true})); Code(err) != "BAD_REQUEST" {
		t.Fatalf("unknown key = %v, want BAD_REQUEST", err)
	}
}

func TestMemberFetchesClosedRosterRemotelyAfterAuthorityRestart(t *testing.T) {
	a, b := identity("a"), identity("b")
	authority := openTest(t, a)
	initStore(t, authority, a, a, b)
	derived := key.NewNode().Public().String()
	current := authority
	dial := func(ctx context.Context, pin Authority) (net.Conn, error) {
		client, server := net.Pipe()
		go current.ServeControl(server, derived)
		return client, nil
	}
	member, err := Open(filepath.Join(t.TempDir(), "state", "membership.json"), b, func(string) (string, error) { return derived, nil }, dial)
	if err != nil {
		t.Fatal(err)
	}
	defer member.Close()
	initStore(t, member, a)
	invoke(t, member, "roster-fetch", FetchParams{"tn"})
	if !member.Readiness().Member {
		t.Fatal("member did not become ready before shutdown")
	}
	invoke(t, authority, "tailnet-shutdown", ShutdownParams{OperationID: "shut", TailnetID: "tn", ExpectedRevision: authority.store.Tailnets["tn"].Revision, Confirmed: true, Reason: "org-delete"})
	path := authority.path
	authority.Close()
	reopened, err := Open(path, a, nil, nil)
	if err != nil {
		t.Fatal("closed tailnet store did not reopen", err)
	}
	defer reopened.Close()
	if tn := reopened.store.Tailnets["tn"]; tn == nil || !tn.Closed {
		t.Fatal("closed tailnet lost across restart")
	}
	current = reopened
	var fetched Roster
	json.Unmarshal(invoke(t, member, "roster-fetch", FetchParams{"tn"}), &fetched)
	if !fetched.Closed {
		t.Fatal("remote fetch did not return the closed roster")
	}
	if tn := member.store.Tailnets["tn"]; tn == nil || !tn.Closed || member.Readiness().Member {
		t.Fatal("member did not apply the closed roster")
	}
}

func TestOrgAdmissionFetchRequiresMembership(t *testing.T) {
	m := openTest(t, identity("unbound"))
	_, err := m.Execute(context.Background(), request("org-admission-fetch", map[string]string{
		"tailnetId": "tn", "spaceId": "sp",
	}))
	if Code(err) != "MEMBERSHIP_NOT_INITIALIZED" {
		t.Fatalf("unbound fetch: %v", err)
	}
}

func TestOrgAdmissionFetchUsesPinnedAuthorityAndRegisteredPeer(t *testing.T) {
	a, b := identity("a"), identity("b")
	server, member := openTest(t, a), openTest(t, b)
	initStore(t, server, a, a, b)
	initStore(t, member, a)
	if err := member.ApplyRoster(Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}, time.Now()); err != nil {
		t.Fatal(err)
	}
	registeredPeer := key.NewNode().Public().String()
	announce := request("member-announce", AnnounceParams{
		OperationID: "announce", TailnetID: "tn", Address: b.Address,
		ClientPublicByServer: map[string]string{a.ServerPublic: registeredPeer},
	})
	server.mu.Lock()
	_, err := server.localLocked(announce, b, registeredPeer, true)
	server.mu.Unlock()
	if err != nil {
		t.Fatal(err)
	}
	params := AdmissionFetchParams{TailnetID: "tn", SpaceID: "child"}
	calls := make(chan Sender, 2)
	server.SetAdmissionDescriptionProvider(func(_ context.Context, got AdmissionFetchParams, sender Sender) (json.RawMessage, error) {
		if got != params {
			return nil, fail("BAD_REQUEST")
		}
		calls <- sender
		return json.RawMessage(`{"schema":1}`), nil
	})
	before := string(marshal(server.store))
	connect := func(transportPeer string) {
		member.dial = func(_ context.Context, pin Authority) (net.Conn, error) {
			if pin != authority(a) {
				t.Fatalf("dial target = %+v", pin)
			}
			client, conn := net.Pipe()
			go server.ServeControl(conn, transportPeer)
			return client, nil
		}
	}
	connect(key.NewNode().Public().String())
	_, err = member.Execute(context.Background(), request(admissionFetchOp, params))
	if Code(err) != "MEMBER_CONFLICT" || len(calls) != 0 {
		t.Fatalf("unregistered peer: %v, provider calls: %d", err, len(calls))
	}
	connect(registeredPeer)
	payload, err := member.Execute(context.Background(), request(admissionFetchOp, params))
	if err != nil || len(calls) != 1 {
		t.Fatalf("registered peer: %v, provider calls: %d", err, len(calls))
	}
	if got := <-calls; got != b {
		t.Fatalf("provider sender = %+v, want %+v", got, b)
	}
	var result AdmissionFetchResult
	if err := json.Unmarshal(payload, &result); err != nil || result.TailnetID != params.TailnetID ||
		result.SpaceID != params.SpaceID || result.AuthorityDeviceID != a.DeviceID ||
		string(result.Description) != `{"schema":1}` || before != string(marshal(server.store)) {
		t.Fatalf("unexpected result or changed membership: %s, %v", payload, err)
	}
	invoke(t, server, "member-revoke", RevokeParams{
		OperationID: "revoke", TailnetID: "tn", DeviceIDs: []string{b.DeviceID},
		ExpectedRevision: server.store.Tailnets["tn"].Revision, Confirmed: true, Reason: "test",
	})
	_, err = member.Execute(context.Background(), request(admissionFetchOp, params))
	if Code(err) != "MEMBER_REVOKED" || len(calls) != 0 {
		t.Fatalf("revoked peer: %v, provider calls: %d", err, len(calls))
	}
}

func TestOrgAdmissionFetchRejectsWrongResponseBinding(t *testing.T) {
	a, b := identity("a"), identity("b")
	member := openTest(t, b)
	initStore(t, member, a)
	if err := member.ApplyRoster(Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}, time.Now()); err != nil {
		t.Fatal(err)
	}
	for _, data := range []AdmissionFetchResult{
		{"another-tailnet", "child", a.DeviceID, json.RawMessage(`{}`)},
		{"tn", "another-space", a.DeviceID, json.RawMessage(`{}`)},
		{"tn", "child", b.DeviceID, json.RawMessage(`{}`)},
	} {
		member.dial = func(context.Context, Authority) (net.Conn, error) {
			client, server := net.Pipe()
			go func() {
				defer server.Close()
				var request Request
				if json.NewDecoder(server).Decode(&request) == nil {
					_ = json.NewEncoder(server).Encode(response(request, marshal(data), nil))
				}
			}()
			return client, nil
		}
		_, err := member.Execute(context.Background(), request(admissionFetchOp, AdmissionFetchParams{"tn", "child"}))
		if Code(err) != "AUTHORITY_PIN_MISMATCH" {
			t.Fatalf("mismatched binding %+v: %v", data, err)
		}
	}
}

func TestInviteV3ZeroWriteRejectionReleasesClaimForOtherPeer(t *testing.T) {
	a, b, c := identity("a"), identity("b"), identity("c")
	m := openTest(t, a)
	initStore(t, m, a, a)
	storePath := m.path
	derive := m.derive

	peerB := key.NewNode().Public().String()
	peerC := key.NewNode().Public().String()

	cases := []struct {
		internalCode string
		externalCode string
	}{
		{"NO_WRITE_MEMBER_CONFLICT", "MEMBER_CONFLICT"},
		{"NO_WRITE_ORG_ACTION_NOT_AUTHORIZED", "ORG_ACTION_NOT_AUTHORIZED"},
		{"NO_WRITE_INVITE_INVALID", "INVITE_INVALID"},
		{"NO_WRITE_AUTHORITY_REQUIRED", "AUTHORITY_REQUIRED"},
	}
	inv := createInviteV3(t, m, "inv-zero-write", "tn", "tn", time.Now().Add(30*time.Minute).UnixMilli())
	for i, tc := range cases {
		m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error {
			return fail(tc.internalCode)
		})
		respB := sendControlRedeem(t, m, b, peerB, RedeemParams{
			OperationID: "op-b-zw-" + tc.internalCode, Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
		})
		if respB.Event != "error" || respB.Code != tc.externalCode {
			t.Fatalf("case %d (%s): got %+v, want %s", i, tc.internalCode, respB, tc.externalCode)
		}
		got := m.store.Tailnets["tn"].Invites[inv.InviteID]
		if got.State != "issued" || got.Owner != "" || got.DeviceID != "" || got.Peer != "" || got.MasterPublic != "" || got.ServerPublic != "" {
			t.Fatalf("case %d (%s): did not release claim back to issued: %+v", i, tc.internalCode, got)
		}
	}

	m.Close()
	m2, err := Open(storePath, a, derive, nil)
	if err != nil {
		t.Fatalf("reopen after zero-write release: %v", err)
	}
	defer m2.Close()
	if persisted := m2.store.Tailnets["tn"].Invites[inv.InviteID]; persisted.State != "issued" || persisted.Peer != "" {
		t.Fatalf("released claim not persisted across restart: %+v", persisted)
	}

	m2.SetMemberAdmitProvider(func(_ context.Context, req MemberAdmitParams) error {
		if req.Peer != peerC || req.Owner != c.Owner || req.DeviceID != c.DeviceID {
			return fail("BAD_REQUEST")
		}
		return nil
	})
	respC := sendControlRedeem(t, m2, c, peerC, RedeemParams{
		OperationID: "op-c-after-zw", Invite: inv, ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	})
	if respC.Event != "membership-result" {
		t.Fatalf("other peer failed after zero-write claim release: %+v", respC)
	}
	if _, ok := m2.store.Tailnets["tn"].Members[c.DeviceID]; !ok {
		t.Fatal("other peer not admitted after zero-write release")
	}

	invUnknown := createInviteV3(t, m2, "inv-unknown-zw", "tn", "tn", time.Now().Add(30*time.Minute).UnixMilli())
	d := identity("d")
	peerD := key.NewNode().Public().String()
	m2.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error {
		return fail("NO_WRITE_UNKNOWN")
	})
	if resp := sendControlRedeem(t, m2, b, peerB, RedeemParams{
		OperationID: "op-b-unk-zw", Invite: invUnknown, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); resp.Event != "error" || resp.Code != "NO_WRITE_UNKNOWN" {
		t.Fatalf("unknown zero-write code = %+v, want NO_WRITE_UNKNOWN", resp)
	}
	if got := m2.store.Tailnets["tn"].Invites[invUnknown.InviteID]; got.State != "claimed" || got.Peer != peerB {
		t.Fatalf("unknown code released claim: %+v", got)
	}
	if resp := sendControlRedeem(t, m2, d, peerD, RedeemParams{
		OperationID: "op-d-unk-zw", Invite: invUnknown, ClientPublicByServer: map[string]string{a.ServerPublic: peerD},
	}); resp.Event != "error" || resp.Code != "INVITE_CONSUMED" {
		t.Fatalf("other peer after unknown code = %+v, want INVITE_CONSUMED", resp)
	}
}

func TestInviteV3TimeoutOrUncertainFailureKeepsClaimAndAllowsOriginalPeerRetry(t *testing.T) {
	a, b, c := identity("a"), identity("b"), identity("c")
	m := openTest(t, a)
	initStore(t, m, a, a)

	peerB := key.NewNode().Public().String()
	peerC := key.NewNode().Public().String()

	invTimeout := createInviteV3(t, m, "inv-timeout", "tn", "tn", time.Now().Add(30*time.Minute).UnixMilli())
	m.SetMemberAdmitProvider(func(ctx context.Context, _ MemberAdmitParams) error {
		<-ctx.Done()
		return fail("AUTHORITY_UNREACHABLE")
	})
	reqB := Request{
		V:         1,
		Op:        "invite-redeem",
		RequestID: "req-timeout",
		Params:    marshal(RedeemParams{OperationID: "op-b-to", Invite: invTimeout, ClientPublicByServer: map[string]string{a.ServerPublic: peerB}}),
		Sender:    &b,
	}
	shortCtx, cancel := context.WithTimeout(context.Background(), 40*time.Millisecond)
	defer cancel()
	if _, err := m.serveInviteRedeem(shortCtx, reqB, peerB); Code(err) != "AUTHORITY_UNREACHABLE" {
		t.Fatalf("timeout redeem = %v, want AUTHORITY_UNREACHABLE", err)
	}
	if got := m.store.Tailnets["tn"].Invites[invTimeout.InviteID]; got.State != "claimed" || got.Peer != peerB {
		t.Fatalf("timeout did not keep claim: %+v", got)
	}
	if respC := sendControlRedeem(t, m, c, peerC, RedeemParams{
		OperationID: "op-c-to", Invite: invTimeout, ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	}); respC.Event != "error" || respC.Code != "INVITE_CONSUMED" {
		t.Fatalf("other peer after timeout = %+v, want INVITE_CONSUMED", respC)
	}

	m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error {
		return fail("NO_WRITE_MEMBER_CONFLICT")
	})
	if respBRetryZW := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID: "op-b-to", Invite: invTimeout, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); respBRetryZW.Event != "error" || respBRetryZW.Code != "MEMBER_CONFLICT" {
		t.Fatalf("retry with zero-write code after prior uncertain attempt = %+v, want MEMBER_CONFLICT", respBRetryZW)
	}
	if got := m.store.Tailnets["tn"].Invites[invTimeout.InviteID]; got.State != "claimed" || got.Peer != peerB {
		t.Fatalf("retry of already-claimed invite must NOT release claim: %+v", got)
	}
	if respC2 := sendControlRedeem(t, m, c, peerC, RedeemParams{
		OperationID: "op-c-to-2", Invite: invTimeout, ClientPublicByServer: map[string]string{a.ServerPublic: peerC},
	}); respC2.Event != "error" || respC2.Code != "INVITE_CONSUMED" {
		t.Fatalf("other peer stole claim after retry = %+v, want INVITE_CONSUMED", respC2)
	}

	m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error { return nil })
	if respBOK := sendControlRedeem(t, m, b, peerB, RedeemParams{
		OperationID: "op-b-to", Invite: invTimeout, ClientPublicByServer: map[string]string{a.ServerPublic: peerB},
	}); respBOK.Event != "membership-result" {
		t.Fatalf("original peer retry after timeout failed: %+v", respBOK)
	}

	d, e := identity("d"), identity("e")
	peerD := key.NewNode().Public().String()
	peerE := key.NewNode().Public().String()
	invOtherErr := createInviteV3(t, m, "inv-plain-err", "tn", "tn", time.Now().Add(30*time.Minute).UnixMilli())
	m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error {
		return fail("MEMBER_CONFLICT")
	})
	if respD := sendControlRedeem(t, m, d, peerD, RedeemParams{
		OperationID: "op-d-err", Invite: invOtherErr, ClientPublicByServer: map[string]string{a.ServerPublic: peerD},
	}); respD.Event != "error" || respD.Code != "MEMBER_CONFLICT" {
		t.Fatalf("plain callback MEMBER_CONFLICT = %+v, want MEMBER_CONFLICT", respD)
	}
	if got := m.store.Tailnets["tn"].Invites[invOtherErr.InviteID]; got.State != "claimed" || got.Peer != peerD {
		t.Fatalf("non-whitelisted callback error released claim: %+v", got)
	}
	if respE := sendControlRedeem(t, m, e, peerE, RedeemParams{
		OperationID: "op-e-err", Invite: invOtherErr, ClientPublicByServer: map[string]string{a.ServerPublic: peerE},
	}); respE.Event != "error" || respE.Code != "INVITE_CONSUMED" {
		t.Fatalf("other peer after non-whitelisted error = %+v, want INVITE_CONSUMED", respE)
	}
	m.SetMemberAdmitProvider(func(_ context.Context, _ MemberAdmitParams) error { return nil })
	if respDOK := sendControlRedeem(t, m, d, peerD, RedeemParams{
		OperationID: "op-d-err", Invite: invOtherErr, ClientPublicByServer: map[string]string{a.ServerPublic: peerD},
	}); respDOK.Event != "membership-result" {
		t.Fatalf("original peer retry after non-whitelisted error failed: %+v", respDOK)
	}
}

func TestInviteDecisionsResultValidation(t *testing.T) {
	rows := make([]InviteDecision, 65)
	for i := range rows {
		id := fmt.Sprintf("i%02d", i)
		rows[i] = InviteDecision{TailnetID: "tn", SpaceID: "sp", InviteID: id, Generation: "gen-" + id, State: InviteStateIssued}
	}
	a, b := rows[0], rows[1]
	invalid, other := b, b
	invalid.Generation = ""
	other.TailnetID = "other"
	for _, tc := range []struct {
		name      string
		decisions []InviteDecision
		next      string
		want      bool
	}{
		{"empty", rows[:0], "", true},
		{"64 terminal", rows[:64], "", true},
		{"64 continued", rows[:64], "i63", true},
		{"short continued", rows[:2], b.InviteID, true},
		{"nil", nil, "", false},
		{"65 rows", rows, "", false},
		{"invalid row", []InviteDecision{a, invalid}, "", false},
		{"duplicate id", []InviteDecision{a, a}, "", false},
		{"out of order", []InviteDecision{b, a}, "", false},
		{"mixed tailnet", []InviteDecision{a, other}, "", false},
		{"orphan cursor", rows[:0], a.InviteID, false},
		{"non-last cursor", rows[:2], a.InviteID, false},
		{"unknown cursor", rows[:2], "i99", false},
	} {
		if got := validInviteDecisionsResult(InviteDecisionsResult{Decisions: tc.decisions, Next: tc.next}); got != tc.want {
			t.Errorf("%s: got %t, want %t", tc.name, got, tc.want)
		}
	}
}
