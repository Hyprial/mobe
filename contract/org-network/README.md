# Organization network status contract

Membership records (`agents/<owner>/<agentId>.json`) and their admission rules
are in [`membership.md`](membership.md); the frozen shapes are
`contract/fixtures/org-membership/{records,admission}.json`.

Organization identity is the directory space UUID4, encoded as
`group-<spaceId>`. The replicated directory metadata field `orgName` is the
mutable display name and is never a path component or routing key.
`org.rename {spaceId, name}` is restricted to the current owner of that exact
active, bound directory and returns the committed `{spaceId, name}` only after
metadata readback. Creation, selection, invitations, membership, and deletion
continue to use the stable UUID identity after a rename.

## Registry rebuild

The replicated directory metadata field `accountDefault` is `true` for the
owner account's default organization and `false` for every other organization.
Creation writes it; older organizations get it from the registry. A missing
value means it was never recorded. It selects the registry type (`personal` or
`group`) and changes nothing else.

The registry is an index of the organization replicas. When the registry has no
row for an active organization, a device of the directory and ACL owner
registers it again with its original UUID. Devices of other members only
restore their own member row. This is checked at sign-in, once after the daemon
starts, and before a join address is published. Unfinished work is retried
after one hour, doubling to at most one day; a finished check runs again after
one day. Every check compares the active local seats with a fresh registry
listing, so a row lost again is restored without a daemon restart.

- A registered type wins over the field.
- Without the field, the default organization is inferred only when exactly one
  root organization uses the `same-account-auto` authority policy or still has
  the name the daemon gave it. Otherwise unmarked organizations are not
  registered and no new default organization is created; sign-in still succeeds.
  An owned organization whose replica cannot be read yet has the same effect.
- If another default organization is already registered, the original one stays
  unregistered until the other is deleted.
- A join that is committed locally succeeds when only the registry row is
  missing. Other registry failures are still reported.

## Root authority policy

New root organizations store `policy/authorities.json` in their bound ACL
space. The owner writes a JSON object with exactly two fields. The `policy`
is `same-account-auto` for the default template and `owner-grant` for the
ordinary template. The `authorities` list contains distinct device IDs and
starts with the creator device. Children inherit the root list.

Changing the template does not overwrite an existing document. Only the
root owner can reconfigure the policy, grant an active device authority,
remove a device from the list or transfer authority in one write. Removing
the last entry fails with `LAST_AUTHORITY_REFUSED`. Concurrent changes
reapply the selected additions and removals against the latest local
document version. Membership and OrgFS access rights remain unchanged.

## Cell documents

The directory space holds the organization's cell and its members' agent cells:

| Path | Who may write, remove or move documents there |
|---|---|
| `cells/org/<c.id>.json` | the space owner |
| `cells/agent/<owner>/<c.id>.json` | the user `<owner>`, the user name without `user:` |
| `cells/agent/<c.id>.json` | any member; only older releases write here |

Any other local writer gets `protected-path`. Any member may create `cells`,
`cells/agent` and `cells/org`; nobody may move, rename or remove them, except
that the space owner may remove an empty one while another directory has the
same path. Arriving updates are not refused by these rules, because a release
without them may still send them. Readers use a document only when every
author is the writer in the table.

The writer's device puts its own copy back when the document is missing or has
another author, waiting longer each time up to 10 minutes. It leaves an
undecodable document that only the writer wrote unchanged.

Two devices may each create the same path before they sync, which leaves two
nodes with one path. Devices therefore read and write cell documents by node
id. Of two documents they all use the one with the highest revision, then the
latest update time, content and node id, and the writer removes the other. Of
two directories they all put first the one the path's writer wrote last, then
the smallest node id. Writers move their documents there. The path owner
removes empty spares of `cells/agent/<owner>`, and the space owner those of the
shared directories. A spare that still holds something is kept.

An agent cell at the older path is merged when `<owner>` alone wrote it and the
cell belongs to this device's user, and removed once the current document is
written. Any other document there is left unchanged.

A device that the Tailnet lists as the organization's only authority does not
adopt a differing org cell: it writes its own copy at a higher revision. A
sub-organization follows its root's Tailnet. With several authority devices, on
a device that is not an authority, or without a Tailnet, the owner's devices
adopt each other's copies. While the authority status cannot be read, a
differing copy is neither adopted nor overwritten.

For a retired org cell the owner's device first looks for evidence. It adopts a copy
marked `retired` only when `directory/org.json`, written by the owner alone,
says `deleted`. If the marker keeps another state for 10 minutes it writes its
copy at a higher revision; if the marker cannot be read it waits. Document
authors identify a user, not a device, and are not proof of who sent an update.

## Network status

`org.network` is a best-effort view with three independent panes:

- `directory`, sourced from the local OrgFS projection;
- `mappedPeers`, sourced from the local forwarding-sidecar projection; and
- `sidecar`, sourced from the same forwarding projection.

`directory` contains every valid device recorded in the local OrgFS directory.
Forwarding presence never filters these rows. Each device has a separate
`presence` field; it is `"unknown"` when no independent local presence projection
is available. A valid directory device row includes `clientPublicByServer`, an
object mapping canonical `nodekey:` server public keys to the device's
HKDF-derived client public key for that server. The map is bounded to 1024 entries;
keys and values must be non-empty `nodekey:` strings, with no duplicate derived
value, and no derived value may equal the row's master `clientPublic`. Missing,
invalid, duplicate or cross-role-aliased maps make the entire row invalid.
`clientPublic` remains the master public identifier for directory identity only
and is never an inbound admission key. Directory maps are publication data,
not admission or HTTP attribution authority. With stdio v7 the sidecar roster
supplies the derived-key-to-owner mapping; absent, ambiguous, master or
foreign-server keys fail closed. Service grant admission follows the same rule:
the exposing daemon takes a recipient's admission key from its own sidecar
roster (`membership-status`), never from this directory map, which the
publishing path leaves empty (see
[contract/service-grants](../service-grants/README.md)). The `self` pane still exposes the local public
`serverPublic`. Directory outages do not change sidecar membership.

UUID addressing adds `deviceUid` as an output field only; no routing key
changes. The `self` pane always carries `deviceUid`: the local device's
immutable uid (32 lowercase hex digits of a UUID4), or `null` before the
device identity is provisioned. Directory rows may carry an optional
`deviceUid` of the same shape; readers accept rows with or without it, and a
directory row view shows it when the row has one. A device publishes
`deviceUid` in its own directory row only once id-form agent minting is
switched on, because readers that predate the field reject a row with an
unknown key. The local `device.json` wire record is unchanged.
An explicit `"deviceUid": null` in a directory row is rejected; writers omit
the key instead.

Flip hazard: turning id-form minting on is therefore also a change to the
peer-visible directory schema. On the next `publish_self` every device
republishes its own row with `deviceUid` (turning the switch off again
republishes it without the key). A peer still running a build that predates
the field rejects such a row and drops that device from its directory view
until it upgrades. Whoever flips the switch has to plan for this mixed-version
window; the rollout order is not decided here.

Not applied (explicit N/A): the forwarding membership roster observation
(`public_observation` in `daemon/impl/forwarding/membership/projection.py`)
gains no `deviceUid`. It copies tailnet-level rows only (`tailnetId`, `role`,
`revision`, `authorityDeviceId`, readiness, lease and counts), never one row
per device, and the Go sidecar's membership status carries no device uid.
`authorityDeviceId` is a sidecar routing key, which UUID addressing leaves
unchanged. The observation's only reader is the forwarding readiness
projection. Adding a uid would need a sidecar change or a join with the
OrgFS directory; that is not decided here.

Protected device rows remain backward compatible with the legacy required
shape. New writers can additionally publish `machineFingerprint` (64 lowercase
hex digits) and `firstPublishedAt` (an ISO-8601 UTC timestamp); readers accept
rows where either field is absent. The fingerprint is derived from machine
identity, never from Tailcat key material. Directory identity conflicts remain
reportable metadata problems, but cannot mutate the sidecar roster or select
candidate addresses. Bootstrap-peer admission/dial exceptions are removed.
The one-time offline migration and subsequent sidecar membership commits check
identity/address consistency. Do not use Directory conflict repair as an
implicit authority transfer or key reissue.

A directory row may additionally carry a device's encryption key as the
paired keys `encryptionKeyId` and `encryptionPublicKey`: either both are
present or neither. The key is an X25519 key of the `user` kind, the one
kind that can open a sealed credential on the device. `encryptionPublicKey`
is the 32 raw bytes of the public key as standard base64, the encoding the
local key store already uses, and `encryptionKeyId` is `x25519:` followed by
the first 32 lowercase hex digits of the SHA-256 of those bytes. A reader
refuses a row where only one key is present, where either is malformed, where
the id is not the digest of the public key, or where the public key is a
low-order point; such a row is invalid as a whole. The key set of a row stays
closed: `encryptionKeyPrivate` or any other unknown key is rejected. A service
grant credential is sealed to this public key and bound to this
`encryptionKeyId` ([contract/service-grants](../service-grants/README.md)); a
row without the pair can be granted access but cannot receive a credential.

A device publishes the pair once it holds a committed account and a device
record that belongs to that account (settings `owner`, `identityIssuer` and
`userId`, and the record's `deviceUid`). A device without them publishes a
row without the pair, which stays valid, and its publish does not fail. When
the local key store is temporarily unreadable (such as a busy store lock or
transient I/O error), publication retains any pair already present on this
device's current directory row instead of overwriting it without keys; only
an explicit absence of prerequisites clears the pair. Serving start and
relogin ensure the key on disk under the home identity transaction lock, and
periodic `publish_self` caches the resolved public pair in memory by
`(userId, deviceUid)` (invalidating when either changes) and reads at most
once across all orgs per pass, with a short lock timeout on a cache miss. The
pair carries no switch of its own: an upgraded daemon that has the
prerequisites publishes the pair on its next `publish_self`. Whether the key
was made by serving start or by a cache-miss publish does not matter: both
read the same local key store and get the same key.

Mixed-version window. A directory reader on a build that predates the two
keys refuses a row that carries them. Measured on a real OrgFS store: an
upgraded build wrote two rows, one with the pair and one without, and the
reader of the build before this change kept only the row without the pair,
logged `directory device record has unknown keys: ['encryptionKeyId',
'encryptionPublicKey']` and reported the other row as an
`invalid-device-record` data problem; the reader of the upgraded build kept
both and reported no problem. The rows were written through the directory
store, not by `publish_self`, and no two daemon builds talked to each other
over a network. A daemon on the older build therefore leaves that device out
of its directory view until it upgrades, while its other rows are not
affected. On rollback, once an older daemon runs its next `publish_self`, it
overwrites its own row with an older-format row without the pair and becomes
visible again, whereas any device still running the newer build or offline
with a row carrying the pair continues to be dropped as
`invalid-device-record` by older builds. Because no switch delays the pair,
every device of an org has to be upgraded together, before the first upgraded
device republishes its row. The migration steps are in
`docs/guides/migration-device-encryption-key.md`.

A daemon on a build that publishes the pair but does not know it in its
`org.network` result schema is not a supported state: the result is checked
against a closed schema at request time, and such an answer fails as a
whole. The schema and the publication change ship together.

The response keeps the existing pane values and adds `paneStatus`, keyed by
`directory`, `mappedPeers`, and `sidecar`. Each status is one of:

```json
{"available": true}
```

or:

```json
{"available": false, "reason": "timeout|capacity|not-configured|error"}
```

An `error` status can also include the local exception class as `errorType`.
A failed or expired pane has its existing value represented as empty or null;
it does not fail the other panes or the `org.network` request. Pane reads use
independent one-second local deadlines and never initiate a sidecar refresh,
mesh query, organization join, or OrgFS synchronization.

The aggregate view also carries `unavailableOrgs` and `dataProblems`:

- `unavailableOrgs[].reason` is `creating`, `partial`, or `policy-denied`;
  `missing-acl-binding` is only an `org repair` candidate reason.
- each `dataProblems` object always has `{org, path, reason}`. Lifecycle
  marker problems use `path: directory/org.json`; their complete reason set is
  `invalid-json`, `invalid-object`, `missing-state`, `invalid-state`, and
  `unknown-state`. Only `unknown-state` adds `value`. Device-row problems use
  `reason: invalid-device-record` or `content-pending` and add `owner`,
  `deviceId`, and the observed content `version` when available. The same
  device problems also appear under that org's `directoryPending.dataProblems`.
  Invalid rows are isolated from valid devices and retried with bounded
  exponential backoff; a changed content version bypasses quarantine. The
  machine-readable reason sets are pinned in `data-problem-reasons.json`.
- a missing marker has no data problem and uses the legacy binding
  classification (`legacy-active` when `space_meta.aclSpaceId` is bound,
  otherwise `partial`). An unparseable marker reports `invalid-json`; a parsed
  non-object reports `invalid-object`; an object with an absent or null `state`
  reports `missing-state`; and an empty or non-string `state` reports
  `invalid-state`. Those malformed markers retain the legacy classification
  for status compatibility. An unknown non-empty string state reports
  `unknown-state` and is `partial`; explicit `creating`/`partial` fail closed;
  explicit `deleted` keeps the dev behaviour.

## Organization deletion

A confirmed `org.delete` persists close markers for the organization's open
public and invitation mailboxes before recording `phase: "complete"` and
removing the registry entry. The mailbox worker closes the marked mailboxes in
later poll rounds and resumes pending closes after daemon restart. The result
includes `mailboxClosePending: true` while a close is pending. If a marker
cannot be written, the request returns `ORG_NETWORK_ERROR` and repeating the
same confirmation resumes deletion. Repeating a completed confirmation returns
the same deletion receipt with the current mailbox cleanup status.

## Leave requests

A member leaving an org (`org.leave`, CLI `mobe org leave`) runs in
`orgfs -> zenoh -> tailnet` order on the leaving device. The preview
(`phase: pending-confirmation`) carries `tailnetUnchanged`, the org's
Tailnet authority as `authorityDeviceId`, an `operationId` and `deviceIds`.
`tailnetUnchanged` reflects whether local network teardown will happen: it is
`false` when leaving a root org whose Tailnet is not referenced by any other
joined org on this device, and `true` for a sub-org or a
root org whose Tailnet is still referenced by another joined org on this
device. For a root org `deviceIds` lists this node's active device in the
org's Tailnet; it is `[]` when there is none and for a sub-org. A confirmation
must repeat the previewed `operationId` and `deviceIds`; anything else, or a
preview whose binding has changed since, is refused with
`REMOVAL_CONFIRMATION_STALE`.

A confirmed leave executes four idempotent steps outside the org cell actor
turn, using the existing `orgfs-pending` journal for resume:

1. Write a self-authored leave request at `directory/leaves/<user>.json`
   carrying `org`, `user`, `deviceId`, `requestedAt`, `memberAddedAt` (copied
   verbatim from `addedAt` of the requester's current directory member row) and
   `operationId`, then publish that update once to currently connected OrgFS
   peers without waiting for an authority ACK, outbox, retries or durable queue.
2. Discard this node's local replicas of the org's directory and ACL spaces and
   record the org in `leftOrgs`.
3. When this is an owned root org with no other joined org on this device
   referencing its Tailnet, remove the departed Tailnet's candidates from the
   Zenoh connect set and force the shared Zenoh session to rebuild with only
   remaining eligible endpoints (or an empty connect set when none remain,
   keeping local services running). Ordinary reconcile on pure shrink retains
   its no-rebuild behaviour.
4. Call local `tailnet-forget` with `left: true` and clear local redemption
   state. A missing sidecar membership (`MEMBERSHIP_NOT_INITIALIZED`) is
   treated as already completed so interrupted confirmations resume cleanly.

If any step after recording `orgfs-pending` is interrupted, repeating the exact
confirmation resumes from the first unfinished step, and the OrgFS runtime
resumes replica cleanup on start. A node that is the org's Tailnet authority,
live or pinned, is refused with `LAST_AUTHORITY_REFUSED` ("Transfer the pinned
Tailnet authority before leaving."). The organization owner is refused with the
same code and must delete or transfer the org first. Leaving a deleted org or
closed Tailnet preserves the existing `org-deleted` local cleanup path using
`orgDeleted: true`.

Residual offline case (KP-373, accepted by design): if no peer is connected
when step 1 publishes the leave request, step 2 discards the local replica and
steps 3-4 still disconnect this device locally, while the authority does not
receive the record and retains the device as `active` until an owner or admin
runs `org.remove`.

An owner or admin can also remove seats directly with a whole-member
`org.remove`. An empty-target whole-member preview binds the current directory
and ACL space IDs and the target's seat in each space, including an absent seat
and the `addedAt` of a present seat. A changed seat or an older unbound preview
requires a new preview and confirmation. A completed whole-member receipt can
be reused with no device targets only while the member is absent from both
spaces. An operator's unconfirmed `org.remove` preview for a member whose
admitted leave record the authority sweep completes is replaced by the
`self-leave` removal; confirming the old preview then fails with
`REMOVAL_CONFIRMATION_STALE` (previewing again returns the completed receipt,
showing the member is already gone). After `REVISION_CONFLICT`, an operator
removal returns a new preview (`revision-confirmation`) and requires a new
confirmation with no automatic retry, whereas a `self-leave` removal advances
on the next sweep through the same revision refresh, revoking only original
targets still active and stopping on a changed target identity or a
replacement incarnation.

For selected-device removal through the owner Org Cell actor, the journal
records Tailnet completion before updating the stored Cell device proofs. If
that write is interrupted, the original confirmation or a retry with the same
device selection resumes the Cell update. It matches only the revoked key
pairs and leaves both OrgFS seats in place. The pinned authority and both seat
generations must still match. An active reuse of a selected device ID or its
keys makes the original confirmation stale. The recovery step is available for
removals whose journal captured the seat generations and the Cell checkpoint.

The self-authored leave record at `directory/leaves/<user>.json` is a protected
document whose path user is the requester:

```json
{
  "org": "group-acme",
  "user": "bob@example",
  "deviceId": "node-b",
  "requestedAt": "2026-10-03T12:00:00+00:00",
  "memberAddedAt": "2026-10-01T08:30:00.123456Z",
  "operationId": "00000000000000000000000000000001"
}
```

`memberAddedAt` is copied verbatim from `addedAt` of the requester's current
member row in the org's directory space at the moment the departure is bound.
The writer omits it only when that row could not be read; such a request is
never fulfilled.

The owner/admin sweep (`process_leave_requests`) admits a leave request only
when:

- the filename names a valid user;
- the document's authors are exactly that user; and
- `memberAddedAt` is a non-empty string equal to `addedAt` of that user's
  current member row.

A missing, non-string or empty `memberAddedAt`, an absent member row, or any
other value counts as stale: the request is skipped with the
`org.leaves.stale` log event and left in place. This keeps a request filed in
an earlier membership period from removing the user after they are removed
and invited again (a re-invite writes a new `addedAt`). The field is
self-reported like the rest of the record; it guards against stale requests,
not against a forging node. Requests written before this field existed are
therefore never fulfilled automatically.

On the authority device, the owner/admin sweep completes an admitted root-org
leave record directly through the existing `RemovalJournal` in
`orgfs -> zenoh -> tailnet` order with reason `self-leave`: the document itself
is the confirmation, so OrgFS removes the member's directory and ACL rows and
removes the leave record from view, the Zenoh marker is recorded, and
`member-revoke` revokes the leaver's active devices. If the authority was
offline when the member left, the leave record stays in OrgFS and is completed
at the first sweep after the authority comes online. If a sweep is interrupted
after the OrgFS step, the next sweep resumes and finishes the revoke from the
persisted `RemovalJournal` entry without a new queue or timer. Leftover
unconfirmed `pending-confirmation` previews do not deadlock completion, and
`SELF_REVOKE_REFUSED` / `LAST_AUTHORITY_REFUSED` remain enforced so the
authority never revokes its own device through a leave sweep. Admitted sub-org
leave records stay upper-only (`tailnetUnchanged: true`, no `member-revoke`).

## Account authority bootstrap

A creator session whose effective policy is `same-account-auto` can initialize
the local root authority before any replica is available. The daemon records
the pending addition for the current login, opens a local mailbox and publishes
the existing four-field v2 locator through the creator's
`POST /api/auth/mobe/org-registry/orgs/:orgId/join-address`. The last published
locator routes new requests. The device of a replaced mailbox answers what that
mailbox still holds while the device is online and an authority; otherwise the
request must be submitted to the latest address. Lease renewal has no registry dependency.

The built-in registry and mailbox clients share refresh work for one home
and bound login generation. While a cached access token is still usable, the
first request in its final half (at most 90 seconds before cache expiry)
starts one early exchange. The caller may use the existing token only until
the original cache deadline. Inactive sessions start no timers. A caller
that must wait still observes its own deadline. An exchange has a separate
30-second budget and never submits an abandoned operation. A definitive
`invalid_grant` requires a new login. An uncertain exchange retains the
existing no-replay protection.

The authority worker records `org.request.worker_poll_failed` with a local
`incident` number, `operation`, bounded `code`, `step`, `reason`,
`elapsedMs` and `reloginRequired`. This includes scheduled list failures
previously logged as `org.request.list_failed`. Space and organization
identifiers are omitted. During an incident, a change to `not-due` or
`no-target` produces `org.request.worker_poll_skipped` once per transition.
The next successful execution for that operation in the same space and
login produces one `org.request.worker_poll_recovered` with
`outcome=executed`. Both records include the incident, operation, outcome
and elapsed milliseconds. Only a real registry lookup can resolve a registry
incident. A successful lookup may return no address. An incident number is
local to the worker and has no meaning across restarts. Normal successful
polls are silent.

While awaiting synchronization, the mailbox accepts a replica offer from an
existing holder. A domain-specific 16-byte nonce distinguishes the offer
from a normal application. The sealed reply carries a connection descriptor
and an issuer-signed mailbox proof binding the owner account to that server
key. The holder checks its own root and policy before connecting. A successful
offer reports only the `connect-members` step. Completing synchronization,
publishing the local device and applying the original ACL policy are separate.
Without a replica the authority waits and cannot grant ordinary applications.

## Authority status and configuration

`org.list` keeps the nullable `authorityDevice` flag and includes an optional
`authority` object when the root policy is known. `org.network.authorities`
maps organization keys to the same view. Each view contains `policy`,
`authorities`, `eligibleDevices`, `localRole`, `leaseRemainingSeconds` and
`syncState`. A missing view means unknown. A new authority without a local
replica reports `waiting-for-sync` and is not yet an active selection.
Use `mobe org address group-<spaceId>` to share its current address with an
existing member. The holder can offer its replica with `mobe org request -`
and the shared address on stdin. Verify readiness on both sides.

`org.authority.configure` accepts `org` plus a policy or device change. It
returns the resulting `org`, `policy` and `authorities`. Re-read after a
timeout. The local operator must be the root owner. The equivalent CLI is
`mobe org authority <selector> [--policy same-account-auto|owner-grant]
[--add <device-id>] [--remove <device-id>]`. Supply both device options
for a transfer. Revoke authority before removing a device from membership.
