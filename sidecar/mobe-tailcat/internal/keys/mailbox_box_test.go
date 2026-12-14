// Unit tests for NodePrivate authenticated NaCl box sealing and opening for P2 mailbox.
package keys

import (
	"encoding/base64"
	"errors"
	"strings"
	"testing"

	"tailscale.com/types/key"
)

func TestMailboxBoxRoundTripAndPinning(t *testing.T) {
	authSrv := key.NewNode()
	otherSrv := key.NewNode()
	appClient := key.NewNode()
	otherApp := key.NewNode()

	derived, err := DeriveClientPrivate(appClient, authSrv.Public())
	if err != nil {
		t.Fatal(err)
	}
	nowMs := int64(1793070000000)
	expiresAtMs := nowMs + 1800000
	secretPayload := "mobe-invite:v3:SECRET_LINK_MARKER_tcFakePskMaterial1234567890"

	sealBinding := MailboxSealBinding{
		RequestID:       "req-001",
		MailboxID:       "mb-001",
		Org:             "acme",
		UID:             "sub-oidc-9876",
		Owner:           "alice",
		DevicePublicKey: derived.Public().String(),
		ExpiresAtMs:     expiresAtMs,
	}
	authPub, ciphertext, err := SealMailbox(authSrv, sealBinding, secretPayload, nowMs)
	if err != nil {
		t.Fatalf("SealMailbox failed: %v", err)
	}
	if authPub != authSrv.Public().String() {
		t.Fatalf("authorityServerPublic = %q, want %q", authPub, authSrv.Public().String())
	}
	if strings.Contains(ciphertext, secretPayload) || strings.Contains(ciphertext, "SECRET_LINK_MARKER") {
		t.Fatal("ciphertext leaked plaintext payload")
	}

	openBinding := MailboxOpenBinding{
		RequestID: "req-001",
		MailboxID: "mb-001",
		Org:       "acme",
		UID:       "sub-oidc-9876",
	}
	gotPayload, gotExpiry, err := OpenMailbox(appClient, authPub, openBinding, "alice", ciphertext, nowMs+1000)
	if err != nil {
		t.Fatalf("OpenMailbox failed: %v", err)
	}
	if gotPayload != secretPayload || gotExpiry != expiresAtMs {
		t.Fatalf("opened = (%q, %d), want (%q, %d)", gotPayload, gotExpiry, secretPayload, expiresAtMs)
	}

	assertNoLeak := func(t *testing.T, err error) {
		t.Helper()
		if err == nil {
			t.Fatal("expected error")
		}
		msg := err.Error()
		for _, secret := range []string{secretPayload, "SECRET_LINK_MARKER", ciphertext, "privkey:"} {
			if strings.Contains(msg, secret) {
				t.Fatalf("error message leaked secret material: %q", msg)
			}
		}
	}

	t.Run("wrong pinned authority rejected", func(t *testing.T) {
		_, _, err := OpenMailbox(appClient, otherSrv.Public().String(), openBinding, "alice", ciphertext, nowMs+1000)
		if !errors.Is(err, ErrMailboxBoxInvalid) {
			t.Fatalf("got %v, want ErrMailboxBoxInvalid", err)
		}
		assertNoLeak(t, err)
	})

	t.Run("wrong applicant device key rejected", func(t *testing.T) {
		_, _, err := OpenMailbox(otherApp, authPub, openBinding, "alice", ciphertext, nowMs+1000)
		if !errors.Is(err, ErrMailboxBoxInvalid) {
			t.Fatalf("got %v, want ErrMailboxBoxInvalid", err)
		}
		assertNoLeak(t, err)
	})

	t.Run("tampered ciphertext rejected", func(t *testing.T) {
		raw, err := base64.RawURLEncoding.DecodeString(ciphertext)
		if err != nil {
			t.Fatal(err)
		}
		raw[len(raw)-1] ^= 0xff
		tampered := base64.RawURLEncoding.EncodeToString(raw)
		_, _, err = OpenMailbox(appClient, authPub, openBinding, "alice", tampered, nowMs+1000)
		if !errors.Is(err, ErrMailboxBoxInvalid) {
			t.Fatalf("got %v, want ErrMailboxBoxInvalid", err)
		}
		assertNoLeak(t, err)
	})

	t.Run("context and owner mismatch rejected", func(t *testing.T) {
		cases := []struct {
			name          string
			binding       MailboxOpenBinding
			expectedOwner string
		}{
			{"requestId", MailboxOpenBinding{RequestID: "req-other", MailboxID: "mb-001", Org: "acme", UID: "sub-oidc-9876"}, "alice"},
			{"mailboxId", MailboxOpenBinding{RequestID: "req-001", MailboxID: "mb-other", Org: "acme", UID: "sub-oidc-9876"}, "alice"},
			{"org", MailboxOpenBinding{RequestID: "req-001", MailboxID: "mb-001", Org: "other-org", UID: "sub-oidc-9876"}, "alice"},
			{"uid mismatch", MailboxOpenBinding{RequestID: "req-001", MailboxID: "mb-001", Org: "acme", UID: "sub-other"}, "alice"},
			{"uid set to cfg owner rejected", MailboxOpenBinding{RequestID: "req-001", MailboxID: "mb-001", Org: "acme", UID: "alice"}, "alice"},
			{"expected cfg owner mismatch", openBinding, "bob"},
			{"empty cfg owner fails closed", openBinding, ""},
		}
		for _, tc := range cases {
			t.Run(tc.name, func(t *testing.T) {
				_, _, err := OpenMailbox(appClient, authPub, tc.binding, tc.expectedOwner, ciphertext, nowMs+1000)
				if !errors.Is(err, ErrMailboxBoxInvalid) {
					t.Fatalf("got %v, want ErrMailboxBoxInvalid", err)
				}
				assertNoLeak(t, err)
			})
		}
	})

	t.Run("expired box returns ErrMailboxBoxExpired", func(t *testing.T) {
		_, _, err := OpenMailbox(appClient, authPub, openBinding, "alice", ciphertext, expiresAtMs)
		if !errors.Is(err, ErrMailboxBoxExpired) {
			t.Fatalf("got %v, want ErrMailboxBoxExpired", err)
		}
		assertNoLeak(t, err)
	})

	t.Run("validation rejects bad uid, owner, expiry, payload, self-seal", func(t *testing.T) {
		badCases := []struct {
			name    string
			binding MailboxSealBinding
			payload string
		}{
			{"user prefixed uid", MailboxSealBinding{RequestID: "r", MailboxID: "m", Org: "acme", UID: "user:sub-1", Owner: "alice", DevicePublicKey: derived.Public().String(), ExpiresAtMs: expiresAtMs}, "ok"},
			{"empty owner", MailboxSealBinding{RequestID: "r", MailboxID: "m", Org: "acme", UID: "sub-1", Owner: "", DevicePublicKey: derived.Public().String(), ExpiresAtMs: expiresAtMs}, "ok"},
			{"expiry past", MailboxSealBinding{RequestID: "r", MailboxID: "m", Org: "acme", UID: "sub-1", Owner: "alice", DevicePublicKey: derived.Public().String(), ExpiresAtMs: nowMs}, "ok"},
			{"expiry over 1h", MailboxSealBinding{RequestID: "r", MailboxID: "m", Org: "acme", UID: "sub-1", Owner: "alice", DevicePublicKey: derived.Public().String(), ExpiresAtMs: nowMs + 3600001}, "ok"},
			{"self seal", MailboxSealBinding{RequestID: "r", MailboxID: "m", Org: "acme", UID: "sub-1", Owner: "alice", DevicePublicKey: authSrv.Public().String(), ExpiresAtMs: expiresAtMs}, "ok"},
			{"empty payload", sealBinding, ""},
			{"oversized payload", sealBinding, strings.Repeat("a", MaxMailboxPayload+1)},
		}
		for _, tc := range badCases {
			t.Run(tc.name, func(t *testing.T) {
				_, _, err := SealMailbox(authSrv, tc.binding, tc.payload, nowMs)
				if !errors.Is(err, ErrMailboxBadInput) {
					t.Fatalf("got %v, want ErrMailboxBadInput", err)
				}
			})
		}
	})

	t.Run("opaque utf8 owner including literal user prefix preserved verbatim", func(t *testing.T) {
		for _, owner := range []string{"张伟 · José 🚀", "user:张伟 · José 🚀"} {
			utf8Bind := MailboxSealBinding{
				RequestID:       "req-utf8",
				MailboxID:       "mb-utf8",
				Org:             "acme",
				UID:             "sub-oidc-utf8-01",
				Owner:           owner,
				DevicePublicKey: derived.Public().String(),
				ExpiresAtMs:     expiresAtMs,
			}
			utf8Open := MailboxOpenBinding{
				RequestID: "req-utf8",
				MailboxID: "mb-utf8",
				Org:       "acme",
				UID:       "sub-oidc-utf8-01",
			}
			pub, ct, err := SealMailbox(authSrv, utf8Bind, secretPayload, nowMs)
			if err != nil {
				t.Fatalf("SealMailbox owner=%q failed: %v", owner, err)
			}
			gotPayload, gotExp, err := OpenMailbox(appClient, pub, utf8Open, owner, ct, nowMs+1000)
			if err != nil || gotPayload != secretPayload || gotExp != expiresAtMs {
				t.Fatalf("OpenMailbox owner=%q failed: payload=%q exp=%d err=%v", owner, gotPayload, gotExp, err)
			}
			mismatches := []string{
				strings.ReplaceAll(owner, "José", "Jose\u0301"),
				strings.ToLower(owner),
				owner + " ",
				" " + owner,
			}
			if strings.HasPrefix(owner, "user:") {
				mismatches = append(mismatches, strings.TrimPrefix(owner, "user:"))
			} else {
				mismatches = append(mismatches, "user:"+owner)
			}
			for _, mismatch := range mismatches {
				if _, _, err := OpenMailbox(appClient, pub, utf8Open, mismatch, ct, nowMs+1000); !errors.Is(err, ErrMailboxBoxInvalid) {
					t.Fatalf("owner=%q vs variant=%q got %v, want ErrMailboxBoxInvalid", owner, mismatch, err)
				}
			}
		}
		if _, _, err := SealMailbox(authSrv, MailboxSealBinding{
			RequestID:       "req-utf8-invalid",
			MailboxID:       "mb-utf8",
			Org:             "acme",
			UID:             "sub-oidc-utf8-01",
			Owner:           string([]byte{0xff, 0xfe}),
			DevicePublicKey: derived.Public().String(),
			ExpiresAtMs:     expiresAtMs,
		}, secretPayload, nowMs); !errors.Is(err, ErrMailboxBadInput) {
			t.Fatalf("invalid utf8 owner got %v, want ErrMailboxBadInput", err)
		}
	})
}

func TestMailboxBoxUUIDBindingAndLegacyNameControl(t *testing.T) {
	const (
		orgUUID      = "7b9f4e2a-6c1d-4a8e-9b3f-2d5e8c1a4f70"
		otherOrgUUID = "3f8c2b1e-9a4d-4f6c-8e2a-1b7d9c4e5a23"
		legacyOrg    = "acme"
		verifiedUID  = "sub-oidc-uuid-9876"
	)

	authSrv := key.NewNode()
	otherSrv := key.NewNode()
	appClient := key.NewNode()
	otherApp := key.NewNode()

	derived, err := DeriveClientPrivate(appClient, authSrv.Public())
	if err != nil {
		t.Fatal(err)
	}
	nowMs := int64(1793070000000)
	expiresAtMs := nowMs + 1800000
	secretPayload := "mobe-invite:v3:SECRET_UUID_LINK_MARKER_tcFakePskMaterial1234567890"

	uuidSealBinding := MailboxSealBinding{
		RequestID:       "req-uuid-001",
		MailboxID:       "mb-uuid-001",
		Org:             orgUUID,
		UID:             verifiedUID,
		Owner:           "alice",
		DevicePublicKey: derived.Public().String(),
		ExpiresAtMs:     expiresAtMs,
	}
	authPub, uuidCiphertext, err := SealMailbox(authSrv, uuidSealBinding, secretPayload, nowMs)
	if err != nil {
		t.Fatalf("SealMailbox with UUID org failed: %v", err)
	}
	if authPub != authSrv.Public().String() {
		t.Fatalf("authorityServerPublic = %q, want %q", authPub, authSrv.Public().String())
	}
	if strings.Contains(uuidCiphertext, secretPayload) || strings.Contains(uuidCiphertext, "SECRET_UUID_LINK_MARKER") {
		t.Fatal("ciphertext leaked plaintext payload")
	}

	uuidOpenBinding := MailboxOpenBinding{
		RequestID: "req-uuid-001",
		MailboxID: "mb-uuid-001",
		Org:       orgUUID,
		UID:       verifiedUID,
	}
	for _, phase := range []string{"before-rename", "after-rename"} {
		t.Run("canonical uuid4 "+phase, func(t *testing.T) {
			gotPayload, gotExpiry, err := OpenMailbox(appClient, authPub, uuidOpenBinding, "alice", uuidCiphertext, nowMs+1000)
			if err != nil {
				t.Fatalf("OpenMailbox with UUID org (%s) failed: %v", phase, err)
			}
			if gotPayload != secretPayload || gotExpiry != expiresAtMs {
				t.Fatalf("opened (%s) = (%q, %d), want (%q, %d)", phase, gotPayload, gotExpiry, secretPayload, expiresAtMs)
			}
		})
	}

	assertNoLeak := func(t *testing.T, err error, ct string) {
		t.Helper()
		if err == nil {
			t.Fatal("expected error")
		}
		msg := err.Error()
		for _, secret := range []string{secretPayload, "SECRET_UUID_LINK_MARKER", ct, "privkey:"} {
			if strings.Contains(msg, secret) {
				t.Fatalf("error message leaked secret material: %q", msg)
			}
		}
	}

	t.Run("uuid binding mismatch uid and authority pin rejected", func(t *testing.T) {
		cases := []struct {
			name     string
			client   key.NodePrivate
			authPin  string
			binding  MailboxOpenBinding
			expOwner string
		}{
			{"other uuid", appClient, authPub, MailboxOpenBinding{RequestID: "req-uuid-001", MailboxID: "mb-uuid-001", Org: otherOrgUUID, UID: verifiedUID}, "alice"},
			{"uppercase uuid", appClient, authPub, MailboxOpenBinding{RequestID: "req-uuid-001", MailboxID: "mb-uuid-001", Org: strings.ToUpper(orgUUID), UID: verifiedUID}, "alice"},
			{"legacy name against uuid box", appClient, authPub, MailboxOpenBinding{RequestID: "req-uuid-001", MailboxID: "mb-uuid-001", Org: legacyOrg, UID: verifiedUID}, "alice"},
			{"uid mismatch", appClient, authPub, MailboxOpenBinding{RequestID: "req-uuid-001", MailboxID: "mb-uuid-001", Org: orgUUID, UID: "sub-oidc-other"}, "alice"},
			{"authority pin mismatch", appClient, otherSrv.Public().String(), uuidOpenBinding, "alice"},
			{"wrong applicant device key", otherApp, authPub, uuidOpenBinding, "alice"},
		}
		for _, tc := range cases {
			t.Run(tc.name, func(t *testing.T) {
				_, _, err := OpenMailbox(tc.client, tc.authPin, tc.binding, tc.expOwner, uuidCiphertext, nowMs+1000)
				if !errors.Is(err, ErrMailboxBoxInvalid) {
					t.Fatalf("got %v, want ErrMailboxBoxInvalid", err)
				}
				assertNoLeak(t, err, uuidCiphertext)
			})
		}
	})

	t.Run("legacy name-bound envelope refused when opened against intended uuid", func(t *testing.T) {
		legacySealBinding := MailboxSealBinding{
			RequestID:       "req-legacy-001",
			MailboxID:       "mb-uuid-001",
			Org:             legacyOrg,
			UID:             verifiedUID,
			Owner:           "alice",
			DevicePublicKey: derived.Public().String(),
			ExpiresAtMs:     expiresAtMs,
		}
		legacyAuthPub, legacyCiphertext, err := SealMailbox(authSrv, legacySealBinding, secretPayload, nowMs)
		if err != nil {
			t.Fatalf("SealMailbox legacy control failed: %v", err)
		}
		gotPayload, gotExpiry, err := OpenMailbox(appClient, legacyAuthPub, MailboxOpenBinding{
			RequestID: "req-legacy-001",
			MailboxID: "mb-uuid-001",
			Org:       legacyOrg,
			UID:       verifiedUID,
		}, "alice", legacyCiphertext, nowMs+1000)
		if err != nil || gotPayload != secretPayload || gotExpiry != expiresAtMs {
			t.Fatalf("legacy control self-open failed: payload=%q exp=%d err=%v", gotPayload, gotExpiry, err)
		}
		_, _, err = OpenMailbox(appClient, legacyAuthPub, MailboxOpenBinding{
			RequestID: "req-legacy-001",
			MailboxID: "mb-uuid-001",
			Org:       orgUUID,
			UID:       verifiedUID,
		}, "alice", legacyCiphertext, nowMs+1000)
		if !errors.Is(err, ErrMailboxBoxInvalid) {
			t.Fatalf("legacy name-bound box opened with UUID got %v, want ErrMailboxBoxInvalid", err)
		}
		assertNoLeak(t, err, legacyCiphertext)
	})
}
