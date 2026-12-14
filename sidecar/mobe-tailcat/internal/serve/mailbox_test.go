// Stdio tests for P2 mailbox-seal, mailbox-open, derive-client-key, and bound invite redemption
// including strict non-echo / non-logging assertions on both success and failure paths.
package serve

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/keys"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/labrelay"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/membership"
	"github.com/Hyprial/mobe/sidecar/mobe-tailcat/internal/proto"
	"tailscale.com/types/key"
)

func TestServeMailboxSealOpenAndRedaction(t *testing.T) {
	relay := labrelay.Start(t)
	derp := relay.Config()
	derpMap := map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}

	startWithDiag := func(owner, device string) (*session, string, proto.Event) {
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

	auth, authAddr, authRunning := startWithDiag("alice", "alice-dev")
	bob, _, _ := startWithDiag("bob", "bob-dev")

	sendMap(t, bob, map[string]any{
		"v":            proto.Version,
		"op":           "derive-client-key",
		"requestId":    "dk-1",
		"serverPublic": authRunning.ServerPublic,
	})
	derivedEv := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "dk-1" })
	if derivedEv.Event != "client-key-derived" || !strings.HasPrefix(derivedEv.ClientPublic, "nodekey:") {
		t.Fatalf("unexpected derive-client-key event: %+v", derivedEv)
	}
	if strings.Contains(derivedEv.ClientPublic, "privkey:") {
		t.Fatal("derive-client-key leaked private key")
	}

	secretLink := "mobe-invite:v3:SECRET_PAYLOAD_LINK_MARKER_" + authAddr
	verifiedSub := "sub-oidc-9876"
	expiry := time.Now().Add(20 * time.Minute).UnixMilli()
	sendMap(t, auth, map[string]any{
		"v":         proto.Version,
		"op":        "mailbox-seal",
		"requestId": "seal-1",
		"binding": map[string]any{
			"requestId":       "req-42",
			"mailboxId":       "mb-acme",
			"org":             "acme",
			"uid":             verifiedSub,
			"owner":           "bob",
			"devicePublicKey": derivedEv.ClientPublic,
			"expiresAtMs":     expiry,
		},
		"payload": secretLink,
	})
	sealedEv := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "seal-1" })
	if sealedEv.Event != "mailbox-sealed" || sealedEv.AuthorityServerPublic != authRunning.ServerPublic || sealedEv.Ciphertext == "" {
		t.Fatalf("unexpected mailbox-sealed event: %+v", sealedEv)
	}
	sealedJSON, _ := json.Marshal(sealedEv)
	for _, secret := range []string{secretLink, "SECRET_PAYLOAD_LINK_MARKER", authAddr, "privkey:"} {
		if strings.Contains(string(sealedJSON), secret) {
			t.Fatalf("mailbox-sealed leaked secret %q", secret)
		}
	}

	sendMap(t, bob, map[string]any{
		"v":                     proto.Version,
		"op":                    "mailbox-open",
		"requestId":             "open-1",
		"authorityServerPublic": authRunning.ServerPublic,
		"binding": map[string]any{
			"requestId": "req-42",
			"mailboxId": "mb-acme",
			"org":       "acme",
			"uid":       verifiedSub,
		},
		"ciphertext": sealedEv.Ciphertext,
	})
	openedEv := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "open-1" })
	if openedEv.Event != "mailbox-opened" || openedEv.Payload != secretLink || openedEv.ExpiresAtMs == nil || *openedEv.ExpiresAtMs != expiry {
		t.Fatalf("unexpected mailbox-opened event: %+v", openedEv)
	}
	openedJSON, _ := json.Marshal(openedEv)
	for _, secret := range []string{sealedEv.Ciphertext, "privkey:"} {
		if strings.Contains(string(openedJSON), secret) {
			t.Fatalf("mailbox-opened leaked secret %q", secret)
		}
	}

	otherAuth := key.NewNode().Public().String()
	rawCT, _ := base64.RawURLEncoding.DecodeString(sealedEv.Ciphertext)
	rawCT[len(rawCT)-1] ^= 0xff
	tamperedCT := base64.RawURLEncoding.EncodeToString(rawCT)

	errCases := []struct {
		name     string
		target   *session
		cmd      map[string]any
		wantCode string
	}{
		{
			name:   "wrong pinned authority",
			target: bob,
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-auth",
				"authorityServerPublic": otherAuth,
				"binding":               map[string]any{"requestId": "req-42", "mailboxId": "mb-acme", "org": "acme", "uid": verifiedSub},
				"ciphertext":            sealedEv.Ciphertext,
			},
			wantCode: proto.CodeMailboxBoxInvalid,
		},
		{
			name:   "tampered ciphertext",
			target: bob,
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-tamper",
				"authorityServerPublic": authRunning.ServerPublic,
				"binding":               map[string]any{"requestId": "req-42", "mailboxId": "mb-acme", "org": "acme", "uid": verifiedSub},
				"ciphertext":            tamperedCT,
			},
			wantCode: proto.CodeMailboxBoxInvalid,
		},
		{
			name:   "wrong org binding",
			target: bob,
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-org",
				"authorityServerPublic": authRunning.ServerPublic,
				"binding":               map[string]any{"requestId": "req-42", "mailboxId": "mb-acme", "org": "other", "uid": verifiedSub},
				"ciphertext":            sealedEv.Ciphertext,
			},
			wantCode: proto.CodeMailboxBoxInvalid,
		},
		{
			name:   "cfg owner substituted for verified sub rejected",
			target: bob,
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-uid",
				"authorityServerPublic": authRunning.ServerPublic,
				"binding":               map[string]any{"requestId": "req-42", "mailboxId": "mb-acme", "org": "acme", "uid": "bob"},
				"ciphertext":            sealedEv.Ciphertext,
			},
			wantCode: proto.CodeMailboxBoxInvalid,
		},
		{
			name:   "bad seal request with secret payload",
			target: auth,
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-seal", "requestId": "err-seal",
				"binding": map[string]any{
					"requestId": "req-42", "mailboxId": "mb-acme", "org": "acme", "uid": verifiedSub, "owner": "bob",
					"devicePublicKey": derivedEv.ClientPublic, "expiresAtMs": time.Now().Add(-time.Minute).UnixMilli(),
				},
				"payload": secretLink,
			},
			wantCode: proto.CodeBadRequest,
		},
	}
	for _, tc := range errCases {
		sendMap(t, tc.target, tc.cmd)
		reqID := tc.cmd["requestId"].(string)
		ev := waitEvent(t, tc.target, func(e proto.Event) bool { return e.RequestID == reqID })
		if ev.Event != "error" || ev.Code != tc.wantCode {
			t.Fatalf("%s: got %+v, want error %s", tc.name, ev, tc.wantCode)
		}
		evJSON, _ := json.Marshal(ev)
		for _, secret := range []string{secretLink, "SECRET_PAYLOAD_LINK_MARKER", authAddr, sealedEv.Ciphertext, tamperedCT, "privkey:"} {
			if strings.Contains(string(evJSON), secret) {
				t.Fatalf("%s: error event leaked secret %q: %s", tc.name, secret, string(evJSON))
			}
		}
	}

	sendMap(t, auth, map[string]any{
		"v": proto.Version, "op": "mailbox-seal", "requestId": "seal-wrong-owner",
		"binding": map[string]any{
			"requestId": "req-43", "mailboxId": "mb-acme", "org": "acme", "uid": verifiedSub, "owner": "carol",
			"devicePublicKey": derivedEv.ClientPublic, "expiresAtMs": expiry,
		},
		"payload": secretLink,
	})
	sealedWrongOwner := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "seal-wrong-owner" })
	if sealedWrongOwner.Event != "mailbox-sealed" {
		t.Fatalf("seal wrong owner failed: %+v", sealedWrongOwner)
	}
	sendMap(t, bob, map[string]any{
		"v": proto.Version, "op": "mailbox-open", "requestId": "open-wrong-owner",
		"authorityServerPublic": authRunning.ServerPublic,
		"binding":               map[string]any{"requestId": "req-43", "mailboxId": "mb-acme", "org": "acme", "uid": verifiedSub},
		"ciphertext":            sealedWrongOwner.Ciphertext,
	})
	evWrongOwner := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "open-wrong-owner" })
	if evWrongOwner.Event != "error" || evWrongOwner.Code != proto.CodeMailboxBoxInvalid {
		t.Fatalf("trusted-JWT owner mismatch against cfg.Owner must fail MAILBOX_BOX_INVALID, got %+v", evWrongOwner)
	}

	for _, diagText := range []string{auth.diag.String(), bob.diag.String()} {
		for _, secret := range []string{secretLink, "SECRET_PAYLOAD_LINK_MARKER", authAddr, sealedEv.Ciphertext, tamperedCT, "privkey:"} {
			if strings.Contains(diagText, secret) {
				t.Fatalf("diag stderr leaked secret %q", secret)
			}
		}
	}

	authRecord := membership.Authority{
		Owner: "alice", DeviceID: "alice-dev",
		MasterPublic: authRunning.ClientPublic, ServerPublic: authRunning.ServerPublic,
		Address: authAddr, ControlPort: 7448,
	}
	sendMap(t, auth, map[string]any{
		"v": proto.Version, "op": "membership-init", "requestId": "init-1",
		"params": membership.InitParams{
			OperationID: "op-init-1", TailnetID: "tn-mb", Authority: authRecord,
			Migration: membership.Migration{Source: "new", SourceDigest: "", Completed: true},
			Members: []membership.Member{{
				Owner: "alice", DeviceID: "alice-dev",
				MasterPublic: authRunning.ClientPublic, ServerPublic: authRunning.ServerPublic,
				ClientPublicByServer: map[string]string{}, Address: authAddr, State: "active", Revision: 1,
			}},
		},
	})
	waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "init-1" && e.Event == "membership-result" })

	sendMap(t, auth, map[string]any{
		"v": proto.Version, "op": "invite-create", "requestId": "inv-bound",
		"params": membership.CreateParams{
			OperationID: "op-inv-bound", TailnetID: "tn-mb", SpaceID: "tn-mb",
			ExpiresAtMs: time.Now().Add(20 * time.Minute).UnixMilli(),
			BoundOwner:  "bob", BoundSubject: verifiedSub, BoundClientPublic: derivedEv.ClientPublic,
		},
	})
	invEv := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "inv-bound" })
	if invEv.Event != "membership-result" {
		t.Fatalf("bound invite-create failed: %+v", invEv)
	}
	var created struct {
		Invite membership.InviteV3 `json:"invite"`
	}
	_ = json.Unmarshal(invEv.Data, &created)

	sendMap(t, bob, map[string]any{
		"v": proto.Version, "op": "invite-redeem", "requestId": "red-bound",
		"params": membership.RedeemParams{OperationID: "op-red-bound", Invite: created.Invite},
	})
	redEv := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "red-bound" })
	if redEv.Event != "membership-result" {
		t.Fatalf("bound invite-redeem failed: %+v", redEv)
	}

	sendMap(t, bob, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, bob, func(e proto.Event) bool { return e.Event == "exited" })
	sendMap(t, auth, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "exited" })
}

func TestServeMailboxNotUpExpiredAndMalformedNoLeak(t *testing.T) {
	s := startSession(t)
	s.expect(t, "hello")
	pub := key.NewNode().Public().String()
	secretLink := "mobe-invite:v3:NOTUP_SECRET_LINK_tcFakePsk0123456789abcdef"
	fakeCT := base64.RawURLEncoding.EncodeToString([]byte(strings.Repeat("X", 64)))

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "mailbox-seal", "requestId": "nu-seal",
		"binding": map[string]any{
			"requestId": "req-1", "mailboxId": "mb-1", "org": "acme", "uid": "sub-1", "owner": "bob",
			"devicePublicKey": pub, "expiresAtMs": time.Now().Add(10 * time.Minute).UnixMilli(),
		},
		"payload": secretLink,
	})
	ev1 := waitEvent(t, s, func(e proto.Event) bool { return e.RequestID == "nu-seal" })
	if ev1.Event != "error" || ev1.Code != proto.CodeNotUp {
		t.Fatalf("not-up mailbox-seal got %+v, want NOT_UP", ev1)
	}

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "mailbox-open", "requestId": "nu-open",
		"authorityServerPublic": pub,
		"binding":               map[string]any{"requestId": "req-1", "mailboxId": "mb-1", "org": "acme", "uid": "bob"},
		"ciphertext":            fakeCT,
	})
	ev2 := waitEvent(t, s, func(e proto.Event) bool { return e.RequestID == "nu-open" })
	if ev2.Event != "error" || ev2.Code != proto.CodeNotUp {
		t.Fatalf("not-up mailbox-open got %+v, want NOT_UP", ev2)
	}

	s.send(t, vFrame(`"op":"mailbox-seal","requestId":"bad-json","payload":"`+secretLink+`","extra":"`+fakeCT+`"`))
	ev3 := waitEvent(t, s, func(e proto.Event) bool { return e.RequestID == "bad-json" })
	if ev3.Event != "error" || ev3.Code != proto.CodeBadRequest {
		t.Fatalf("malformed mailbox-seal got %+v, want BAD_REQUEST", ev3)
	}

	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	authKeyFile := filepath.Join(dir, "auth.key")
	bobKeyFile := filepath.Join(dir, "bob.key")
	if _, err := keys.Generate(authKeyFile, false); err != nil {
		t.Fatal(err)
	}
	if _, err := keys.Generate(bobKeyFile, false); err != nil {
		t.Fatal(err)
	}
	authMat, err := keys.Load(authKeyFile)
	if err != nil {
		t.Fatal(err)
	}
	bobMat, err := keys.Load(bobKeyFile)
	if err != nil {
		t.Fatal(err)
	}
	derived, err := keys.DeriveClientPrivate(bobMat.ClientPrivate, authMat.ServerPublic())
	if err != nil {
		t.Fatal(err)
	}
	pastNow := time.Now().Add(-2 * time.Minute).UnixMilli()
	authPub, expiredCT, err := keys.SealMailbox(authMat.ServerPrivate, keys.MailboxSealBinding{
		RequestID: "req-exp", MailboxID: "mb-exp", Org: "acme", UID: "sub-exp-1", Owner: "bob",
		DevicePublicKey: derived.Public().String(), ExpiresAtMs: pastNow + 1000,
	}, secretLink, pastNow)
	if err != nil {
		t.Fatal(err)
	}

	relay := labrelay.Start(t)
	derp := relay.Config()
	up := upFields(dir, bobKeyFile)
	up["owner"] = "bob"
	up["deviceId"] = "bob-dev"
	up["derp"] = map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}
	sendMap(t, s, up)
	s.expect(t, "state")
	s.expect(t, "state")

	sendMap(t, s, map[string]any{
		"v": proto.Version, "op": "mailbox-open", "requestId": "exp-open",
		"authorityServerPublic": authPub,
		"binding":               map[string]any{"requestId": "req-exp", "mailboxId": "mb-exp", "org": "acme", "uid": "sub-exp-1"},
		"ciphertext":            expiredCT,
	})
	evExp := waitEvent(t, s, func(e proto.Event) bool { return e.RequestID == "exp-open" })
	if evExp.Event != "error" || evExp.Code != proto.CodeMailboxBoxExpired {
		t.Fatalf("expired mailbox-open got %+v, want MAILBOX_BOX_EXPIRED", evExp)
	}

	for _, ev := range []proto.Event{ev1, ev2, ev3, evExp} {
		raw, _ := json.Marshal(ev)
		for _, secret := range []string{secretLink, "NOTUP_SECRET_LINK", fakeCT, expiredCT, "privkey:"} {
			if strings.Contains(string(raw), secret) {
				t.Fatalf("error event leaked secret %q: %s", secret, string(raw))
			}
		}
	}
	diagText := s.diag.String()
	for _, secret := range []string{secretLink, "NOTUP_SECRET_LINK", fakeCT, expiredCT, "privkey:"} {
		if strings.Contains(diagText, secret) {
			t.Fatalf("diag stderr leaked secret %q", secret)
		}
	}

	sendMap(t, s, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, s, func(e proto.Event) bool { return e.Event == "exited" })
}

func TestMailboxServePreservesOpaqueUTF8Owner(t *testing.T) {
	utf8Owner := "user:张伟 · José 🚀"
	utf8Stripped := "张伟 · José 🚀"
	utf8NFD := "user:张伟 · Jose\u0301 🚀"
	relay := labrelay.Start(t)
	derp := relay.Config()
	start := func(owner, device string) (*session, proto.Event) {
		dir := t.TempDir()
		keyFile := filepath.Join(dir, "device.key")
		if _, err := keys.Generate(keyFile, false); err != nil {
			t.Fatal(err)
		}
		s := startSession(t)
		s.expect(t, "hello")
		up := upFields(dir, keyFile)
		up["owner"] = owner
		up["deviceId"] = device
		up["derp"] = map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}
		sendMap(t, s, up)
		s.expect(t, "state")
		return s, s.expect(t, "state")
	}

	auth, authRunning := start("alice", "alice-dev")
	member, _ := start(utf8Owner, "utf8-dev")
	defer func() {
		sendMap(t, member, map[string]any{"v": proto.Version, "op": "down"})
		sendMap(t, auth, map[string]any{"v": proto.Version, "op": "down"})
	}()

	sendMap(t, member, map[string]any{
		"v": proto.Version, "op": "derive-client-key", "requestId": "d-utf8", "serverPublic": authRunning.ServerPublic,
	})
	derivedEv := waitEvent(t, member, func(e proto.Event) bool { return e.RequestID == "d-utf8" })
	expiry := time.Now().Add(20 * time.Minute).UnixMilli()
	payload := "mobe-invite:v3:UTF8_OWNER_PAYLOAD"

	sendMap(t, auth, map[string]any{
		"v": proto.Version, "op": "mailbox-seal", "requestId": "s-utf8",
		"binding": map[string]any{
			"requestId": "req-u1", "mailboxId": "mb-u1", "org": "acme", "uid": "sub-u1", "owner": utf8Owner,
			"devicePublicKey": derivedEv.ClientPublic, "expiresAtMs": expiry,
		},
		"payload": payload,
	})
	sealedEv := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "s-utf8" })
	if sealedEv.Event != "mailbox-sealed" {
		t.Fatalf("utf8 mailbox-seal failed: %+v", sealedEv)
	}

	sendMap(t, member, map[string]any{
		"v": proto.Version, "op": "mailbox-open", "requestId": "o-utf8",
		"authorityServerPublic": authRunning.ServerPublic,
		"binding":               map[string]any{"requestId": "req-u1", "mailboxId": "mb-u1", "org": "acme", "uid": "sub-u1"},
		"ciphertext":            sealedEv.Ciphertext,
	})
	openedEv := waitEvent(t, member, func(e proto.Event) bool { return e.RequestID == "o-utf8" })
	if openedEv.Event != "mailbox-opened" || openedEv.Payload != payload {
		t.Fatalf("utf8 mailbox-open failed: %+v", openedEv)
	}

	for idx, mismatch := range []string{utf8NFD, utf8Stripped, utf8Owner + " "} {
		reqID := fmt.Sprintf("req-u-m-%d", idx)
		sReq := fmt.Sprintf("s-m-%d", idx)
		oReq := fmt.Sprintf("o-m-%d", idx)
		sendMap(t, auth, map[string]any{
			"v": proto.Version, "op": "mailbox-seal", "requestId": sReq,
			"binding": map[string]any{
				"requestId": reqID, "mailboxId": "mb-u1", "org": "acme", "uid": "sub-u1", "owner": mismatch,
				"devicePublicKey": derivedEv.ClientPublic, "expiresAtMs": expiry,
			},
			"payload": payload,
		})
		sealedBad := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == sReq })
		sendMap(t, member, map[string]any{
			"v": proto.Version, "op": "mailbox-open", "requestId": oReq,
			"authorityServerPublic": authRunning.ServerPublic,
			"binding":               map[string]any{"requestId": reqID, "mailboxId": "mb-u1", "org": "acme", "uid": "sub-u1"},
			"ciphertext":            sealedBad.Ciphertext,
		})
		openedBad := waitEvent(t, member, func(e proto.Event) bool { return e.RequestID == oReq })
		if openedBad.Event != "error" || openedBad.Code != proto.CodeMailboxBoxInvalid {
			t.Fatalf("mismatch owner %q must return MAILBOX_BOX_INVALID, got %+v", mismatch, openedBad)
		}
	}
}

func TestServeMailboxUUIDBindingAndLegacyNameControl(t *testing.T) {
	const (
		orgUUID      = "7b9f4e2a-6c1d-4a8e-9b3f-2d5e8c1a4f70"
		otherOrgUUID = "3f8c2b1e-9a4d-4f6c-8e2a-1b7d9c4e5a23"
		legacyOrg    = "acme"
		verifiedSub  = "sub-oidc-uuid-9876"
	)

	relay := labrelay.Start(t)
	derp := relay.Config()
	derpMap := map[string]any{"host": derp.Host, "derpPort": derp.DERPPort, "stunPort": derp.STUNPort, "insecureForTests": true}

	start := func(owner, device string) (*session, string, proto.Event) {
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

	auth, authAddr, authRunning := start("alice", "alice-dev")
	bob, _, _ := start("bob", "bob-dev")

	sendMap(t, bob, map[string]any{
		"v":            proto.Version,
		"op":           "derive-client-key",
		"requestId":    "dk-uuid",
		"serverPublic": authRunning.ServerPublic,
	})
	derivedEv := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "dk-uuid" })
	if derivedEv.Event != "client-key-derived" || !strings.HasPrefix(derivedEv.ClientPublic, "nodekey:") {
		t.Fatalf("unexpected derive-client-key event: %+v", derivedEv)
	}

	secretLink := "mobe-invite:v3:SECRET_UUID_SERVE_MARKER_" + authAddr
	expiry := time.Now().Add(20 * time.Minute).UnixMilli()

	sendMap(t, auth, map[string]any{
		"v":         proto.Version,
		"op":        "mailbox-seal",
		"requestId": "seal-uuid",
		"binding": map[string]any{
			"requestId":       "req-uuid-42",
			"mailboxId":       "mb-uuid",
			"org":             orgUUID,
			"uid":             verifiedSub,
			"owner":           "bob",
			"devicePublicKey": derivedEv.ClientPublic,
			"expiresAtMs":     expiry,
		},
		"payload": secretLink,
	})
	sealedUUID := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "seal-uuid" })
	if sealedUUID.Event != "mailbox-sealed" || sealedUUID.AuthorityServerPublic != authRunning.ServerPublic || sealedUUID.Ciphertext == "" {
		t.Fatalf("unexpected UUID mailbox-sealed event: %+v", sealedUUID)
	}
	sealedJSON, _ := json.Marshal(sealedUUID)
	for _, secret := range []string{secretLink, "SECRET_UUID_SERVE_MARKER", authAddr, "privkey:"} {
		if strings.Contains(string(sealedJSON), secret) {
			t.Fatalf("mailbox-sealed leaked secret %q", secret)
		}
	}

	for _, openReq := range []string{"open-uuid-before-rename", "open-uuid-after-rename"} {
		sendMap(t, bob, map[string]any{
			"v":                     proto.Version,
			"op":                    "mailbox-open",
			"requestId":             openReq,
			"authorityServerPublic": authRunning.ServerPublic,
			"binding": map[string]any{
				"requestId": "req-uuid-42",
				"mailboxId": "mb-uuid",
				"org":       orgUUID,
				"uid":       verifiedSub,
			},
			"ciphertext": sealedUUID.Ciphertext,
		})
		openedEv := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == openReq })
		if openedEv.Event != "mailbox-opened" || openedEv.Payload != secretLink || openedEv.ExpiresAtMs == nil || *openedEv.ExpiresAtMs != expiry {
			t.Fatalf("%s unexpected mailbox-opened event: %+v", openReq, openedEv)
		}
	}

	otherAuth := key.NewNode().Public().String()
	refusals := []struct {
		name string
		cmd  map[string]any
	}{
		{
			name: "mismatching org uuid",
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-uuid-org",
				"authorityServerPublic": authRunning.ServerPublic,
				"binding":               map[string]any{"requestId": "req-uuid-42", "mailboxId": "mb-uuid", "org": otherOrgUUID, "uid": verifiedSub},
				"ciphertext":            sealedUUID.Ciphertext,
			},
		},
		{
			name: "legacy name against uuid-bound envelope",
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-uuid-legacy-name",
				"authorityServerPublic": authRunning.ServerPublic,
				"binding":               map[string]any{"requestId": "req-uuid-42", "mailboxId": "mb-uuid", "org": legacyOrg, "uid": verifiedSub},
				"ciphertext":            sealedUUID.Ciphertext,
			},
		},
		{
			name: "mismatching uid",
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-uuid-uid",
				"authorityServerPublic": authRunning.ServerPublic,
				"binding":               map[string]any{"requestId": "req-uuid-42", "mailboxId": "mb-uuid", "org": orgUUID, "uid": "sub-oidc-other"},
				"ciphertext":            sealedUUID.Ciphertext,
			},
		},
		{
			name: "mismatching authority pin",
			cmd: map[string]any{
				"v": proto.Version, "op": "mailbox-open", "requestId": "err-uuid-pin",
				"authorityServerPublic": otherAuth,
				"binding":               map[string]any{"requestId": "req-uuid-42", "mailboxId": "mb-uuid", "org": orgUUID, "uid": verifiedSub},
				"ciphertext":            sealedUUID.Ciphertext,
			},
		},
	}
	for _, tc := range refusals {
		sendMap(t, bob, tc.cmd)
		reqID := tc.cmd["requestId"].(string)
		ev := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == reqID })
		if ev.Event != "error" || ev.Code != proto.CodeMailboxBoxInvalid {
			t.Fatalf("%s: got %+v, want error %s", tc.name, ev, proto.CodeMailboxBoxInvalid)
		}
		evJSON, _ := json.Marshal(ev)
		for _, secret := range []string{secretLink, "SECRET_UUID_SERVE_MARKER", authAddr, sealedUUID.Ciphertext, "privkey:"} {
			if strings.Contains(string(evJSON), secret) {
				t.Fatalf("%s: error event leaked secret %q", tc.name, secret)
			}
		}
	}

	sendMap(t, auth, map[string]any{
		"v":         proto.Version,
		"op":        "mailbox-seal",
		"requestId": "seal-legacy-control",
		"binding": map[string]any{
			"requestId":       "req-legacy-42",
			"mailboxId":       "mb-uuid",
			"org":             legacyOrg,
			"uid":             verifiedSub,
			"owner":           "bob",
			"devicePublicKey": derivedEv.ClientPublic,
			"expiresAtMs":     expiry,
		},
		"payload": secretLink,
	})
	sealedLegacy := waitEvent(t, auth, func(e proto.Event) bool { return e.RequestID == "seal-legacy-control" })
	if sealedLegacy.Event != "mailbox-sealed" || sealedLegacy.Ciphertext == "" {
		t.Fatalf("legacy control mailbox-seal failed: %+v", sealedLegacy)
	}

	sendMap(t, bob, map[string]any{
		"v":                     proto.Version,
		"op":                    "mailbox-open",
		"requestId":             "open-legacy-self",
		"authorityServerPublic": authRunning.ServerPublic,
		"binding": map[string]any{
			"requestId": "req-legacy-42",
			"mailboxId": "mb-uuid",
			"org":       legacyOrg,
			"uid":       verifiedSub,
		},
		"ciphertext": sealedLegacy.Ciphertext,
	})
	openedLegacy := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "open-legacy-self" })
	if openedLegacy.Event != "mailbox-opened" || openedLegacy.Payload != secretLink {
		t.Fatalf("legacy control self-open failed: %+v", openedLegacy)
	}

	sendMap(t, bob, map[string]any{
		"v":                     proto.Version,
		"op":                    "mailbox-open",
		"requestId":             "open-legacy-against-uuid",
		"authorityServerPublic": authRunning.ServerPublic,
		"binding": map[string]any{
			"requestId": "req-legacy-42",
			"mailboxId": "mb-uuid",
			"org":       orgUUID,
			"uid":       verifiedSub,
		},
		"ciphertext": sealedLegacy.Ciphertext,
	})
	refusedLegacy := waitEvent(t, bob, func(e proto.Event) bool { return e.RequestID == "open-legacy-against-uuid" })
	if refusedLegacy.Event != "error" || refusedLegacy.Code != proto.CodeMailboxBoxInvalid {
		t.Fatalf("legacy name-bound box opened with UUID must return MAILBOX_BOX_INVALID, got %+v", refusedLegacy)
	}
	refusedJSON, _ := json.Marshal(refusedLegacy)
	for _, secret := range []string{secretLink, "SECRET_UUID_SERVE_MARKER", authAddr, sealedLegacy.Ciphertext, "privkey:"} {
		if strings.Contains(string(refusedJSON), secret) {
			t.Fatalf("legacy control refusal leaked secret %q", secret)
		}
	}

	for _, diagText := range []string{auth.diag.String(), bob.diag.String()} {
		for _, secret := range []string{secretLink, "SECRET_UUID_SERVE_MARKER", authAddr, sealedUUID.Ciphertext, sealedLegacy.Ciphertext, "privkey:"} {
			if strings.Contains(diagText, secret) {
				t.Fatalf("diag stderr leaked secret %q", secret)
			}
		}
	}

	sendMap(t, bob, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, bob, func(e proto.Event) bool { return e.Event == "exited" })
	sendMap(t, auth, map[string]any{"v": proto.Version, "op": "down"})
	waitEvent(t, auth, func(e proto.Event) bool { return e.Event == "exited" })
}
