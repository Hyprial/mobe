# Fixed-authority DM roster

`dm-roster` is a read-only [stdio v8](README.md) operation. Its only peer
operation is the corresponding Tailcat control v2 read. It creates no durable
receipt or grant. It leaves the local OrgFS admission policy unchanged.

## Request and result

The caller supplies the exact root network and organization directory space.

```json
{"v":8,"op":"dm-roster","requestId":"lookup","params":{"tailnetId":"root","spaceId":"child"}}
```

The optional parameter `signingKeys` accepts only `true` and adds the two
fields under [Signing keys](#signing-keys). Without it the result is byte for
byte what it was before that parameter existed.

The usual `membership-result` echoes `op` and `requestId`. Its `data` has
exactly the following fields.

| Field | Meaning |
| --- | --- |
| `tailnetId`, `spaceId` | The requested root and directory. A root directory uses the same ID for both. |
| `authorityDeviceId` | Device ID of the fixed authority for this network. |
| `tailnetRevision` | Current membership revision, an integer from 1 through 9007199254740991. |
| `scopeRevision` | Opaque SHA-256 fingerprint of the directory and ACL revisions and invitation generations for the requested chain. |
| `revision` | Opaque SHA-256 fingerprint of this entire publication. |
| `members` | Active devices ordered by `deviceId`, including the authority and the requesting device. |

Each row has exactly these fields.

| Field | Meaning |
| --- | --- |
| `uid` | Stable `u.<sub>` from the verified account binding. |
| `deviceId` | Tailcat membership device ID, the node ID used by `up`. |
| `owner` | Display label. It cannot supply a UID or select a recipient. |
| `masterPublic`, `serverPublic` | The two current public node keys. |
| `addedAt`, `aclAddedAt` | Original nonempty timestamp strings of the committed directory and ACL rows. |
| `state`, `revision` | Literal `active` and the exact publication revision. |

A directory seat is identified by `(spaceId, addedAt)` only if exactly one
current directory row matches. Several devices may share that seat and UID.
One seat with different UIDs or one UID with different seats is rejected.
Route by UID and admitted device only. Never fall back to a username, an
external push target, or another space on the same network.

The publication hash is lowercase hexadecimal SHA-256 over compact Go JSON
of the result in the field order above, with the top-level and all row
`revision` values set to empty strings. For hashing, each row is serialized
in the order `deviceId`, `owner`, `masterPublic`, `serverPublic`, `uid`,
`addedAt`, `aclAddedAt`, `revision`, `state`. Request IDs, requester identity
and transport addresses are absent. Two readers of the same committed view
obtain the same revision. The digest binds a snapshot. Trust comes from
the authenticated connection to the pinned authority.

## Signing keys

With `"signingKeys": true` two fields follow `members`.

| Field | Meaning |
| --- | --- |
| `signingRevision` | Lowercase hexadecimal SHA-256 over the compact Go JSON of `[tailnetId, spaceId, signingKeys]`. |
| `signingKeys` | One `{deviceId, deviceUid, publicKey}` for each listed device that has submitted a key, ordered by `deviceId`. An empty list is `[]`. |

The two fields come together: both absent, or both present and valid. A `null`
list or an empty `signingRevision` is refused.

The `revision` value and its calculation do not change, so readers with and
without the parameter share one revision. `signingRevision` tells a reader
whether a key changed during one exchange. A device without an entry has not
submitted a key as its current member row (same owner and node keys); that is
not an error. The authority adds the keys itself: the
`dm-roster-read` callback and its reply are the same in both forms.
[设备签名公钥](README.md#设备签名公钥) describes how keys are submitted and stored.

An authority from before this parameter refuses the request with `BAD_REQUEST`.
The local sidecar checked the request before sending it, so when the authority
itself sent that code it returns `PEER_UPGRADE_REQUIRED` and answers the same way, without asking again, for 60
successful roster refreshes (about one hour). Reads without the parameter
continue to work. An authority that has the parameter answers a remote read with
`signingKeys` with `AUTHORITY_UNREACHABLE` where the check of the resulting
proof would have given `BAD_REQUEST`. All other codes stay as they are, and so
do local reads and reads without the parameter.

## A newer revision at the authority

A member can only verify a roster against its own copy of the same tailnet
revision. When the authority answers with a newer one, the local sidecar loads
that roster at once and then checks the same answer again. It does not send a
second read. Readers that meet the same revision share one load. If the roster
does not arrive within five seconds, or the loaded one is newer than the
answer, the read fails with `ROSTER_ROLLBACK`, as before. The read and the wait
share the 30-second limit of one read. An older revision from the authority is
refused without a load.

## Publication

1. The authority checks the registered sender, both public keys and the
   actual transport peer against the active client key derived for its own
   server. Local reads use its own fixed device. Only the authority can
   publish. A remote reader needs a live redemption for its device in the
   root and the requested space. Whether an account is known for it is the
   provider's answer: a device missing from the returned seats gets
   `MEMBER_UNKNOWN`.
2. The private `dm-roster-read` event carries v8, a unique `requestId` and
   `data` with `tailnetId`, `spaceId`, `requesterDeviceId` and `query`.
   The query contains the authority's public device identity,
   `tailnetRevision` and `grants`. Each grant pairs a redeemed
   `invite-decisions` row with its `existingMember` flag. Only current
   key matches are candidates. A row without `boundSubject` is a device
   that was admitted without an account. No invitation token, address,
   credential or private key is included.
3. The local provider checks the pinned home account, issuer, device record,
   authority cell and active organization chain. It reads committed state
   only. It makes no sidecar request and creates no seat. Each device must
   prove the same UID through every ancestor. For an ordinary seat the
   stored issuance, exact generation, peer, device and completed v2
   redemption must match both current membership rows. An additional device
   needs an exact existing-seat grant and current proof of that seat, or the
   founder's own proven seat. The completed redemption on record at the
   authority proves the seat also after the device that redeemed it was
   removed. A record that cannot be read proves nothing and refuses only the
   devices that need it; one that names a seat but is damaged refuses that
   seat even beside a sound record. A pending or withdrawn grant cannot establish
   membership. A grant without a subject counts only when the authority
   has the account of that device on record for the same completed
   redemption and both current membership rows; it never counts beside a
   bound grant of the same device and space. Active directory access requires write permission and the
   bound ACL requires read or write permission. Both rows must have been
   added by the authority.
4. The private v8 `dm-roster-description` reply echoes the callback ID and
   returns `description` containing `scopeRevision` and `seats`. Each seat
   has only `deviceId`, `uid`, `addedAt` and `aclAddedAt`, and
   `accountVerified: true` when the provider took the account from its own
   record because the grants carry none. The sidecar refuses a device without
   a bound grant in the root and the requested space unless its seat has that
   mark; a missing, false or malformed mark never admits it. The mark does not
   override a bound grant and is not part of the published roster. An unavailable or
   inconsistent read returns null. The provider rereads the committed
   evidence before replying. The sidecar rechecks the sender, active
   membership and invitation decisions after the callback and supplies the
   keys itself. Only the final result crosses the peer connection.

## Verification and failure

On every use the reader checks correlation, the pin, open and ready
membership, lease, numeric revision, both keys and active state of every
device. It verifies its own pinned home account and device and matches the
current directory and ACL seats. A child read cannot authorize access to
a sibling. A revoked device, replaced seat, mismatched pin, stale revision,
unsupported peer or unavailable proof cannot authorize a message. Reads
use the existing `error` envelope and never return a cached result on error.

On the local member, check access both before the exchange and before
returning any data. A matching active device without a current lease reports
`MEMBERSHIP_LEASE_EXPIRED`. An unreachable authority reports
`AUTHORITY_UNREACHABLE`. Neither permits use of the stored roster. Closed,
suspended, revoked or mismatched devices remain denied even if the lease
has also expired. An explicit refusal from the authority is never retried.

When the periodic membership refresh gets no answer, the member tries it again
after 2, 4 and 8 seconds and then returns to the regular interval. Until those
tries are used up, a member whose lease is still current is not refused in
advance: a `dm-roster` request still makes its live read and reports that read's
failure. The lease is not extended. A regular refresh that fails in this time
counts as one of the tries. An `AUTHORITY_UNREACHABLE` that the authority itself
sends is a refusal and ends them.

The stdio budget is 35 seconds with a 30-second control deadline. Frames
retain the 1 MiB limit. An oversized proof or result fails as a whole.
The daemon must obtain fresh evidence before sending, opening, retrying
or accepting a receipt. The separate local `dm-seal` and `dm-open`
operations use the same v8 result envelope and a 10-second cap per call.
