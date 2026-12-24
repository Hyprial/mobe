// Package redeemproof implements the protocol v2 session-bound X25519/HKDF-SHA256/HMAC-SHA256
// invite redemption possession proofs for mobe-tailcat:
//   - Prove / Verify (Purpose): bearer invite proof of MasterPublic possession.
//   - ProveDevice / VerifyDevice (DevicePurpose): device-bound invite proof of derived Peer possession.
//
// Decision record: docs/design/tailnet-store-only-redemption-2026-12-12.md,
// revised device-bound ruling (2026-12-12), and contract/tailcat-admission/redeem-proof.md.
// Uses Go standard library crypto/ecdh, crypto/hkdf, crypto/hmac, and crypto/sha256
// without custom curve arithmetic, and never embeds private keys or shared secrets in errors.
//
// ParsePublic and MAC are for other proof packages. ParsePublic accepts only a
// canonical nodekey: text of a usable X25519 key. MAC is the construction above with
// the caller's purpose and transcript: X25519 between the local private key and the
// remote public key, HKDF-SHA256 salted with the challenge and bound to the purpose,
// then HMAC-SHA256 over the transcript. The caller checks which keys may take part.
package redeemproof

import (
	"bytes"
	"crypto/ecdh"
	"crypto/hkdf"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"strings"
	"unicode/utf8"

	"tailscale.com/types/key"
)

const (
	ProtocolVersion uint32 = 2
	Purpose                = "mobe-tailcat/redeem-proof/v2"
	DevicePurpose          = "mobe-tailcat/redeem-device-proof/v2"
	nodeKeyPrefix          = "nodekey:"
	nodeKeyTextLen         = len(nodeKeyPrefix) + 64
	maxLongIDBytes         = 1024
	maxShortIDBytes        = 128
)

var (
	ErrInvalidInput  = errors.New("invalid redeem proof input")
	ErrKeyAgreement  = errors.New("redeem proof key agreement failed")
	lowOrderProbeKey = mustLowOrderProbeKey()
)

type Context struct {
	Peer            string
	AuthorityID     string
	AuthorityServer string
	TailnetID       string
	SpaceID         string
	InviteID        string
	Generation      string
	MasterPublic    string
	OperationID     string
	Challenge       [32]byte
}

type parsedContextKeys struct {
	peerNode            key.NodePublic
	peerECDH            *ecdh.PublicKey
	authorityServerNode key.NodePublic
	authorityServerECDH *ecdh.PublicKey
	masterNode          key.NodePublic
	masterECDH          *ecdh.PublicKey
}

func Prove(master key.NodePrivate, c Context) ([32]byte, error) {
	localPriv, localPub, err := parsePrivate(master)
	if err != nil {
		return [32]byte{}, err
	}
	parsed, err := validateContext(c)
	if err != nil {
		return [32]byte{}, err
	}
	if localPub != parsed.masterNode {
		return [32]byte{}, ErrInvalidInput
	}
	return computeMAC(localPriv, parsed.authorityServerECDH, c.Challenge, Purpose, encodeTranscript(c))
}

func Verify(server key.NodePrivate, c Context, mac [32]byte) bool {
	localPriv, localPub, err := parsePrivate(server)
	if err != nil {
		return false
	}
	parsed, err := validateContext(c)
	if err != nil {
		return false
	}
	if localPub != parsed.authorityServerNode {
		return false
	}
	expected, err := computeMAC(localPriv, parsed.masterECDH, c.Challenge, Purpose, encodeTranscript(c))
	if err != nil {
		return false
	}
	return hmac.Equal(expected[:], mac[:])
}

func ProveDevice(derived key.NodePrivate, c Context) ([32]byte, error) {
	localPriv, localPub, err := parsePrivate(derived)
	if err != nil {
		return [32]byte{}, err
	}
	parsed, err := validateDeviceContext(c)
	if err != nil {
		return [32]byte{}, err
	}
	if localPub != parsed.peerNode {
		return [32]byte{}, ErrInvalidInput
	}
	return computeMAC(localPriv, parsed.authorityServerECDH, c.Challenge, DevicePurpose, encodeDeviceTranscript(c))
}

func VerifyDevice(server key.NodePrivate, c Context, mac [32]byte) bool {
	localPriv, localPub, err := parsePrivate(server)
	if err != nil {
		return false
	}
	parsed, err := validateDeviceContext(c)
	if err != nil {
		return false
	}
	if localPub != parsed.authorityServerNode {
		return false
	}
	expected, err := computeMAC(localPriv, parsed.peerECDH, c.Challenge, DevicePurpose, encodeDeviceTranscript(c))
	if err != nil {
		return false
	}
	return hmac.Equal(expected[:], mac[:])
}

func DecodeBytes(s string) ([32]byte, bool) {
	var value [32]byte
	if len(s) != base64.RawURLEncoding.EncodedLen(len(value)) {
		return value, false
	}
	n, err := base64.RawURLEncoding.Strict().Decode(value[:], []byte(s))
	return value, err == nil && n == len(value)
}

func ParsePublic(text string) (key.NodePublic, error) {
	public, _, err := parseCanonicalPublic(text)
	return public, err
}

func MAC(local key.NodePrivate, remote string, challenge [32]byte, purpose string, transcript []byte) ([32]byte, error) {
	private, _, err := parsePrivate(local)
	if err != nil {
		return [32]byte{}, err
	}
	_, public, err := parseCanonicalPublic(remote)
	if err != nil {
		return [32]byte{}, err
	}
	return computeMAC(private, public, challenge, purpose, transcript)
}

func computeMAC(local *ecdh.PrivateKey, remote *ecdh.PublicKey, challenge [32]byte, purpose string, transcript []byte) ([32]byte, error) {
	shared, err := local.ECDH(remote)
	if err != nil || len(shared) != 32 || isAllZero(shared) {
		clear(shared)
		return [32]byte{}, ErrKeyAgreement
	}
	defer clear(shared)

	macKey, err := hkdf.Key(sha256.New, shared, challenge[:], purpose, 32)
	if err != nil || len(macKey) != 32 {
		clear(macKey)
		return [32]byte{}, ErrKeyAgreement
	}
	defer clear(macKey)

	h := hmac.New(sha256.New, macKey)
	h.Write(transcript)
	var out [32]byte
	copy(out[:], h.Sum(nil))
	return out, nil
}

func encodeTranscript(c Context) []byte {
	total := 4 + len(Purpose) + 4 +
		4 + len(c.Peer) +
		4 + len(c.AuthorityID) +
		4 + len(c.AuthorityServer) +
		4 + len(c.TailnetID) +
		4 + len(c.SpaceID) +
		4 + len(c.InviteID) +
		4 + len(c.Generation) +
		4 + len(c.MasterPublic) +
		4 + len(c.OperationID) +
		4 + len(c.Challenge)
	buf := make([]byte, 0, total)
	buf = appendLengthPrefixed(buf, []byte(Purpose))
	buf = binary.BigEndian.AppendUint32(buf, ProtocolVersion)
	buf = appendLengthPrefixed(buf, []byte(c.Peer))
	buf = appendLengthPrefixed(buf, []byte(c.AuthorityID))
	buf = appendLengthPrefixed(buf, []byte(c.AuthorityServer))
	buf = appendLengthPrefixed(buf, []byte(c.TailnetID))
	buf = appendLengthPrefixed(buf, []byte(c.SpaceID))
	buf = appendLengthPrefixed(buf, []byte(c.InviteID))
	buf = appendLengthPrefixed(buf, []byte(c.Generation))
	buf = appendLengthPrefixed(buf, []byte(c.MasterPublic))
	buf = appendLengthPrefixed(buf, []byte(c.OperationID))
	buf = appendLengthPrefixed(buf, c.Challenge[:])
	return buf
}

func encodeDeviceTranscript(c Context) []byte {
	total := 4 + len(DevicePurpose) + 4 +
		4 + len(c.Peer) +
		4 + len(c.AuthorityID) +
		4 + len(c.AuthorityServer) +
		4 + len(c.TailnetID) +
		4 + len(c.SpaceID) +
		4 + len(c.InviteID) +
		4 + len(c.Generation) +
		4 + len(c.OperationID) +
		4 + len(c.Challenge)
	buf := make([]byte, 0, total)
	buf = appendLengthPrefixed(buf, []byte(DevicePurpose))
	buf = binary.BigEndian.AppendUint32(buf, ProtocolVersion)
	buf = appendLengthPrefixed(buf, []byte(c.Peer))
	buf = appendLengthPrefixed(buf, []byte(c.AuthorityID))
	buf = appendLengthPrefixed(buf, []byte(c.AuthorityServer))
	buf = appendLengthPrefixed(buf, []byte(c.TailnetID))
	buf = appendLengthPrefixed(buf, []byte(c.SpaceID))
	buf = appendLengthPrefixed(buf, []byte(c.InviteID))
	buf = appendLengthPrefixed(buf, []byte(c.Generation))
	buf = appendLengthPrefixed(buf, []byte(c.OperationID))
	buf = appendLengthPrefixed(buf, c.Challenge[:])
	return buf
}

func appendLengthPrefixed(dst, data []byte) []byte {
	dst = binary.BigEndian.AppendUint32(dst, uint32(len(data)))
	return append(dst, data...)
}

func validateCommonFields(c Context) bool {
	return validID(c.AuthorityID, maxLongIDBytes) &&
		validID(c.TailnetID, maxLongIDBytes) &&
		validID(c.SpaceID, maxLongIDBytes) &&
		validID(c.InviteID, maxShortIDBytes) &&
		validID(c.Generation, maxShortIDBytes) &&
		validID(c.OperationID, maxShortIDBytes) &&
		!isAllZero(c.Challenge[:])
}

func validateContext(c Context) (parsedContextKeys, error) {
	if !validateCommonFields(c) {
		return parsedContextKeys{}, ErrInvalidInput
	}
	peerNode, peerECDH, err := parseCanonicalPublic(c.Peer)
	if err != nil {
		return parsedContextKeys{}, ErrInvalidInput
	}
	serverNode, serverECDH, err := parseCanonicalPublic(c.AuthorityServer)
	if err != nil {
		return parsedContextKeys{}, ErrInvalidInput
	}
	masterNode, masterECDH, err := parseCanonicalPublic(c.MasterPublic)
	if err != nil {
		return parsedContextKeys{}, ErrInvalidInput
	}
	if peerNode == masterNode || peerNode == serverNode || masterNode == serverNode {
		return parsedContextKeys{}, ErrInvalidInput
	}
	return parsedContextKeys{
		peerNode:            peerNode,
		peerECDH:            peerECDH,
		authorityServerNode: serverNode,
		authorityServerECDH: serverECDH,
		masterNode:          masterNode,
		masterECDH:          masterECDH,
	}, nil
}

func validateDeviceContext(c Context) (parsedContextKeys, error) {
	if c.MasterPublic != "" || !validateCommonFields(c) {
		return parsedContextKeys{}, ErrInvalidInput
	}
	peerNode, peerECDH, err := parseCanonicalPublic(c.Peer)
	if err != nil {
		return parsedContextKeys{}, ErrInvalidInput
	}
	serverNode, serverECDH, err := parseCanonicalPublic(c.AuthorityServer)
	if err != nil {
		return parsedContextKeys{}, ErrInvalidInput
	}
	if peerNode == serverNode {
		return parsedContextKeys{}, ErrInvalidInput
	}
	return parsedContextKeys{
		peerNode:            peerNode,
		peerECDH:            peerECDH,
		authorityServerNode: serverNode,
		authorityServerECDH: serverECDH,
	}, nil
}

func parsePrivate(k key.NodePrivate) (*ecdh.PrivateKey, key.NodePublic, error) {
	if k.IsZero() {
		return nil, key.NodePublic{}, ErrInvalidInput
	}
	pub := k.Public()
	if pub.IsZero() {
		return nil, key.NodePublic{}, ErrInvalidInput
	}
	raw := k.Raw32()
	defer clear(raw[:])
	priv, err := ecdh.X25519().NewPrivateKey(raw[:])
	if err != nil {
		return nil, key.NodePublic{}, ErrInvalidInput
	}
	pubRaw := pub.Raw32()
	if !bytes.Equal(priv.PublicKey().Bytes(), pubRaw[:]) {
		return nil, key.NodePublic{}, ErrInvalidInput
	}
	return priv, pub, nil
}

func parseCanonicalPublic(s string) (key.NodePublic, *ecdh.PublicKey, error) {
	if len(s) != nodeKeyTextLen || !strings.HasPrefix(s, nodeKeyPrefix) {
		return key.NodePublic{}, nil, ErrInvalidInput
	}
	var np key.NodePublic
	if err := np.UnmarshalText([]byte(s)); err != nil || np.IsZero() || np.String() != s {
		return key.NodePublic{}, nil, ErrInvalidInput
	}
	raw := np.Raw32()
	if !isCanonicalX25519(raw) {
		return key.NodePublic{}, nil, ErrInvalidInput
	}
	ecdhPub, err := ecdh.X25519().NewPublicKey(raw[:])
	if err != nil {
		return key.NodePublic{}, nil, ErrInvalidInput
	}
	probe, err := lowOrderProbeKey.ECDH(ecdhPub)
	if err != nil || isAllZero(probe) {
		clear(probe)
		return key.NodePublic{}, nil, ErrInvalidInput
	}
	clear(probe)
	return np, ecdhPub, nil
}

func isCanonicalX25519(raw [32]byte) bool {
	if raw[31]&0x80 != 0 {
		return false
	}
	if raw[31] != 0x7f {
		return true
	}
	for i := 30; i >= 1; i-- {
		if raw[i] != 0xff {
			return true
		}
	}
	return raw[0] < 0xed
}

func validID(s string, maxBytes int) bool {
	return s != "" && len(s) <= maxBytes && utf8.ValidString(s)
}

func isAllZero(b []byte) bool {
	var acc byte
	for _, v := range b {
		acc |= v
	}
	return acc == 0
}

func mustLowOrderProbeKey() *ecdh.PrivateKey {
	var raw [32]byte
	raw[31] = 0x40
	k, err := ecdh.X25519().NewPrivateKey(raw[:])
	if err != nil {
		panic(err)
	}
	return k
}
