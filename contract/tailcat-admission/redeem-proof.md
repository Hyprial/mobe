# Tailnet Invite Redemption Possession Proof (Protocol v2)

Normative contract for session-bound X25519 / HKDF-SHA256 / HMAC-SHA256
possession proofs used during store-only tailnet invite redemption.

Design ruling: [tailnet-store-only-redemption-2026-12-12.md](../../docs/design/tailnet-store-only-redemption-2026-12-12.md)
and the 2026-12-12 device-bound revision (existing `boundOwner`, `boundSubject`,
`boundClientPublic` only; no `boundMasterPublic` or approval-time master pin).
Reference Go implementation: `sidecar/mobe-tailcat/internal/redeemproof`.
Golden corpus: [redeem-proof.json](redeem-proof.json).

## 1. Two Distinct Proof Modes (No Cross-Purpose Fallback)

1. **Bearer link (`Prove` / `Verify`, purpose `mobe-tailcat/redeem-proof/v2`)**
   - Proves possession of `masterPublic` on the authenticated control connection
     whose transport-observed derived key is `peer`.
   - `sharedSecret = X25519(masterPrivate, authorityServerPublic) == X25519(authorityServerPrivate, masterPublic)`.
   - `Context.MasterPublic` is required, canonical, and distinct from `Peer` and
     `AuthorityServer`.
2. **Device-bound invite (`ProveDevice` / `VerifyDevice`, purpose `mobe-tailcat/redeem-device-proof/v2`)**
   - Device binding uses only the existing `boundOwner`, `boundSubject`
     (verified JWT `sub`), and `boundClientPublic` (JWT `devicePublicKey`, the
     per-authority derived X25519 key). No `boundMasterPublic` exists.
   - Proves possession of the authenticated, pinned derived key `peer` (`== boundClientPublic`)
     bound to the invite, generation, scope, operation, authority, and fresh
     connection challenge.
   - `sharedSecret = X25519(derivedPrivate, authorityServerPublic) == X25519(authorityServerPrivate, peerPublic)`.
   - `Context.MasterPublic` **must be empty** (`""`) and is **omitted** from the
     device transcript.

Proofs are strictly domain-separated by distinct HKDF `info` strings, distinct
transcript prefixes, and incompatible `MasterPublic` rules. A bearer MAC must
never verify under `VerifyDevice`, and a device MAC must never verify under
`Verify`.

## 2. Security Boundary and Primitives

- Static X25519 key agreement (`tailscale.com/types/key.NodePrivate`), not a
  signature; private keys and shared secrets never leave the key holder.
- Local authority verification only (non-transferable); does not prove user
  identity.
- Freshness: the authority generates a random 32-byte non-zero `challenge`
  (`crypto/rand`) scoped to one authenticated control connection, request, and
  original deadline. Applicant-supplied freshness is never accepted; `challenge`
  and `mac` do not enter durable operation identity or receipts.
- Standard primitives only (no hand-rolled curve math): RFC 7748 X25519
  (`crypto/ecdh.X25519`), RFC 5869 HKDF-SHA256 (`crypto/hkdf`), RFC 2104
  HMAC-SHA256 (`crypto/hmac`, `crypto/sha256`), and constant-time `hmac.Equal`.

Fixed constants:
- `protocolVersion`: `2` (`u32be` `0x00000002`; no downgrade or v1 fallback)
- Bearer `purpose`: `"mobe-tailcat/redeem-proof/v2"` (28 UTF-8 bytes)
- Device `devicePurpose`: `"mobe-tailcat/redeem-device-proof/v2"` (35 UTF-8 bytes)
- Both purposes are distinct from `mobe-tailcat/client-per-server/v1\x00` and mailbox sealing.

Derivation for mode `P` (`purpose` or `devicePurpose`):
1. `sharedSecret = X25519(localPrivate, remotePublic)` (32 bytes; reject ECDH error or all-zero output).
2. `macKey = HKDF-SHA256(ikm = sharedSecret, salt = challenge, info = P, L = 32)`.
3. `mac = HMAC-SHA256(key = macKey, msg = encodeTranscript_P(context))` (32 bytes).
4. Verify with `hmac.Equal(expected, mac)` after full input validation.

## 3. Canonical Transcript Encoding

All integers are unsigned 32-bit big-endian (`u32be`). Every string is encoded
as `u32be(len(utf8_bytes)) || utf8_bytes`.

| # | Field | Bearer (`redeem-proof/v2`) | Device (`redeem-device-proof/v2`) | Validation |
| --- | --- | --- | --- | --- |
| 0 | purpose | `u32be(28) \|\| utf8(Purpose)` | `u32be(35) \|\| utf8(DevicePurpose)` | Fixed constant |
| 1 | protocolVersion | `u32be(2)` | `u32be(2)` | Fixed 4 bytes |
| 2 | `peer` | `u32be(72) \|\| utf8(peer)` | `u32be(72) \|\| utf8(peer)` | Canonical `nodekey:` (derived peer; proven key in device mode) |
| 3 | `authorityId` | `u32be(len) \|\| utf8` | `u32be(len) \|\| utf8` | Authority device ID; non-empty UTF-8, `<= 1024` bytes |
| 4 | `authorityServer` | `u32be(72) \|\| utf8` | `u32be(72) \|\| utf8` | Canonical `nodekey:` (authority static server key) |
| 5 | `tailnetId` | `u32be(len) \|\| utf8` | `u32be(len) \|\| utf8` | Root tailnet ID; non-empty UTF-8, `<= 1024` bytes |
| 6 | `spaceId` | `u32be(len) \|\| utf8` | `u32be(len) \|\| utf8` | Target scope ID; non-empty UTF-8, `<= 1024` bytes |
| 7 | `inviteId` | `u32be(len) \|\| utf8` | `u32be(len) \|\| utf8` | Invite ID; non-empty UTF-8, `<= 128` bytes |
| 8 | `generation` | `u32be(len) \|\| utf8` | `u32be(len) \|\| utf8` | Non-empty stable issue `operationId`; UTF-8, `<= 128` bytes |
| 9 | `masterPublic` | `u32be(72) \|\| utf8` | *(omitted; must be `""`)* | Bearer: canonical `nodekey:`; Device: must be empty |
| 10 | `operationId` | `u32be(len) \|\| utf8` | `u32be(len) \|\| utf8` | Redeem `operationId`; non-empty UTF-8, `<= 128` bytes |
| 11 | `challenge` | `u32be(32) \|\| challenge[0:32]` | `u32be(32) \|\| challenge[0:32]` | 32 raw bytes; must not be all-zero |

## 4. Key Validation Rules (Fail Closed)

1. Every active public key (`peer`, `authorityServer`, plus `masterPublic` in
   bearer mode) must be an exact 72-byte canonical `key.NodePublic` string
   (`"nodekey:"` + 64 lowercase hex), non-zero, with canonical X25519
   little-endian u-coordinate `< 2^255 - 19` (bit 255 clear), and not in the
   Curve25519 or twist low-order subgroup (verified via `ecdh.X25519` scalar
   multiplication by clamped $2^{254}$).
2. Key reuse is rejected:
   - Bearer: `peer`, `masterPublic`, and `authorityServer` pairwise distinct.
   - Device: `peer != authorityServer` and `masterPublic == ""`.
3. Private key binding:
   - `Prove(master, c)` rejects zero `master` or `master.Public().String() != c.MasterPublic`.
   - `ProveDevice(derived, c)` rejects zero `derived` or `derived.Public().String() != c.Peer`.
   - `Verify` / `VerifyDevice` return `false` on zero `server` or `server.Public().String() != c.AuthorityServer`.
   - Errors never embed private keys, shared secrets, or MAC keys.

## 5. Go Package API

The package lives in `sidecar/mobe-tailcat/internal/redeemproof`.

```go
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

func Prove(master key.NodePrivate, c Context) ([32]byte, error)
func Verify(server key.NodePrivate, c Context, mac [32]byte) bool
func ProveDevice(derived key.NodePrivate, c Context) ([32]byte, error)
func VerifyDevice(server key.NodePrivate, c Context, mac [32]byte) bool
```

## 6. Synthetic Golden Corpus

[redeem-proof.json](redeem-proof.json) holds deterministic test-only vectors
consumed by `sidecar/mobe-tailcat/internal/redeemproof/golden_test.go`. No
private key material is stored; keys and challenges derive from explicit
`mobe-test-only/...` UTF-8 labels (`clamp_rfc7748(SHA-256(label))`,
`keys.DeriveClientPrivate`, `SHA-256(label)`). Both bearer (`positive` /
`negative`) and device-bound (`devicePositive` / `deviceNegative`) sections pin
canonical transcripts, expected MACs, every-field mismatches, wrong keys,
session replay, invalid/low-order/reused keys, non-empty `masterPublic`, and
cross-purpose rejection.
