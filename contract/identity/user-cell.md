# User Cell document

A User Cell uses the existing `mobe-cell/v1` envelope with `kind: "user"`.
The current single-issuer design derives `uid = "u." + sub` from the committed
home binding. The binding is `{"type":"subject","value":uid}`, the authority is
`"user:" + uid`, and the document ID must equal `subject_cell_id("user", uid)`.
Changing the display name preserves that ID.

The scope is `{"kind":"owner","org":null}` and permissions is an empty object.
Each member has exactly a device ID in `ref` and `"device"` in `role`.
The initial member list can be empty. Duplicate device references are invalid.
The `params` map contains the canonical public `user.issuer` string.
The codec checks the exact envelope, binding, scope, member and parameter
fields before constructing a Cell. The existing Cell limits on size,
revision, timestamp and JSON values apply.

A profile name update commits the local cache before asynchronous OrgFS
replication. A local cache failure returns `DAEMON_UNAVAILABLE`, and the
profile request has no caller-observed OrgFS commit outcome.

A reader recomputes the Cell ID and matches both issuer and subject to its
committed identity. The serving subject, issuer and OrgFS writer must also
match the pinned home account. Missing or inconsistent binding facts prevent
User Cell admission. The document must come from the expected path in that
writer's owner-home. The trusted authority-to-writer binding must resolve
to the local OrgFS writer, and every observed document author must equal
that writer. At least one author is required. The same identity check applies
when creating a local intent or restoring it from cache.

The [zero-member document](../../tests/daemon/cells/user/fixtures/zero-member.json)
and [admission cases](../../tests/daemon/cells/user/fixtures/cases.json) are
executable examples. Login orchestration, device registration and delivery
configuration are tracked in implementation plan #147.

## Device membership records

UC06 stores one signed record per `(uid, deviceUid)` with the exact fields
`authority`, `issuer`, `device`, `generation`, `state`, `keyId`, `publicKey`,
`purpose` and `signature`. `purpose` is the fixed value
`mobe-user-device-membership-v1` and is included in the domain-separated
signature input. A record is accepted only for the bound authority and issuer,
an active device id, a positive generation, and the `active` or `revoked`
states. Private keys are never part of the record.

The UC06 registry merges verified records by device. A higher generation
replaces a lower one, a same-generation revocation wins, and a same-generation
public-key disagreement is a conflict with no active member. A later verified
generation repairs that conflict. This slice provides the merge core. The
onboarding and messaging callers that persist or project the registry are
tracked by the later User Cell slices.

## Switching the receiving device (UC08)

An owner selects one registered active receiving device and a resolvable delivery
target. A switch names the expected configuration revision. The old device
stops accepting new pushes before the new device takes over. An outstanding
push whose outcome is unknown is reconciled against its original operation
and device. A switch stays pending while that outcome cannot be established.
Local UID inbox enqueue remains available throughout the handoff.

The optional `user.delivery` value contains `device`, positive integer `epoch`,
and the two local configuration names `adapter` and `route`. The recipient
must be an active device member. The daemon resolves the named route on the
receiving device. A zero-member User Cell has no delivery configuration.

The first selection uses a revision of the admitted owner roster. The
selected device checks its route and signs the choice. Each registered
device can durably approve one first choice. A majority of the same roster,
including the selected device, prevents two competing first choices from
both being installed. A vote pins the device and route. After a concurrent
Cell update, the device can sign the same choice against the new revision
and roster. Each signature covers that exact revision and roster. The Cell
revision check commits the selection before the journal admits any work.
The journal can reconstruct the initial admission fence from the committed
selection after a restart. Public receiver vote and selection requests commit
their local journal or cell-cache state synchronously, while OrgFS replication
runs asynchronously. They return ordinary availability errors and do not expose
an unknown OrgFS commit outcome. Subsequent transfers need the current receiver and
the new receiver. The destination signs its readiness for the proposed
revision and target. The old device durably fences admission and signs its
settled operation receipts for that successor. An unresolved native outcome
keeps the fence in place. The destination verifies the proof, updates the
Cell with its expected revision and installs the receipts before accepting
work. Replaying the same handoff restores an interrupted installation.
Receipt snapshots travel between the owner's devices outside the Cell document.
The User Cell owns the vote, admission fence, operation identity and receipt
transitions. It applies each transition in one row-store transaction. The
SQLite adapter stores and retrieves rows without making handoff decisions.

A paired home's epoch-one receiver must match the designated initial device,
its original public key and its installed local journal. Later epochs carry
a signed path from that initial key. Alongside the original UC08 receipts and
proof, a paired release supplies `origin` with the pairing `fingerprint`, the
ready device's `successorKeyId`, the `previous` signed transitions and the
source's `proof`. The additional proof uses the purpose
`mobe-user-delivery-paired-handoff-v1`. It covers the original transfer header,
the fingerprint, the successor key and the digest of the preceding signed
transition (the fingerprint for the first transition). Each previous transition
contains its signed header, public membership event and proof. The destination
verifies the sequence of devices, keys, epochs and revisions, and saves it in
the same transaction as the receiver and original receipts. On restart the
daemon verifies that history before releasing a new external copy. Repeating
a fenced release requires the originally admitted successor key.

An older signed transfer directly from the pinned initial key can corroborate
an existing installation when the destination key matches its original local
journal and the initial roster. An installation with an unverifiable history
retains its selected policy and original receipts, and suspends new external
pushes.

The internal hop to the receiving device accepts requests from active
members of the recipient's User Cell. The forwarding daemon signs both
pushes and receipt queries with its local registered device key. The proof
covers the owner, issuer, Cell, action, destination and request. The receiver
checks the signature and current membership before consulting receipts or
pushing to the configured adapter. An external message origin is a separate
principal from the owner device forwarding its admitted message.

The sender records the operation and original device before the first push.
Retries query that device or a successor holding its transferred receipts.
The original receiver can confirm that a new operation was never admitted if
its journal has fenced the exact original selection and has no admission for
that operation. An admitted operation with a missing native result stays
unknown. A successor can attest only to receipts it holds. Each terminal
reply is signed for the authenticated request, including the original target. A gateway
without conclusive evidence of an earlier native post leaves that operation
pending. Public message producers switch to this internal path in UC11.

The sending device scopes its local signed-hop journal operations to the
bound issuer, subject and device. Retrying within that same scope can use the
settled original result across restarts. An older row without a scope can
identify the original destination for a receipt query. Its cached result
requires confirmation by that destination or the admitted successor holding
the transferred receipt. The sender never repeats the push to establish this
confirmation.

The same receiving journal can reserve a local platform copy under its own
operation key. A committed selection is necessary but not sufficient. Each
copy permit is bound to the serving login generation and local device key;
the active owner roster and named route must still match. Starting a replacement
invalidates the previous installation, even if reading the new roster fails.
A superseded installation cannot publish itself after a later one. A local
copy freezes the configured platform account and ordered chat destinations;
its caller checks admission before each post, including each attachment.
These are internal admission and receipt operations, not a second public
recipient or a way to register a device.

## Owner storage and replication

Reading owner storage never creates a space. Writers choose the lowest ID among
the owner's eligible homes. A home is named `mobe-home`, has the immutable
`mobe-owner-home` kind, and its sole active member is the space owner. The
local write path and incoming metadata admission enforce the same membership.
An interrupted initial create can adopt an untagged, private home.

The daemon commits the encoded Cell and its dirty flag together in SQLite.
Writing the local OrgFS document clears that flag. An independent receipt
identifies another admitted holder that supplied the same content vector
and whose metadata and tree cover the observed local version. The receipt is
bound to the exact encoded Cell and survives a restart. When a revision has
no such receipt, replication remains pending, including while the device is
offline. A later change starts a fresh confirmation. A receipt records a
past observation of that revision on the named holder.

## Login and restart

Both login completion modes commit the same zero-member User Cell after the
identity transaction has committed a trusted issuer, subject and login generation.
A device, organization, Agent or model connection is unnecessary. The daemon replays
the local commit on startup after an interruption, before starting the actor runtime.
In UC11, after restore, the daemon starts serving without creating a per-host user
Agent or scheduling a Routine for that Agent. Restore does not delete existing
agent records or erase old messages.
Recovery is fail-closed: an inconsistent pinned home binding or an unreadable,
incompatible or unwritable cache stops startup with `daemon.start.failed`. The
diagnostic code is `USER_CELL_AUTHORITY_UNBOUND` for a missing or inconsistent
binding, `USER_CELL_CACHE_UNREADABLE` for an unreadable cache, and
`USER_CELL_RECOVERY_FAILED` for another recovery failure. The daemon never ignores
the failure or replaces the existing cache. After the operator restores the matching
binding or repairs the cache, the next startup replays the commit and starts normally.
Reauthentication for the same issuer and subject preserves the existing Cell ID, revision and members, including
when the display name changes. Logout leaves the permanent account binding in
place. A retired login cannot create a cell or report its storage status.

For an authenticated, bound account, `onboarding.status` can include `userCell`
with `cellId`, `localRevision` and `replication`. The value `pending` means that
the daemon has committed the revision locally. The value `confirmed` requires
a stored receipt for that same document from another admitted holder. Device
readiness remains in `deviceReady`. When evidence for the current account is
unavailable, the response omits `userCell`. Reading status never creates a Cell
or contacts a peer.

## Inspecting an installed owner agent

The default CLI and GUI lists show ordinary Agents. On a pre-UC11 home,
`includeUserAgent: true` also reads the installed owner Agent. The inactivity
and missing-Routine filters omit that record. Before UC11 group replies can
resolve the retained owner's name or URI in the inclusive directory.

From UC11 the directory always omits that record, including for callers
that still send `includeUserAgent: true`. The CLI removes `--include-user-agent`.
Use `agent.get` with the recorded name or URI to read the original identity,
including its `userAgent` and `userActor` markers. The node's `ps` and
`mobe doctor` omit the creation status. Reading `targets` does not claim
a transport address.

## Messaging delivery identity

Messaging's internal User Cell recipient is the canonical `user:u.<sub>` URI
derived from the committed account subject. A local send registers that URI
with the daemon's local inbox and records the queue row, conversation and
per-target receipt without requiring a legacy per-host user Agent or an
external push target. The stable URI keeps the default conversation key when a
display name changes. UC10 prepares a Routine notification target from the
verified login and pinned account while existing `escalate_to` values still
drive delivery. The [public recipient contract](../daemon-request/README.md#owner-messaging-versions)
identifies the active release.

A local operator can consume the current bound UID's inbox when the serving
identity, committed login and pinned home account agree on the owner, issuer
and subject. A historical owner address reads its own rows and the currently
bound UID's rows at their original addresses. If the binding becomes
unavailable, that lookup reads only the historical address's rows. These
rules apply to inbox consumption, including acknowledgements and settling
hints. A supplied session reference is authenticated as its own session
before an operator identity can be resolved.

A named relay receipt query identifies the original sender and attempt. A
missing or uncorroborated receipt leaves the outcome unknown. Reconciliation
does not submit another external delivery to establish its outcome. An older
named ledger that omits the sender can suppress a duplicate of the original
operation at its receiver. The ledger entry alone cannot authenticate the
sender for a receipt query.

### UC11 public cutover

Public `message.send` delivery to the local bound UID
uses this same queue and receipt path. Repeating the operation with the same
idempotency key and targets returns the original receipt. A missing trusted
account binding does not redirect this local send to a remote owner.
`targets` advertises this same UID as `local-inbox` when the bound local
route is available. It omits the user row without that route or binding.
It does not register an actor or consult the old user Agent to discover a person.

The recorder acknowledges a pending UID row only after it reads back the intact
body. `message.ack` checks that the UID is still bound at admission, including
for recorder calls. If the binding is temporarily unavailable, the row remains
pending. A recorder retry for that row does not consume an acknowledgement
attempt while it waits for the binding. The recorder never interprets a legacy
owner-addressed row as a UID row, or acknowledges a placeholder on the strength
of an external push.

For an Agent addressing someone else's UID, the [organization direct
route](../sidecar-tailcat/dm-messages.md) checks the registered author, the
current Agent publication and the devices of both seats. The local binding
supplies the initiating device's UID. It never replaces the Agent's address
in the conversation. A matching conversation or a selected push device
cannot establish membership.

When an agent replies to a question from the bound UID, `message.reply` delivers
its reply to that same local inbox in the original conversation before it
acknowledges the question. If the trusted binding is missing, or a historical
sender resolves to the retired `user:<owner>` address, the reply fails with
`TARGET_UNRESOLVED`. It neither creates a reply row nor acknowledges the
question. It does not guess a UID from the old sender.

An old `user:<owner>` wire target causes a request-level `TARGET_UNRESOLVED`
with `data.target` naming the rejected target. This applies even when a valid
recipient precedes it in the same request: no recipient receives a message.
A valid UID denotes a person even when this home has no current binding. A
send with a worker role to such a target fails with `DISPATCH_ROLE_MISMATCH`
before any recipient is processed.

A Routine or PAC report addressed to a person requires a canonical UID. For the local
owner the daemon validates the serving account, active login and permanent
binding, then sends as the owning agent through the same inbox path. A legacy
target or lost binding does not fall back to a display name or remote push.
The local operator can read that UID's history through the private socket
only while the same UID remains bound. The [isolated escalation
check](../../scripts/verify/user_cell_routine_escalation.py) compares the bound
owner's history with the sending agent's receipt for the same message ID.
The receipt records local queue delivery, not an external push or a human read.

## Owner approval of a device event

A local operator runs `mobe user device status <device> --json` on the serving
owner home to read its current login generation and the locally corroborated
membership state. After checking the signed event's issuer, subject, device,
public key, generation and requested state, the operator submits that event
with `mobe user device approve --event-file <event.json> --login-generation <generation> --json`.
The IPC methods are `user.device.status` and `user.device.approve`. Both require
the local operator peer and the current committed login and pinned owner
binding. A login generation change requires a new status check.

Approval records the exact signed operation in the private local state
directory and appends its public event in the owner's private OrgFS space.
`user.device.registerLocal` uses the same write path. A definite failure before
the private approval is stored keeps its ordinary error. If the private approval
may already exist or a later step fails, the daemon returns
`SUBMIT_OUTCOME_UNKNOWN` with `commitState`. Check `user.device.status` before
another operation. Repeating the same signed event can repair an interrupted
append. Status reports a device's state only when the visible owner-home events
match the locally approved history. A missing revocation or an event approved
solely on another home leaves that corroboration unavailable. The returned
`scope` is `local`.
Receiver selection, authorization for an external push and transfer to another
device retain their separate admission checks.

Only the local operator's read-only `user.device.status` and its CLI result
include `historyVerification`. For a non-active device the value is
`approval-required`. Inspect the membership state for absence, conflict or
revocation before proceeding. An active device with no confirmed pairing
on this home returns `pairing-required`. A proposal alone cannot change
this result. An active device and a confirmed local pairing record for
this identity yield `local-pairing-recorded`. This describes the local
record only. Check the other home independently. The value grants no access,
does not identify other approved devices and does not assert remote availability,
message delivery or a completed history transfer. Each transfer still verifies
both devices and the current shared organization. The approval and local
registration responses are unchanged.

A provisioned device can sign its own membership event with its existing local
key. The operator reads the key ID from `mobe user key status --json` and the
login generation from `mobe user device status <device> --json`, then runs
`mobe user device register-local <device> --key-id <id> --generation <n> --state active --login-generation <login> --json`.
The operator may select `revoked` for that same device. The daemon checks the
named device and key against local provisioning under the bound login lock.
The result contains the public signed `event` for another owner home to inspect
and approve. This operation records local membership evidence. An initial
receiving selection still requires the admitted owner roster and its votes.

### First device pairing

The owner chooses the first device and reads its device ID, key ID and current
login generation. On that device, print the proposal and compare its fingerprint
and public roster with the intended devices. Supply the checked fingerprint to
confirm the proposal. The confirmation signs that fingerprint on the designated
device and returns the public record other devices can pin.

```sh
mobe user device pairing propose "$device" --key-id "$key_id" --login-generation "$login" --json > proposal.json
mobe user device pairing confirm --record-file proposal.json --fingerprint "$fingerprint" --login-generation "$login" --json > confirmed.json
```

Transfer `confirmed.json` to the joining device. Check the fingerprint with
the owner through an independent channel and use that device's login generation.

```sh
mobe user device pairing join --record-file confirmed.json --fingerprint "$fingerprint" --login-generation "$local_login" --json
```

The fingerprint is 64 lowercase hexadecimal digits and stays the same
through confirmation. An unconfirmed proposal cannot be used to join.
The IPC methods are `user.device.pairing.propose`, `user.device.pairing.confirm`
and `user.device.pairing.join`. Selecting a receiving device is a separate operation.

To select that first device as the receiver, use the current
`userCell.localRevision` reported by `onboarding.status`. Agree on the configured
adapter and route on the first device. Each additional voting member uses its own
login generation and the same pairing fingerprint, route and User Cell revision.

```sh
mobe user device receiver vote --adapter "$adapter" --route "$route" --expect-revision "$revision" --fingerprint "$fingerprint" --login-generation "$local_login" --json > vote.json
mobe user device receiver select --adapter "$adapter" --route "$route" --expect-revision "$revision" --fingerprint "$fingerprint" --login-generation "$first_login" --approval-file vote.json --json
```

Run `select` on the designated first device. It signs its own vote. For a
single-member roster, omit `--approval-file`. For a larger roster, pass each
additional member's vote with a separate `--approval-file` until the votes,
including the designated device, form a majority. Keep the votes. After an
interruption, repeat the original select on the designated device with the
same votes, fingerprint, login generation and expected revision. The daemon
can recover the original selection. The IPC methods are
`user.device.receiver.vote` and `user.device.receiver.select`.
