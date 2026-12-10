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
