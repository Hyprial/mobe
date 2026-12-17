# Fixed-authority DM roster

`dm-roster` is a read-only [stdio v8](README.md) operation. Its only peer
operation is the corresponding Tailcat control v2 read. It creates no durable
receipt or grant. The [admission description](../tailcat-admission/README.md)
and its digest are unchanged.

## Request and result

The caller supplies the exact root network and organization directory space.

```json
{"v":8,"op":"dm-roster","requestId":"lookup","params":{"tailnetId":"root","spaceId":"child"}}
```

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

## Publication

1. The authority checks the registered sender, both public keys and the
   actual transport peer against the active client key derived for its own
   server. Local reads use its own fixed device. Only the authority can
   publish. A remote reader needs a live bound redemption for its device
   in the root and the requested space.
2. The private `dm-roster-read` event carries v8, a unique `requestId` and
   `data` with `tailnetId`, `spaceId`, `requesterDeviceId` and `query`.
   The query contains the authority's public device identity,
   `tailnetRevision` and `grants`. Each grant pairs a redeemed
   `invite-decisions` row with its `existingMember` flag. Only bound,
   current key matches are candidates. No invitation token, address,
   credential or private key is included.
3. The local provider checks the pinned home account, issuer, device record,
   authority cell and active organization chain. It reads committed state
   only. It makes no sidecar request and creates no seat. Each device must
   prove the same UID through every ancestor. For an ordinary seat the
   stored issuance, exact generation, peer, device and completed v2
   redemption must match both current membership rows. An additional device
   needs an exact existing-seat grant and current proof of that seat, or the
   founder's own proven seat. A pending or withdrawn grant cannot establish
   membership. Active directory access requires write permission and the
   bound ACL requires read or write permission. Both rows must have been
   added by the authority.
4. The private v8 `dm-roster-description` reply echoes the callback ID and
   returns `description` containing `scopeRevision` and `seats`. Each seat
   has only `deviceId`, `uid`, `addedAt` and `aclAddedAt`. An unavailable or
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

The stdio budget is 35 seconds with a 30-second control deadline. Frames
retain the 1 MiB limit. An oversized proof or result fails as a whole.
The daemon must obtain fresh evidence before sending, opening, retrying
or accepting a receipt. The separate local `dm-seal` and `dm-open`
operations use the same v8 result envelope and a 10-second cap per call.
