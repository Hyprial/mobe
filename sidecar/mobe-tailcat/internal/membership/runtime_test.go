package membership

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership/rosterexchange"
	"tailscale.com/types/key"
)

func TestRetiredOrgLeaveNoticeIsRejected(t *testing.T) {
	if IsOp("org-leave-notice") {
		t.Fatal("org-leave-notice must be retired")
	}
	local := []byte(`{"v":8,"op":"org-leave-notice","requestId":"notice","params":{"tailnetId":"tn","spaceId":"tn"}}`)
	if _, err := Parse(local, false); Code(err) != "BAD_REQUEST" {
		t.Fatalf("local parse code = %q, want BAD_REQUEST", Code(err))
	}
	sender := identity("b")
	remote, _ := json.Marshal(Request{
		V:         PeerVersion,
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
			full, _ := json.Marshal(Response{V: PeerVersion, Event: "membership-result", RequestID: "framing", Op: "roster-fetch", Data: data})
			payload := []byte(`{"v":2,"event":"membership-result",`)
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
			_, err := m.exchange(ctx, authority(a), Request{V: 8, Op: "roster-fetch", RequestID: "framing", Params: json.RawMessage(`{"tailnetId":"tn"}`)}, b)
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

type askedHost struct {
	rosterHost
	before, after func()
}

func (h askedHost) Org(id string) (rosterexchange.Org, bool) {
	h.before()
	defer h.after()
	return h.rosterHost.Org(id)
}
func (h askedHost) Joined() []string { h.before(); return h.rosterHost.Joined() }
func TestRepinRequiresRestart(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a, b)
	m.SetHooks(nil, func() bool { return true })
	p := rosterexchange.PutParams{TailnetID: "tn", Signer: base64.StdEncoding.EncodeToString(make([]byte, 32)), Rows: []rosterexchange.Row{}}
	m.roster = rosterexchange.Open(m.path+".signed-roster", rosterHost{m}, true)
	invoke(t, m, "signed-roster-put", p)
	ctx, cancel := context.WithCancel(context.Background())
	check, calls, late, asked, working := m.validate, 0, error(nil), make(chan bool, 99), sync.WaitGroup{}
	m.roster = rosterexchange.Open(m.path+".signed-roster", askedHost{rosterHost{m}, func() { asked <- true }, func() {}}, true)
	m.validate = func(s membershipStore[InvitationRecord]) error {
		if calls++; calls == 2 {
			if m.mu.TryLock() {
				m.mu.Unlock()
				t.Error("the lock is free between the key and the pin")
			}
			working.Go(func() { m.roster.Run(ctx) })
			<-asked
			working.Go(func() { _, late = m.Execute(ctx, request("signed-roster-put", p)) })
			<-asked
		}
		return check(s)
	}
	invoke(t, m, "authority-repin", RepinParams{"repin", "tn", authority(b), 1, true})
	cancel()
	working.Wait()
	if data, _ := os.ReadFile(m.path + ".signed-roster"); calls != 2 || Code(late) != "MEMBERSHIP_NOT_INITIALIZED" || !strings.Contains(string(data), `"signer":null`) || m.Readiness().Member {
		t.Errorf("%d checks, submitted in between: %v, networking before a restart: %v, file %s", calls, late, m.Readiness().Member, data)
	}
}

func TestSubmissionDuringAuthoritySet(t *testing.T) {
	for _, ids := range [][]string{{"b"}, {"a", "b"}} {
		a, b := identity("a"), identity("b")
		m := openTest(t, a)
		initStore(t, m, a, a, b)
		p := rosterexchange.PutParams{TailnetID: "tn", Signer: base64.StdEncoding.EncodeToString(make([]byte, 32)), Rows: []rosterexchange.Row{}}
		m.roster = rosterexchange.Open(m.path+".signed-roster", rosterHost{m}, true)
		invoke(t, m, "signed-roster-put", p)
		after := sync.OnceFunc(func() { invoke(t, m, "authority-set", AuthoritySetParams{"tn", ids}) })
		m.roster = rosterexchange.Open(m.path+".signed-roster", askedHost{rosterHost{m}, func() {}, after}, true)
		wantSigner := map[int]string{1: `null`, 2: `"` + p.Signer + `"`}[len(ids)]
		_, err := m.Execute(context.Background(), request("signed-roster-put", p))
		data, readErr := os.ReadFile(m.path + ".signed-roster")
		if Code(err) != "MEMBERSHIP_NOT_INITIALIZED" || readErr != nil || !strings.Contains(string(data), `"signer":`+wantSigner) {
			t.Errorf("managing devices %v: %v, read error %v, file %s", ids, err, readErr, data)
		}
		if len(ids) == 2 {
			invoke(t, m, "signed-roster-put", p)
		}
	}
}
func TestRejectNullSenderAndOversizedRevision(t *testing.T) {
	for _, s := range []string{`{"v":8,"op":"roster-fetch","requestId":"r","params":{"tailnetId":"tn"},"sender":null}`, `{"v":8,"op":"member-revoke","requestId":"r","params":{"operationId":"op","tailnetId":"tn","deviceIds":["b"],"expectedRevision":9007199254740992,"confirmed":true,"reason":"test"}}`} {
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
func TestRedemptionRequiresFreshConnectionProof(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a)
	invite := createInviteV3(t, m, "issue", "tn", "tn", time.Now().Add(time.Minute).UnixMilli())
	peer := key.NewNode().Public().String()
	r := request("invite-redeem", RedeemParams{"redeem", invite, map[string]string{a.ServerPublic: peer}})
	r.Sender = &b
	for _, version := range []int{1, 2} {
		r.V = version
		client, server := net.Pipe()
		go m.ServeControl(server, peer)
		client.SetDeadline(time.Now().Add(2 * time.Second))
		if err := json.NewEncoder(client).Encode(r); err != nil {
			t.Fatal(err)
		}
		var first Response
		if err := json.NewDecoder(client).Decode(&first); err != nil {
			t.Fatal(err)
		}
		client.Close()
		if version == 1 && first.Code != "PEER_UPGRADE_REQUIRED" {
			t.Errorf("old peer got %s, want explicit upgrade refusal", first.Code)
		}
		if version == 2 && first.Event != "invite-challenge" {
			t.Errorf("first reply was %s (%s), want challenge", first.Event, first.Code)
		}
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	tn := m.store.Tailnets["tn"]
	if tn.Invites[invite.InviteID].State != "issued" || tn.Revision != 1 || tn.Members[b.DeviceID].State != "" {
		t.Fatal("an unproved request changed the invitation or roster")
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
	useTestKeys(member, b)
	t.Cleanup(member.Close)
	invoke(t, member, "invite-redeem", RedeemParams{OperationID: "redeem-left", Invite: inv})
	authPeer := member.store.Tailnets["tn"].Members[a.DeviceID].ClientPublicByServer[b.ServerPublic]
	if authPeer == "" || !member.Admits(authPeer) || member.leases["tn"].IsZero() {
		t.Fatal("redeemed member is not admitting the authority")
	}
	return member, authPeer
}

func TestTailnetForgetLeftAllowsMemberToForgetOpenTailnet(t *testing.T) {
	m, authPeer := redeemIntoTailnet(t)
	m.noteFailure("tn", fail("AUTHORITY_UNREACHABLE"))
	if len(m.retries) != 1 {
		t.Fatal("an unanswered fetch must be tried again")
	}
	data, err := m.Execute(context.Background(), request("tailnet-forget", map[string]any{"operationId": "forget-left", "tailnetId": "tn", "left": true}))
	if err != nil {
		t.Fatalf("tailnet-forget left failed: %v", err)
	}
	if len(m.retries) != 0 {
		t.Error("a forgotten tailnet still has a try waiting")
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

func TestRedemptionProofCannotCrossConnections(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a)
	inv := createInviteV3(t, m, "issue", "tn", "tn", time.Now().Add(time.Minute).UnixMilli())
	peer := key.NewNode().Public().String()
	p := RedeemParams{"redeem", inv, map[string]string{a.ServerPublic: peer}}
	old, _, challenge := beginProof(t, m, b, peer, p)
	old.Close()
	if challenge.Event != "invite-challenge" {
		t.Fatal(challenge.Code)
	}
	conn, r, fresh := beginProof(t, m, b, peer, p)
	if fresh.Event != "invite-challenge" || string(fresh.Data) == string(challenge.Data) {
		t.Fatal("challenge missing or reused")
	}
	if result := finishProof(t, conn, r, challenge); result.Code != "INVITE_INVALID" {
		t.Fatal("accepted proof for a different connection")
	}
	if m.store.Tailnets["tn"].Invites[inv.InviteID].State != "issued" || len(m.store.Tailnets["tn"].Members) != 1 {
		t.Fatal("bad proof changed admission")
	}
	if got := sendControlRedeem(t, m, b, peer, p); got.Event != "membership-result" {
		t.Fatal(got.Code)
	}
}

func TestWithdrawalBetweenChallengeAndCommit(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a)
	inv := createInviteV3(t, m, "issue", "tn", "tn", time.Now().Add(time.Minute).UnixMilli())
	peer := key.NewNode().Public().String()
	p := RedeemParams{"redeem", inv, map[string]string{a.ServerPublic: peer}}
	conn, r, challenge := beginProof(t, m, b, peer, p)
	if challenge.Event != "invite-challenge" {
		t.Fatal(challenge.Code)
	}
	invoke(t, m, "invite-withdraw", map[string]string{"operationId": "withdraw", "tailnetId": "tn", "inviteId": inv.InviteID, "generation": "issue"})
	if result := finishProof(t, conn, r, challenge); result.Code != "INVITE_INVALID" {
		t.Fatal("withdrawn invitation accepted")
	}
	if _, exists := m.store.Operations[p.OperationID]; exists || len(m.store.Tailnets["tn"].Members) != 1 {
		t.Fatal("withdrawn decision published a receipt or member")
	}
}

func TestApprovedDeviceProof(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, a)
	initStore(t, m, a, a)
	derived, err := keys.DeriveClientPrivate(syntheticKey(b.MasterPublic), syntheticKey(a.ServerPublic).Public())
	if err != nil {
		t.Fatal(err)
	}
	peer := derived.Public().String()
	issue := func(generation string) RedeemParams {
		raw := invoke(t, m, "invite-create", CreateParams{OperationID: generation, TailnetID: "tn", SpaceID: "tn", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli(), BoundOwner: b.Owner, BoundSubject: "uid-b", BoundClientPublic: peer})
		var out struct {
			Invite InviteV3 `json:"invite"`
		}
		if err := json.Unmarshal(raw, &out); err != nil {
			t.Fatal(err)
		}
		return RedeemParams{"redeem-" + generation, out.Invite, map[string]string{a.ServerPublic: peer}}
	}
	withdraw := func(p RedeemParams, generation string) {
		invoke(t, m, "invite-withdraw", WithdrawParams{"withdraw-" + generation, "tn", p.Invite.InviteID, generation})
	}
	lost := issue("withdrawn")
	withdraw(lost, "withdrawn")
	if got := sendControlRedeem(t, m, b, peer, lost); got.Code != "INVITE_WITHDRAWN" {
		t.Fatal("withdrawn admission", got.Event, got.Code)
	}
	p := issue("approved")
	wrong := key.NewNode().Public().String()
	other := p
	other.ClientPublicByServer = map[string]string{a.ServerPublic: wrong}
	if got := sendControlRedeem(t, m, b, wrong, other); got.Code != "INVITE_INVALID" {
		t.Fatal("wrong key", got.Event, got.Code)
	}
	old, _, captured := beginProof(t, m, b, peer, p)
	old.Close()
	if captured.Event != "invite-challenge" {
		t.Fatal(captured.Code)
	}
	for _, field := range []string{"session", "generation", "invite", "authority", "purpose"} {
		t.Run(field, func(t *testing.T) {
			conn, r, response := beginProof(t, m, b, peer, p)
			if response.Event != "invite-challenge" {
				t.Fatal(response.Code)
			}
			var challenge map[string]string
			if err := json.Unmarshal(response.Data, &challenge); err != nil || challenge["proofKey"] != "device" {
				t.Fatal("expected derived-key proof")
			}
			modified := p
			switch field {
			case "session":
				response = captured
			case "generation":
				challenge["generation"] = "different"
			case "invite":
				modified.Invite.InviteID = "different"
			case "authority":
				modified.Invite.Authority.DeviceID = "different"
			case "purpose":
				challenge["proofKey"] = "master"
			}
			if field != "session" {
				response.Data = marshal(challenge)
			}
			r.Params = marshal(modified)
			if got := finishProof(t, conn, r, response); got.Code != "INVITE_INVALID" {
				t.Fatal("mismatched proof", got.Event, got.Code)
			}
			m.mu.Lock()
			defer m.mu.Unlock()
			tn := m.store.Tailnets["tn"]
			if _, ok := m.store.Operations[p.OperationID]; ok || tn.Revision != 1 || tn.Invites[p.Invite.InviteID].State != "issued" {
				t.Fatal("failed proof mutated admission")
			}
		})
	}
	first := sendControlRedeem(t, m, b, peer, p)
	if first.Event != "membership-result" {
		t.Fatal(first.Code)
	}
	retry := sendControlRedeem(t, m, b, peer, p)
	if retry.Event != "membership-result" || string(retry.Data) != string(first.Data) {
		t.Fatal("receipt replay failed")
	}
	withdraw(p, "approved")
	if got := sendControlRedeem(t, m, b, peer, p); got.Code != "INVITE_INVALID" {
		t.Fatal("stale receipt returned after withdrawal")
	}
}

func TestRosterPeerRecheckedBeforeDelivery(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	ra := row(a)
	ra.ClientPublicByServer[b.ServerPublic] = key.NewNode().Public().String()
	roster := Roster{"tn", authority(a), 1, []Member{ra, row(b)}, 300, "", false, 0}
	if err := m.ApplyRoster(roster, time.Now()); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"MEMBER_CONFLICT", "MEMBERSHIP_LEASE_EXPIRED"} {
		called := false
		value, err := m.WithRosterPeer(AdmissionFetchParams{"tn", "tn"}, a.DeviceID, a.DeviceID, func(master, server string) (string, error) {
			called = master == a.MasterPublic && server == a.ServerPublic
			start := time.Now()
			if want == "MEMBERSHIP_LEASE_EXPIRED" {
				start = start.Add(-Lease - time.Second)
			}
			roster.Revision++
			if err := m.ApplyRoster(roster, start); err != nil {
				t.Fatal(err)
			}
			return "withhold", nil
		})
		if !called || value != "" || Code(err) != want {
			t.Fatalf("want %s, got %s, called %v, delivered %v", want, Code(err), called, value != "")
		}
	}
}

func TestDMRosterUnavailableLeaseDoesNotImplyRevocation(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	ra := row(a)
	ra.ClientPublicByServer[b.ServerPublic] = key.NewNode().Public().String()
	if err := m.ApplyRoster(Roster{"tn", authority(a), 1, []Member{ra, row(b)}, 300, "", false, 0}, time.Now()); err != nil {
		t.Fatal(err)
	}
	scope := AdmissionFetchParams{"tn", "tn"}
	before, err := m.RosterEvidence(scope, a.DeviceID)
	if err != nil || !before.Valid() {
		t.Fatal("invalid active evidence", err)
	}
	m.leases["tn"] = time.Now().Add(time.Minute)
	after, err := m.RosterEvidence(scope, a.DeviceID)
	if err != nil || *before.Lease == *after.Lease || !before.SameSnapshot(after) {
		t.Fatal("lease countdown changed stable evidence", err)
	}
	after.Members[0].State = "tombstone"
	if before.SameSnapshot(after) || after.Valid() {
		t.Fatal("ignored authority removal")
	}
	m.leases["tn"] = time.Now().Add(-time.Second)
	m.Expire()
	read := request(dmRosterOp, AdmissionFetchParams{TailnetID: "tn", SpaceID: "tn"})
	for _, want := range []string{"MEMBERSHIP_LEASE_EXPIRED", "AUTHORITY_UNREACHABLE", "MEMBER_REVOKED"} {
		if want != "MEMBERSHIP_LEASE_EXPIRED" {
			m.noteFailure("tn", fail(want))
		}
		if _, err := m.RosterEvidence(AdmissionFetchParams{"tn", "tn"}, a.DeviceID); Code(err) != want {
			t.Errorf("local evidence: want %s, got %s", want, Code(err))
		}
		if data, err := m.Execute(context.Background(), read); Code(err) != want || data != nil {
			t.Errorf("want %s, got %s, data present %v", want, Code(err), data != nil)
		}
	}
	m.codes["tn"] = "MEMBERSHIP_LEASE_EXPIRED"
	tn := m.store.Tailnets["tn"]
	removed := tn.Members[b.DeviceID]
	removed.State = "tombstone"
	tn.Members[b.DeviceID] = removed
	if data, err := m.dmRoster(context.Background(), read); Code(err) != "MEMBER_REVOKED" || data != nil {
		t.Fatal("tombstone must remain denied")
	}
}
