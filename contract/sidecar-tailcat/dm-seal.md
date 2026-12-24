# Local direct message sealing and opening

These two [stdio v8](README.md) operations are local to the running sidecar.
They reuse the membership response envelope. They do not run on peer control,
call OrgFS, issue admission decisions, or persist requests or results.

## Authority and direction

Before sealing, opening, retrying or accepting a receipt, the daemon obtains a
fresh `dm-roster` for the exact tailnet and organization space from the fixed
authority. It checks the snapshot version, both UIDs, their device IDs and
both public keys per device. It rejects missing, ambiguous, stale, revoked or
conflicting evidence. A display name cannot supply a UID. A shared root
tailnet alone grants no access to another space.

The sidecar checks local `membership-status` for that tailnet before and
after the cryptographic operation. It requires a ready, open tailnet without
a failure code, the exact numeric revision, and active local and peer rows
matching the supplied key pairs. The local device ID comes from `up`. The
loaded private keys must yield the pinned local public keys. The sidecar
authenticates the opaque organization revision and binding. Only the daemon
can determine if that organization revision is current and if the UIDs
match the roster. It must verify opened bindings before acting on them.

| Purpose | Device sealing | Device opening | Payload |
| --- | --- | --- | --- |
| `body` | Original sender | Original recipient | Exact body bytes |
| `receipt` | Original recipient | Original sender | Empty |
| `device-move` | Source device | Target device | One 32-byte key |

The recipient seals a receipt only after durable acceptance. It repeats the
original binding unchanged, including the sender's conversation ID and the
body digest. The sender compares every field with the outstanding delivery.
Authentication alone does not establish freshness or prevent replay. The
daemon owns duplicate suppression and delivery state. A bare transport ACK
cannot settle a direct message.

`device-move` hands the content key of one Agent move to another device of the
same user. Both UIDs are therefore equal, while `body` and `receipt` still
require two different UIDs. `messageId` and `conversationId` both hold the
operation ID of the move. The payload is exactly 32 bytes and `digest` covers
it. The daemon takes the target from its own rows of a fresh roster and the
target does the same for the source. One move does not land twice: the daemon
refuses an operation ID that was used before.

A sidecar that knows this purpose lists `device-move-v1` in
`hello.capabilities`. The daemon checks that before it writes the command and
otherwise reports `PEER_UPGRADE_REQUIRED`. A sidecar without the purpose
rejects the command with `BAD_REQUEST`, the same code as other invalid input.

## Frames

Each line fits the existing 1 MiB stdio limit. Requests have exactly `v` (8),
`op` (`dm-seal` or `dm-open`), `requestId` (1–128 UTF-8 bytes) and `params`.
Field names are case sensitive. Reject unknown, duplicate, missing or null
fields. Common `params` are as follows.

| Field | Value |
| --- | --- |
| `tailnetId`, `spaceId` | Root network and selected organization space |
| `revision` | Opaque string identifying the exact roster snapshot |
| `tailnetRevision` | JSON integer in 1..9007199254740991 |
| `purpose` | `body`, `receipt` or `device-move` |
| `peerDeviceId` | The other device for this operation |
| `selfMasterPublic`, `selfServerPublic` | Local roster row |
| `peerMasterPublic`, `peerServerPublic` | Other roster row |

IDs and `revision` each use 1–1024 UTF-8 bytes, without normalization.
The four keys must be distinct canonical nonzero X25519 public keys in
`nodekey:` plus 64 lowercase hex digits. Reject failed key agreement.
Binary strings use canonical unpadded base64url, without whitespace.

* `dm-seal` additionally requires `binding` and `payload`. Its result
  `data` contains only `ciphertext`.
* `dm-open` additionally requires only `ciphertext`. Its result `data`
  contains only the authenticated `binding` and `payload`.
* `binding` contains exactly `senderUid`, `recipientUid` (`u.<sub>` strings,
  equal for `device-move` and distinct otherwise), `senderDeviceId`, `recipientDeviceId` (distinct),
  `messageId`, `conversationId`, and `digest` (64 lowercase hex digits).
* Body `payload` decodes to 1–737280 bytes. The sidecar verifies SHA-256
  of those bytes against `digest` on both seal and open. Receipt `payload`
  is always the JSON string `""`. A `device-move` payload decodes to exactly
  32 bytes and follows the same digest rule as a body. Limit `ciphertext` to 1000000 characters.

A successful event contains exactly `v` (8), `event` (`membership-result`),
`requestId`, `op` and `data`. Both identifiers echo the request. On failure
the existing `error` event carries no message data. Invalid input, failed
authentication or a pin mismatch returns `BAD_REQUEST`. Startup and membership
failures retain their existing codes. A rejected or unsupported operation
cannot authorize delivery. Keep plaintext, bindings and keys out of logs.

## Ciphertext version 1

Use standard X25519, HKDF-SHA256 and AES-256-GCM. Both static device key
pairs contribute. This provides pairwise authentication. Either endpoint
can derive the shared key. There is no transferable signature or forward
secrecy after both private keys of an endpoint are compromised.

1. Compute `ikm = X25519(selfMasterPrivate, peerMasterPublic) || X25519(selfServerPrivate, peerServerPublic)`.
   Each term is 32 bytes. Reject all-zero shared secrets.
2. Generate a fresh random 32-byte salt. Derive 32 bytes with HKDF-SHA256
   using `ikm`, salt and the exact UTF-8 info `mobe-tailcat/dm/v1/` followed
   by the purpose. Never try another purpose on failure.
3. Encode each string as a four-byte unsigned big-endian byte count followed
   by its UTF-8 bytes. GCM associated data starts with the concatenation
   of `tailnetId`, `spaceId`, `revision` and canonical decimal
   `tailnetRevision`. Append the sealing device ID, its master and server
   public key strings, then the opening device ID and its corresponding
   public key strings in the same order.
4. For plaintext concatenate the same length-prefixed encoding of the
   seven binding fields in the order listed above, including the ASCII hex
   digest. Append the decoded payload bytes directly, without a length.
5. Use a fresh random 12-byte GCM nonce. Encode
   `salt || nonce || encrypted plaintext || 16-byte tag` as base64url.
   Release no binding or bytes on failure. Check the device direction,
   binding format and payload rules again after authentication.

## Synthetic vectors

The vectors use fixed inputs solely for interoperability tests. A private
input written as `01 × 32` is 32 copies of byte 0x01 before X25519 clamping.
Device `a` uses `01 × 32` (master) and `02 × 32` (server). Device `b`
uses `03 × 32` and `04 × 32`. The four public strings in that order are

```text
nodekey:a4e09292b651c278b9772c569f5fa9bb13d906b46ab68c9df9dc2b4409f8a209
nodekey:ce8d3ad1ccb633ec7b70c17814a5c76ecd029685050d344745ba05870e587d59
nodekey:5dfedd3b6bd47f6fa28ee15d969d5bb0ea53774d488bdaf9df1c6e0124b3ef22
nodekey:ac01b2209e86354fb853237b5de0f4fab13c7fcbf433a61c019369617fecf10b
```

Use `tailnetId="tn"`, `spaceId="org"`, `revision="r1"` and
`tailnetRevision=1` with the following binding for both operations.

```json
{"senderUid":"u.a","recipientUid":"u.b","senderDeviceId":"a","recipientDeviceId":"b","messageId":"m","conversationId":"c","digest":"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}
```

Body from `a` to `b` uses payload `"YWJj"` (bytes `61 62 63`),
salt `05 × 32`, nonce `06 × 12` and yields

```text
BQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUGBgYGBgYGBgYGBgbEWKSDDasWHqK6nYkiCjJzSmy1UdG4T0tR63foBxhdCsVV713ASQyhOmFhA3S8PiplmJZBUIAZKC9YjRYg9Wj5eRotU8ut1F4CdYMPJb3NJ5JsSfsrEs7TA8Ykqg7vX1yafA8RWZerp0G06hbnpjjia6kqgI5MdcOF
```

Receipt from `b` to `a` uses payload `""`, salt `07 × 32`,
nonce `08 × 12` and yields

```text
BwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcHBwcICAgICAgICAgICAi7OqajpApe8idzkGdARrdsbtzRezuJwp5MN1YDDqoqxPRUNBxLFTxmE6ZxGO7ZWcsaxs1pxy9Y2DuR77CK3WL9CMTgOFP-C7cuLa3wYNhzRffFiHVNfrJORO1boQykFPwbK66lGSSLzciQTyHVxn5dZCmY4Oa2
```

A `device-move` from `a` to `b` uses the same roster values, the binding

```json
{"senderUid":"u.a","recipientUid":"u.a","senderDeviceId":"a","recipientDeviceId":"b","messageId":"operation-1","conversationId":"operation-1","digest":"8c0cc17a04942cc4f8e0fe0b302606d3108860c126428ba2ceeb5f9ed41c2b05"}
```

the payload `09 × 32`, salt `0a × 32`, nonce `0b × 12` and yields

```text
CgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoLCwsLCwsLCwsLCwsNSKQkzojl8xJfjY4QEz75t1M-6xPPvqIoEoNg8fsW403KsoD0zsbpXz-BNYDrs899kwiBjNW7sq_iL37pE8VJ_DV5RfAjA4-X-Q6mhmLlJObUHeOBLGoj5Nu5NWOu-UEEaDdjKr6k_VYsZHNRoaP9bmX5_QXroMHLPKhBlkOTAh8kcrPMY0FcWNoz71mvMF2-o8yUEAHwvQ5JY4x-e2fP_SHJKcoTqetmag
```

From `sidecar/mobe-tailcat` run
`go test ./internal/keys ./internal/proto ./internal/engine -run '^TestDM' -count=1`
and `go test ./internal/serve -run '^TestApprovedDeviceRedemptionThroughServe$/^DM$' -count=1`.
The latter exercises two temporary devices on a local relay.
