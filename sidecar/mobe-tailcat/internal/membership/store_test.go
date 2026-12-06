package membership

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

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
func TestLocalDetachRestartsBetweenRosterCommitAndAcknowledgement(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	initStore(t, m, a)
	snapshot := Roster{TailnetID: "tn", Authority: authority(a), Revision: 1, Members: []Member{row(a), row(b)}, LeaseSeconds: 300}
	if err := m.ApplyRoster(snapshot, time.Now()); err != nil {
		t.Fatal(err)
	}
	path := writeTestDetach(t, m, "tn", "leave", b, authority(a))
	intent, err := m.readLocalDetach(filepath.Base(path))
	if err != nil || intent == nil {
		t.Fatal("intent fixture missing", err)
	}
	invoke(t, m, localDetachOp, localDetachRequest{"tn", "leave"})
	if err := os.WriteFile(path, marshal(intent), 0600); err != nil {
		t.Fatal(err)
	}
	m.Close()
	again, err := Open(m.path, b, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer again.Close()
	ack, err := again.readLocalDetach(filepath.Base(path))
	if err != nil || ack == nil || !ack.Consumed || ack.OperationID != intent.OperationID || again.store.Tailnets["tn"] != nil {
		t.Fatal("restart failed to acknowledge the same committed detach", err)
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	initStore(t, again, a)
	if err := again.ApplyRoster(snapshot, time.Now()); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, marshal(ack), 0600); err != nil {
		t.Fatal(err)
	}
	_, err = again.Execute(context.Background(), request(localDetachOp, localDetachRequest{"tn", "leave"}))
	if Code(err) != "MEMBERSHIP_STORE_INVALID" || !again.Readiness().Member {
		t.Fatal("an old acknowledgement affected the replacement binding", err)
	}
}

func TestAuthorityFingerprintBindsEveryPinField(t *testing.T) {
	pin := Authority{"mémber:alpha", "d:42", "master:\x00key", "server:key", "tcp://lab.invalid:1#synthetic", 7448}
	const expected = "b39c285031a880c8e5c5e3c7bf1102fdc839f429874e854a04d437403060f2b1"
	if got := authorityFingerprint(pin); got != expected {
		t.Fatalf("fingerprint vector = %s", got)
	}
	for _, mutate := range []func(*Authority){
		func(p *Authority) { p.Owner += "x" },
		func(p *Authority) { p.DeviceID += "x" },
		func(p *Authority) { p.MasterPublic += "x" },
		func(p *Authority) { p.ServerPublic += "x" },
		func(p *Authority) { p.Address += "x" },
		func(p *Authority) { p.ControlPort++ },
	} {
		changed := pin
		mutate(&changed)
		if authorityFingerprint(changed) == expected {
			t.Fatal("pin field did not affect the fingerprint")
		}
	}
}

func TestUIDRedeemChecksAuthorityBeforeSendingProof(t *testing.T) {
	for _, variant := range []string{"device", "request", "tailnet", "eof", "fingerprint", "reflected-error", "ok"} {
		t.Run(variant, func(t *testing.T) {
			a, b := identity("a"), identity("b")
			m := openTest(t, b)
			pin := authority(a)
			raw, err := hex.DecodeString(strings.TrimPrefix(pin.ServerPublic, "nodekey:"))
			if err != nil {
				t.Fatal(err)
			}
			fingerprint := fmt.Sprintf("sha256:%x", sha256.Sum256(raw))
			if variant == "fingerprint" {
				fingerprint = "sha256:" + strings.Repeat("a", 64)
			}
			const proof = "synthetic-oidc-token"
			const inviteToken = "synthetic-invite-token"
			r := request("invite-redeem", map[string]any{
				"operationId": "join", "idToken": proof,
				"invite": map[string]any{
					"version": 2, "tailnetId": "tn", "authority": pin, "inviteId": "tailnet-invite",
					"token": inviteToken, "owner": b.Owner, "expiresAtMs": time.Now().Add(time.Minute).UnixMilli(),
					"orgBinding":              map[string]string{"org": "test-org", "inviteId": strings.Repeat("b", 64)},
					"authorityKeyFingerprint": fingerprint,
				},
			})
			dials := 0
			peerDone := make(chan error, 1)
			m.dial = func(_ context.Context, got Authority) (net.Conn, error) {
				dials++
				if got != pin || dials != 1 {
					return nil, fmt.Errorf("unexpected dial")
				}
				client, server := net.Pipe()
				go func() {
					defer server.Close()
					server.SetDeadline(time.Now().Add(time.Second))
					dec := json.NewDecoder(server)
					var first json.RawMessage
					if err := dec.Decode(&first); err != nil {
						peerDone <- err
						return
					}
					const prelude = `{"v":1,"op":"invite-redeem","requestId":"test","phase":"identify","params":{"tailnetId":"tn"}}`
					var got, want any
					json.Unmarshal(first, &got)
					json.Unmarshal([]byte(prelude), &want)
					if string(marshal(got)) != string(marshal(want)) {
						peerDone <- fmt.Errorf("unexpected identify frame shape")
						return
					}
					if variant == "eof" {
						peerDone <- nil
						return
					}
					requestID, tailnetID, device := r.RequestID, "tn", a.DeviceID
					switch variant {
					case "device":
						device = "unexpected"
					case "request":
						requestID = "unexpected"
					case "tailnet":
						tailnetID = "unexpected"
					}
					enc := json.NewEncoder(server)
					if err := enc.Encode(Response{V: 1, Op: r.Op, Event: "invite-redeem-peer", RequestID: requestID,
						Data: marshal(map[string]string{"tailnetId": tailnetID, "authorityDeviceId": device})}); err != nil {
						peerDone <- err
						return
					}
					var second Request
					err := dec.Decode(&second)
					if variant != "ok" && variant != "reflected-error" {
						if err != io.EOF {
							peerDone <- fmt.Errorf("expected stream close before proof, got %v", err)
							return
						}
						peerDone <- nil
						return
					}
					var params struct {
						IDToken string `json:"idToken"`
						Invite  struct {
							Token string `json:"token"`
						} `json:"invite"`
					}
					if err != nil || second.V != 1 || second.Op != r.Op || second.RequestID != r.RequestID ||
						json.Unmarshal(second.Params, &params) != nil || params.IDToken != proof || params.Invite.Token != inviteToken {
						peerDone <- fmt.Errorf("expected correlated proof leg")
						return
					}
					code := "INVITE_INVALID"
					if variant == "reflected-error" {
						code = proof
					}
					peerDone <- enc.Encode(response(second, nil, fail(code)))
				}()
				return client, nil
			}
			_, err = m.Execute(context.Background(), r)
			if variant == "fingerprint" {
				if dials != 0 || Code(err) != "AUTHORITY_PIN_MISMATCH" {
					t.Fatalf("fingerprint mismatch: %d dials, code %s", dials, Code(err))
				}
			} else {
				if dials != 1 {
					t.Fatalf("expected one dial, got %d, code %s", dials, Code(err))
				}
				if peerErr := <-peerDone; peerErr != nil {
					t.Fatal(peerErr)
				}
			}
			if err == nil || m.store.Tailnets["tn"] != nil {
				t.Fatal("an unsuccessful exchange installed a pin")
			}
			if variant == "reflected-error" && (Code(err) != "BAD_REQUEST" || strings.Contains(err.Error(), proof)) {
				t.Fatal("the peer's returned code reflected the proof")
			}
		})
	}
}

func exchangeTestUIDProof(t *testing.T, m *Manager, r Request, peer string, identify bool, receive bool) Response {
	t.Helper()
	client, server := net.Pipe()
	done := make(chan struct{})
	go func() {
		defer close(done)
		m.ServeControl(server, peer)
	}()
	defer func() {
		client.Close()
		<-done
	}()
	client.SetDeadline(time.Now().Add(3 * time.Second))
	enc, dec := json.NewEncoder(client), json.NewDecoder(client)
	if identify {
		prelude := inviteIdentify{V: 1, Op: r.Op, RequestID: r.RequestID, Phase: "identify", Params: FetchParams{TailnetID: "tn"}}
		if err := enc.Encode(prelude); err != nil {
			t.Fatal(err)
		}
		var response Response
		if err := dec.Decode(&response); err != nil {
			t.Fatal(err)
		}
		var data invitePeer
		if response.Event != "invite-redeem-peer" || json.Unmarshal(response.Data, &data) != nil || data.AuthorityDeviceID != m.self.DeviceID {
			t.Fatal("missing serving authority identity")
		}
	}
	if err := enc.Encode(r); err != nil {
		t.Fatal(err)
	}
	var response Response
	if receive {
		if err := dec.Decode(&response); err != nil {
			t.Fatal(err)
		}
	}
	return response
}

func TestUIDRedeemInstallsInitialPinOnlyWithLiveRoster(t *testing.T) {
	a, b := identity("a"), identity("b")
	m := openTest(t, b)
	pin := authority(a)
	r := Roster{TailnetID: "tn", Authority: pin, Revision: 1, Members: []Member{row(a)}, LeaseSeconds: 300}
	if err := m.applyUIDRosterLocked(r, time.Now(), pin, b); Code(err) != "MEMBER_UNKNOWN" {
		t.Fatalf("missing device: %s", Code(err))
	}
	r.Members = append(r.Members, row(b))
	r.Authority.ControlPort++
	if err := m.applyUIDRosterLocked(r, time.Now(), pin, b); Code(err) != "AUTHORITY_PIN_MISMATCH" {
		t.Fatalf("wrong pin: %s", Code(err))
	}
	if _, err := os.Stat(m.path); !os.IsNotExist(err) || m.store.Tailnets["tn"] != nil {
		t.Fatal("an invalid roster persisted a first pin")
	}
	r.Authority = pin
	if err := m.applyUIDRosterLocked(r, time.Now(), pin, b); err != nil {
		t.Fatal(err)
	}
	if m.store.Tailnets["tn"].Authority != pin || !m.Readiness().Member {
		t.Fatal("the valid roster did not install its pin and lease")
	}
}

func TestUIDRedeemRetriesRequireLiveBindingAndVerifiedSubject(t *testing.T) {
	a, b := identity("authority"), identity("joining-device")
	m := openTest(t, a)
	initStore(t, m, a, a)
	binding := OrgBinding{Org: "test-org", InviteID: strings.Repeat("2", 64)}
	var created struct {
		Invite InviteV2 `json:"invite"`
	}
	if err := json.Unmarshal(invoke(t, m, "invite-create", CreateParams{OperationID: "uid-invite", TailnetID: "tn",
		Owner: "legacy-owner-label", ExpiresAtMs: time.Now().Add(time.Minute).UnixMilli(), OrgBinding: &binding}), &created); err != nil {
		t.Fatal(err)
	}
	const firstToken = "synthetic-proof-before-restart"
	const secondToken = "synthetic-proof-after-restart"
	const otherToken = "synthetic-proof-other-subject"
	peer := key.NewNode().Public().String()
	p := RedeemParams{OperationID: "uid-redeem", Invite: created.Invite, IDToken: firstToken,
		ClientPublicByServer: map[string]string{a.ServerPublic: peer}}
	wire := func(params RedeemParams) Request {
		r := request("invite-redeem", params)
		r.V, r.Sender = 1, &b
		return r
	}
	subject := OrgInviteSubject{Issuer: "https://issuer.invalid", UID: "u.synthetic"}
	var calls []OrgInviteCallback
	deniedCommit := true
	provider := func(_ context.Context, call OrgInviteCallback) (OrgInviteCallbackResult, error) {
		calls = append(calls, call)
		m.mu.Lock()
		row := m.store.Tailnets["tn"].Invites[created.Invite.InviteID]
		m.mu.Unlock()
		if call.TailnetID != "tn" || call.TailnetInviteID != created.Invite.InviteID ||
			call.OrgBinding != binding || call.Authority != authority(a) || call.Peer != peer || call.Sender != b {
			return OrgInviteCallbackResult{}, fmt.Errorf("wrong callback binding")
		}
		switch call.Phase {
		case "authorize":
			if call.Issuer != "" || call.UID != "" {
				break
			}
			switch call.IDToken {
			case firstToken, secondToken:
				return OrgInviteCallbackResult{Subject: subject}, nil
			case otherToken:
				return OrgInviteCallbackResult{Subject: OrgInviteSubject{Issuer: subject.Issuer, UID: "u.other"}}, nil
			}
		case "commit":
			if !deniedCommit && call.IDToken == "" && call.Issuer == subject.Issuer && call.UID == subject.UID &&
				row.Subject != nil && *row.Subject == subject && row.State == "redeemed" && row.DeviceID == b.DeviceID {
				return OrgInviteCallbackResult{Committed: true}, nil
			}
		}
		return OrgInviteCallbackResult{}, fmt.Errorf("uncommitted")
	}
	m.SetOrgInviteProvider(provider)
	assertCode := func(response Response, code string) {
		t.Helper()
		if response.Event != "error" || response.Code != code {
			t.Fatalf("expected code %s, got %s, event %s", code, response.Code, response.Event)
		}
		for _, secret := range []string{firstToken, secondToken, otherToken} {
			if bytes.Contains(marshal(response), []byte(secret)) {
				t.Fatal("proof in error response")
			}
		}
	}
	legacy := p
	legacy.IDToken, legacy.Invite.OrgBinding, legacy.Invite.AuthorityKeyFingerprint = "", nil, ""
	assertCode(exchangeTestUIDProof(t, m, wire(legacy), peer, false, true), "INVITE_INVALID")
	assertCode(exchangeTestUIDProof(t, m, wire(p), peer, false, true), "INVITE_INVALID")
	assertCode(exchangeTestUIDProof(t, m, wire(p), key.NewNode().Public().String(), true, true), "MEMBER_CONFLICT")
	if len(calls) != 0 {
		t.Fatal("rejected frames reached the provider")
	}
	assertCode(exchangeTestUIDProof(t, m, wire(p), peer, true, true), "AUTHORITY_UNREACHABLE")
	if len(calls) != 2 || calls[0].Phase != "authorize" || calls[1].Phase != "commit" || calls[1].IDToken != "" {
		t.Fatal("wrong callback sequence")
	}
	revision := m.store.Tailnets["tn"].Revision
	path, derive := m.path, m.derive
	m.Close()
	var err error
	m, err = Open(path, a, derive, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(m.Close)
	m.SetOrgInviteProvider(provider)
	deniedCommit = false
	p.IDToken = otherToken
	assertCode(exchangeTestUIDProof(t, m, wire(p), peer, true, true), "INVITE_INVALID")
	if len(calls) != 3 || calls[2].Phase != "authorize" {
		t.Fatal("a different subject reached commit")
	}
	p.IDToken = secondToken
	exchangeTestUIDProof(t, m, wire(p), peer, true, false)
	response := exchangeTestUIDProof(t, m, wire(p), peer, true, true)
	var roster Roster
	if response.Event != "membership-result" || DecodeFields(response.Data, &roster) != nil || roster.DeviceID != b.DeviceID || roster.Revision != revision {
		t.Fatal("fresh proof did not recover the stable redemption")
	}
	if len(calls) != 7 || calls[4].Phase != "commit" || calls[6].Phase != "commit" {
		t.Fatal("retry omitted the required callback")
	}
	assertCode(exchangeTestUIDProof(t, m, wire(legacy), peer, false, true), "INVITE_INVALID")
	assertCode(exchangeTestUIDProof(t, m, wire(p), key.NewNode().Public().String(), true, true), "MEMBER_CONFLICT")
	invoke(t, m, "member-revoke", RevokeParams{OperationID: "revoke", TailnetID: "tn", DeviceIDs: []string{b.DeviceID},
		ExpectedRevision: revision, Confirmed: true, Reason: "test"})
	assertCode(exchangeTestUIDProof(t, m, wire(p), peer, true, true), "MEMBER_REVOKED")
	if len(calls) != 7 {
		t.Fatal("wrong peer or revoked device reached provider on retry")
	}
	paths, err := filepath.Glob(path + ".backup-*")
	if err != nil || len(paths) != 1 {
		t.Fatal("missing store backup")
	}
	for _, storedPath := range append(paths, path) {
		data, err := os.ReadFile(storedPath)
		if err != nil {
			t.Fatal(err)
		}
		for _, secret := range []string{firstToken, secondToken, otherToken, `"idToken"`} {
			if bytes.Contains(data, []byte(secret)) {
				t.Fatal("proof was persisted")
			}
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
