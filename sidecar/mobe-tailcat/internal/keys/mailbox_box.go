// Authenticated NaCl box sealing and opening for P2 BetterAuth mailbox invite delivery.
// Uses tailscale.com/types/key NodePrivate.SealTo / OpenFrom (Curve25519 + XSalsa20-Poly1305)
// without introducing custom cryptography or exposing private key material.
package keys

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"unicode/utf8"

	"go4.org/mem"
	"tailscale.com/types/key"
)

const (
	MaxMailboxPayload    = 64 * 1024
	MaxMailboxCiphertext = 128 * 1024
	MaxMailboxTTLMs      = int64(3600000)
	maxSafeJSONInt       = int64(1<<53 - 1)
)

var (
	ErrMailboxBadInput   = errors.New("invalid mailbox box input")
	ErrMailboxBoxInvalid = errors.New("invalid mailbox box")
	ErrMailboxBoxExpired = errors.New("mailbox box expired")
)

type MailboxSealBinding struct {
	RequestID       string `json:"requestId"`
	MailboxID       string `json:"mailboxId"`
	Org             string `json:"org"`
	UID             string `json:"uid"`
	Owner           string `json:"owner"`
	DevicePublicKey string `json:"devicePublicKey"`
	ExpiresAtMs     int64  `json:"expiresAtMs"`
}

type MailboxOpenBinding struct {
	RequestID string `json:"requestId"`
	MailboxID string `json:"mailboxId"`
	Org       string `json:"org"`
	UID       string `json:"uid"`
}

type MailboxEnvelope struct {
	V                     int    `json:"v"`
	RequestID             string `json:"requestId"`
	MailboxID             string `json:"mailboxId"`
	Org                   string `json:"org"`
	UID                   string `json:"uid"`
	Owner                 string `json:"owner"`
	DevicePublicKey       string `json:"devicePublicKey"`
	AuthorityServerPublic string `json:"authorityServerPublic"`
	ExpiresAtMs           int64  `json:"expiresAtMs"`
	Payload               string `json:"payload"`
}

func ValidBareUID(s string) bool {
	return s != "" && len(s) <= 1024 && utf8.ValidString(s) && !strings.HasPrefix(s, "user:")
}

func ValidOpaqueOwner(s string) bool {
	return s != "" && len(s) <= 1024 && utf8.ValidString(s)
}

func validBoxID(s string, max int) bool {
	return s != "" && len(s) <= max && utf8.ValidString(s)
}

func parseNodePublicStrict(s string) (key.NodePublic, bool) {
	if !strings.HasPrefix(s, "nodekey:") {
		return key.NodePublic{}, false
	}
	pub, err := key.ParseNodePublicUntyped(mem.S(strings.TrimPrefix(s, "nodekey:")))
	if err != nil || pub.IsZero() || pub.String() != s {
		return key.NodePublic{}, false
	}
	return pub, true
}

func SealMailbox(authorityServerPrivate key.NodePrivate, binding MailboxSealBinding, payload string, nowMs int64) (string, string, error) {
	if authorityServerPrivate.IsZero() {
		return "", "", ErrMailboxBadInput
	}
	if !validBoxID(binding.RequestID, 128) || !validBoxID(binding.MailboxID, 128) ||
		!validBoxID(binding.Org, 1024) || !ValidBareUID(binding.UID) || !ValidOpaqueOwner(binding.Owner) {
		return "", "", ErrMailboxBadInput
	}
	if binding.ExpiresAtMs <= nowMs || binding.ExpiresAtMs > nowMs+MaxMailboxTTLMs || binding.ExpiresAtMs > maxSafeJSONInt {
		return "", "", ErrMailboxBadInput
	}
	if len(payload) == 0 || len(payload) > MaxMailboxPayload || !utf8.ValidString(payload) {
		return "", "", ErrMailboxBadInput
	}
	recipientPub, ok := parseNodePublicStrict(binding.DevicePublicKey)
	if !ok {
		return "", "", ErrMailboxBadInput
	}
	authPub := authorityServerPrivate.Public().String()
	if binding.DevicePublicKey == authPub {
		return "", "", ErrMailboxBadInput
	}
	env := MailboxEnvelope{
		V:                     1,
		RequestID:             binding.RequestID,
		MailboxID:             binding.MailboxID,
		Org:                   binding.Org,
		UID:                   binding.UID,
		Owner:                 binding.Owner,
		DevicePublicKey:       binding.DevicePublicKey,
		AuthorityServerPublic: authPub,
		ExpiresAtMs:           binding.ExpiresAtMs,
		Payload:               payload,
	}
	cleartext, err := json.Marshal(env)
	if err != nil {
		return "", "", ErrMailboxBadInput
	}
	sealed := authorityServerPrivate.SealTo(recipientPub, cleartext)
	return authPub, base64.RawURLEncoding.EncodeToString(sealed), nil
}

func OpenMailbox(applicantClientPrivate key.NodePrivate, authorityServerPublic string, binding MailboxOpenBinding, expectedOwner string, ciphertext string, nowMs int64) (string, int64, error) {
	if applicantClientPrivate.IsZero() {
		return "", 0, ErrMailboxBadInput
	}
	authPub, ok := parseNodePublicStrict(authorityServerPublic)
	if !ok {
		return "", 0, ErrMailboxBadInput
	}
	if !validBoxID(binding.RequestID, 128) || !validBoxID(binding.MailboxID, 128) ||
		!validBoxID(binding.Org, 1024) || !ValidBareUID(binding.UID) {
		return "", 0, ErrMailboxBadInput
	}
	if len(ciphertext) == 0 || len(ciphertext) > MaxMailboxCiphertext || strings.ContainsRune(ciphertext, '=') {
		return "", 0, ErrMailboxBadInput
	}
	rawCT, err := base64.RawURLEncoding.DecodeString(ciphertext)
	if err != nil || len(rawCT) < 24 {
		return "", 0, ErrMailboxBadInput
	}
	if !ValidOpaqueOwner(expectedOwner) {
		return "", 0, ErrMailboxBoxInvalid
	}
	derivedPriv, err := DeriveClientPrivate(applicantClientPrivate, authPub)
	if err != nil {
		return "", 0, ErrMailboxBoxInvalid
	}
	cleartext, ok := derivedPriv.OpenFrom(authPub, rawCT)
	if !ok {
		return "", 0, ErrMailboxBoxInvalid
	}
	var env MailboxEnvelope
	if !decodeEnvelopeStrict(cleartext, &env) {
		return "", 0, ErrMailboxBoxInvalid
	}
	expectedDeviceKey := derivedPriv.Public().String()
	if env.V != 1 ||
		env.RequestID != binding.RequestID ||
		env.MailboxID != binding.MailboxID ||
		env.Org != binding.Org ||
		env.UID != binding.UID ||
		env.Owner != expectedOwner ||
		env.DevicePublicKey != expectedDeviceKey ||
		env.AuthorityServerPublic != authorityServerPublic ||
		len(env.Payload) == 0 || len(env.Payload) > MaxMailboxPayload || !utf8.ValidString(env.Payload) {
		return "", 0, ErrMailboxBoxInvalid
	}
	if env.ExpiresAtMs <= nowMs || env.ExpiresAtMs > maxSafeJSONInt {
		return "", 0, ErrMailboxBoxExpired
	}
	return env.Payload, env.ExpiresAtMs, nil
}

func decodeEnvelopeStrict(data []byte, out *MailboxEnvelope) bool {
	if !utf8.Valid(data) {
		return false
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	if tok, err := dec.Token(); err != nil || tok != json.Delim('{') {
		return false
	}
	seen := map[string]bool{}
	for dec.More() {
		k, err := dec.Token()
		if err != nil {
			return false
		}
		ks, ok := k.(string)
		if !ok || seen[ks] {
			return false
		}
		seen[ks] = true
		var skip json.RawMessage
		if err := dec.Decode(&skip); err != nil || bytes.Equal(bytes.TrimSpace(skip), []byte("null")) {
			return false
		}
	}
	if _, err := dec.Token(); err != nil {
		return false
	}
	if _, err := dec.Token(); err != io.EOF {
		return false
	}
	if len(seen) != 10 {
		return false
	}
	dec2 := json.NewDecoder(bytes.NewReader(data))
	dec2.DisallowUnknownFields()
	if err := dec2.Decode(out); err != nil {
		return false
	}
	return dec2.Decode(new(any)) == io.EOF
}
