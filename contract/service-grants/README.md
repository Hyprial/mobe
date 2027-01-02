# Service grants contract

This document freezes what two devices on the same build exchange for service
grants: the grant document in OrgFS, the protected-path rule that makes its
author meaningful, the sealed credential inside it, the limits every reader
applies, and the log events and reason codes operators read. The design and its
reasons are in
[docs/design/service-grant-2026-11-27.md](../../docs/design/service-grant-2026-11-27.md).
The IPC view of the three methods is generated into
[contract/daemon-request/openapi.json](../daemon-request/openapi.json) and the
CLI flags into [contract/cli/surface.json](../cli/surface.json); this document
does not repeat them. Device row encryption keys are specified in
[contract/org-network](../org-network/README.md), the sidecar's `expose`
admission in [contract/sidecar-tailcat](../sidecar-tailcat/README.md).

There is no compatibility path for other document versions or other builds:
a reader refuses anything that does not match this contract exactly.

## Read-only received status

`service.grants` lists the caller's account-wide management records in
`granted`. The bounded recipient scan for `received` also covers services
exposed by another device of that account. A grant targeting this device or
`@members` can therefore occur in both lists with the same `grantId`. A
device does not receive its own exposure. If the account directory exceeds
the scan limit, `limitedGrantors` names it and the complete management read
does not supply any rows to `received`. Port, expiry and revocation filters
apply as usual.

`service.grants` adds four fields to each `received` row (not to `granted`,
`service.grant`, or `service.revoke`):

| Field | Type | Meaning |
| --- | --- | --- |
| `keyStored` | boolean | The recipient's private ownership ledger names this grant's Key entry and its regular entry file is present. The Key value is not read. |
| `entryId` | string or null | The non-secret name of the owned user-provider entry when `keyStored` is true, or null otherwise. For a newly stored Key, the daemon derives the name deterministically from the stable organization ID, grantor ID, and full `grantId`. Consumers read the `KEY` field using the returned `entryId`. |
| `connected` | boolean | A live mapping binding currently exists for this grant's derived service. A saved connection intention or a failed mapping is not connected. |
| `serviceName` | string or null | The final derived service name after collision renaming. Null when no service entry exists or no running manager can answer from its current snapshot. |

The listing only reads the ownership ledger, current derived snapshot and live
mapping bindings. It does not open a credential, write an entry, create a
mapping or start service-connect. With no running manager, `connected` is false
and `serviceName` is null. `limitedGrantors` and `unreadableOrgs` retain their
existing unknown-not-absent meaning.

## Grant document (schemaVersion 1)

Path, in the org's directory space:

```text
directory/service-grants/<owner>/<grantId>.json
```

`<owner>` is the grantor's bare owner name, the same value as the owner segment
of `directory/devices/<owner>/...`; never a `user:<owner>` principal. The file
name is the document's `grantId` plus `.json`. That path and a registered device
row do not authenticate the grantor. For creation and renewal, the daemon
checks its serving issuer and subject against the active OIDC account and the
pinned home account. A missing or inconsistent binding refuses the operation
with `SERVICE_NOT_AUTHORIZED` before credential access or a grant write. This
check does not establish the Org seat or a remote writer's identity. It is not
a prerequisite for listing grants or explicitly revoking an existing grant.

Every object is closed: a document with a missing or an extra key, at any
level, is invalid and skipped alone (other documents are still read). The
optional keys `updatedAtMs` and `service.kind` are the only exceptions: each
may be absent.

| Field | Type | Rule |
| --- | --- | --- |
| `schemaVersion` | integer | exactly `1` |
| `grantId` | string | `sg.` followed by 26 characters of `[a-z2-7]`; equals the file name |
| `service` | object or null | see below; null only in a revoked tombstone |
| `service.deviceId` | string | identifier (see below); the grantor's own exposing device |
| `service.port` | integer | `1..65535`, never a boolean |
| `service.name` | string or null | `[a-z0-9][a-z0-9_-]{0,62}` (the service-connect service name rule); required when `credential` is not null |
| `service.protocol` | string | `tcp` or `http` (catalog protocol, byte-for-byte TCP); `tcp` when the grantor did not choose |
| `service.note` | string or null | at most 512 characters; no control (Unicode `Cc`) or surrogate (`Cs`) characters |
| `service.kind` | string, optional | `model-gateway`, copied from the exposure the grant was issued on; absent for a general service. An explicit `null` or any other value makes the document invalid |
| `recipient` | object, `"@members"`, or null | null only in a revoked tombstone |
| `recipient.owner` | string | bare owner identifier, no `:` |
| `recipient.deviceId` | string | identifier |
| `grantedAtMs` | integer or null | non-negative Unix milliseconds of the first grant; unchanged by in-place updates; null only in a revoked tombstone |
| `updatedAtMs` | integer or null | non-negative Unix milliseconds of the last in-place update; null when the document was never updated in place |
| `expiresAtMs` | integer or null | Unix milliseconds from 0 through 9223372036854775807. A new deadline must be later than the grantor's clock. Null means no expiry |
| `revokedAtMs` | integer or null | non-negative Unix milliseconds; null while not revoked |
| `credential` | object or null | one sealed envelope (see [Sealed credential](#sealed-credential)); always null when `recipient` is `"@members"` and when `revokedAtMs` is set |

Identifiers (`service.deviceId`, `recipient.owner`, `recipient.deviceId`, and
the `<owner>` path segment) are non-empty strings of at most 256 characters,
equal to their trimmed form, not `.` or `..`, not starting with `@` (selector
syntax), without `/`, `\` or `:`, and without control characters
(U+0000–U+001F, U+007F) or UTF-16 surrogates. When derived into a
service-connect entry and protected device, `service.deviceId` is additionally
checked against the shared service-layer device-id rule
(`^[A-Za-z0-9][A-Za-z0-9._:-]*$`, length 1..200, accepting minted
`d.<32 hex>` node IDs); `service.name` keeps `[a-z0-9][a-z0-9_-]{0,62}`. The
org is named by its directory-space name, `group-<name>`.

Meaning:

- **Effective**: `revokedAtMs` is null and `expiresAtMs` is null or greater than
  the reader's clock (`expiresAtMs <= now` is expired). Each device judges
  expiry with its own clock.
- **Expiry on the exposing device**. For each port and admitted device key,
  the latest deadline among effective grants applies. An indefinite grant for
  that key keeps it usable. A change to the deadline alone updates the port.
  The forwarding sidecar enforces the cutoff on new connections and on
  reads and writes of established connections without waiting for another
  scan. Bytes already forwarded cannot be recalled. When the sidecar lacks
  `expose-expiry-v1`, the daemon excludes timed grants before comparing or
  recording the rules for that sidecar. A stored expiry outside the signed
  64-bit range invalidates only its own grant. Other grants and revocations
  on the same listener still take effect.
- **Admission updates**. Each listener accepts one update at a time. A newer
  derivation supersedes queued work. The reply must belong to the current
  sidecar and request. After a lost reply, even a rule identical to the last
  acknowledged one must be applied again. A failed restriction triggers a
  fresh roster and grant read for an immediate retry. If the last grant has
  gone and that retry also fails, the daemon requests withdrawal of this
  listener. The local exposure record remains available for reconciliation.
  A shared port with eligible peers stays under individual admission control.
  An unconfirmed restriction remains an error pending a verified update.
- **Revoked tombstone**: `revokedAtMs` set and `credential` null. When the
  grantor's own document could not be parsed at revocation, the tombstone keeps
  each field that still validates; `service`, `recipient` and `grantedAtMs` may
  then be null. A tombstone is never effective and is listed as revoked.
- <a id="renewal"></a>**One effective grant per organization, exposing device,
  port, kind and recipient.** A renewal retains `grantId` and `grantedAtMs`
  and sets `updatedAtMs`. Omit `credential` to keep the same sealed envelope.
  Omit `note` to keep the existing note. Supplying either field replaces it
  independently. Explicit JSON null clears that field. A credential reference
  is resolved and sealed by the daemon. A grant with a credential must have
  a name, so a renewal that retains or sets a credential and omits `name`
  uses the current name. An explicit null name with a credential is invalid.
  Other fields retain their existing request defaults. With no effective
  match the daemon mints a new ID and inherits no data from an earlier grant.
- **Specific recipient**: creation and in-place renewal require an eligible
  device row under the recipient owner and that owner's current membership in
  the org. A device row whose owner is no longer a member is refused with
  `SERVICE_NOT_AUTHORIZED` before reading a Key, sealing a credential, or
  writing a grant document.
- **`@members`**: every member device of this org, as defined by the exposing
  side (see the design's Exposing side section); a recipient treats it as
  addressed to itself. A document with `"@members"` and a non-null
  `credential` is invalid.
- **Source organization eligibility**: the exposing device counts grants only
  from organizations where the grantor is a current member. It omits sources
  explicitly marked `deleted` or recorded as left on this device, even if their
  grant documents are still readable. Effective grants from other source
  organizations continue to contribute independently to the same port.
- **Repeated exposure**: an identical `network.expose` preserves admission when
  the current forwarding controller has confirmed that exposure. A first
  installation or a retry after rejected replay starts with an empty key set.
  Grant changes continue to drive admission recalculation.
- **Exposure kind**: `network.expose` accepts an optional `kind`. Its only
  value is `model-gateway`; an absent `kind` means a general service. An
  explicit `null` or any other value returns `INVALID_ARGUMENT` before the
  sidecar is called. The kind is kept in this device's exposure record (the
  store stays at version 1) and is never sent to the sidecar. A stored record
  with an unknown kind is listed under `rejected` and is neither served nor
  replayed. Changing the kind of an exposed port requires `network.unexpose`
  first. A `model-gateway` exposure must set `proxyProtocol: "none"`: with
  `"v2"`, or with `proxyProtocol` omitted (the default is `"v2"`),
  `network.expose` returns `MODEL_GATEWAY_PROXY_UNSUPPORTED` before the sidecar
  is called, because Magpie answers a connection that starts with a PROXY v2
  header with HTTP 400.
- **Grants on an exposure kind**: `service.grant` reads the exposure record of
  the requested port before the org directory. No record (or one the store
  rejected) returns `SERVICE_NOT_REGISTERED`. A record without `kind` is a
  general service and its document is unchanged: schemaVersion 1, five
  `service` fields, no `kind` key. A record with `kind: "model-gateway"` is
  granted the same way, with the same recipients, credential and name rules,
  and the document records `service.kind: "model-gateway"`. The grant is the
  authorization for the model gateway: whoever holds an effective grant may
  use it, and revoking the grant stops the forwarding. There is no grant
  document version 2 and no second reader; a device that predates
  `service.kind` skips a model-gateway document as invalid and keeps reading
  general ones.
- **Admission by kind**: the exposing device counts a grant for a port only
  while the port is exposed under the kind the grant records. A general grant
  admits nobody to a model-gateway exposure of the same port, and the other
  way round, even if it is still effective.
- **Model gateway on the recipient**: a model-gateway grant never becomes a
  user-provider Key entry, even when the grantor attached a credential; the
  grant alone admits the device. Its `keyStored` is false and its `entryId`
  null. A Key entry this device wrote for the same grant before it carried
  `service.kind` is withdrawn (`service.grant.withdrawn`, reason
  `credential-cleared`). The grant is still offered to service-connect like
  any other, and its `auth` text says that no Key is kept. `service.grants`
  rows show `kind=model-gateway` as their last field.
- **Managed provider on the recipient**: after each scheduled service-connect
  reconcile, the recipient keeps one provider in this user's Magpie gateway
  per effective model-gateway grant whose mapping is listening. Its id and
  name are both `mobe-grant-` plus the first 24 lowercase hex digits of the
  SHA-256 of the JSON array `[org, grantor, grantId]` written with `", "`
  between items and non-ASCII escaped (unlike the compact form of Key entry
  names); it has no preset and
  no key, and its `chat` is `http://127.0.0.1:<actualPort>/v1`. Nothing is
  asked of Magpie before the consumer's first complete refresh, or when no
  model-gateway grant is wanted and none is owned. A grant that is effective
  without a listening mapping has its provider withdrawn until the mapping
  listens again. A provider whose grant no longer derives an entry (revoked,
  expired, left org, unexposed, device row gone or contested) is withdrawn,
  except while the grant is only unreadable: its org cannot be read, its
  grantor is over a read limit, or its device body is pending. Ownership is
  recorded in the ledger before the first save and released only after a
  withdrawal reads back absent; a restart reconciles from the grant snapshot
  and the ledger. An object under the id that is not exactly what the daemon
  wrote is a conflict: it is neither changed nor deleted, and the daemon
  stops managing it. Providers are not withdrawn when the daemon stops.
- **Unexpose**: `network.unexpose` revokes this device's effective grants for
  the port after the port is removed. Each automatic revocation and cleanup write
  requires the original grantor binding. If it changes, prior revocations stand
  and the remaining effective grants are reported as unrevoked. The result is
  `{port, removed: true, unrevoked}`; `unrevoked` lists each grant the
  revocation could not revoke as `{org, grantId, code}`, with `grantId` null
  when an org's grants could not be listed and `org` `*` when the whole step
  failed. `code` is one of `SERVICE_NOT_AUTHORIZED`, `SERVICE_NOT_REGISTERED`,
  `SERVICE_UNAVAILABLE` or `SUBMIT_OUTCOME_UNKNOWN`; a whole-step failure that
  carries none of them is reported as `SERVICE_UNAVAILABLE`. Those grants may still be effective; `mobe org service unexpose` prints
  them with how to revoke them. An empty list means every effective grant for
  the port was revoked.
- **Pending device body**: during recipient maintenance, an unchanged and
  effective grant whose device body is pending keeps its last verified service
  entry, Key ownership and connection intent. Other devices continue to update
  in the same round. When the body arrives, the next scan verifies it even at
  the same document version. Confirmed device deletion and expiry still settle
  the affected grant through the normal withdrawal path.

## Protected section `service-grants`

- The section name `service-grants` is one of the protected directory sections.
  Its document ids and tree nodes are built the same way as those of `devices`.
- **Author equals path subject.** Every replica accepts a create or update of
  `directory/service-grants/<owner>/...` (tree node or document) only when the
  update's author is `user:<owner>`. The rule depends only on the document id
  and the author, not on the content.
- **The parent is owner-created.** `directory/service-grants` (two path
  segments) belongs to the space owner and is in the owner-created directory
  list next to `directory`, `directory/devices`, `directory/people`,
  `directory/invites` and `directory/leaves`. `mobe org create` creates it
  for a new org; for an existing org the space owner's daemon creates it on its
  next device-row publish. Members cannot create it. Until it exists,
  `service.grant` fails with `SERVICE_UNAVAILABLE` and the message
  `org service-grants directory is not initialized yet; it is created the next
  time the org owner's upgraded daemon publishes its device row`.
- The rule assumes the update's author is genuine; authors are not signed.
- A replica on a build that does not know the section refuses its documents,
  and refuses a non-owner member's `directory/service-grants/<owner>` tree node.

## Sealed credential

Profile name `service-grant`. The envelope is closed JSON with exactly three
keys and no signature:

```json
{
  "header": {"v": 1, "alg": "A256GCM", "wrap": "X25519-HKDF-SHA256-A256GCM",
             "org": "group-acme", "grantId": "sg.abcdefghijklmnopqrstuvwxyz",
             "service": {"owner": "alice", "deviceId": "device-a", "port": 8447},
             "recipient": {"owner": "bob", "deviceId": "device-b"},
             "encryptionKeyId": "x25519:<32 lowercase hex>"},
  "recipients": [{"recipientKeyId": "x25519:<32 lowercase hex>", "epk": "<base64>",
                  "nonce": "<base64>", "wrappedDek": "<base64>"}],
  "payload": {"nonce": "<base64>", "ciphertext": "<base64>"}
}
```

Header (exact key set `v, alg, wrap, org, grantId, service, recipient,
encryptionKeyId`):

| Key | Value |
| --- | --- |
| `v` | integer `1` |
| `alg` | `A256GCM` |
| `wrap` | `X25519-HKDF-SHA256-A256GCM` |
| `org` | the org's directory-space name (`group-<name>`), as passed to `service.grant` |
| `grantId` | the document's `grantId` |
| `service` | exactly `{owner, deviceId, port}`: grantor bare owner from the document path, `service.deviceId`, `service.port` |
| `recipient` | exactly `{owner, deviceId}`: the document's recipient |
| `encryptionKeyId` | the recipient device row's `encryptionKeyId`, derived from the public key sealed to |

`recipients` holds exactly one row. `recipientKeyId` equals the header's
`encryptionKeyId`. Encodings are standard base64 with padding that round-trips
exactly: `epk` 32 bytes, both `nonce`s 12 bytes, `wrappedDek` 48 bytes,
`ciphertext` 17 to 16400 bytes (a 1 to 16384 byte secret plus the 16-byte tag).

Canonical header bytes: bounded canonical JSON of the whole header, keys sorted
at every level, no whitespace, UTF-8, integers only. The fixed test vector uses
org `org-a`, service `alice`/`device-a`/`8447` and recipient `bob`/`device-b`;
its canonical header is (key id elided):

```text
{"alg":"A256GCM","encryptionKeyId":"x25519:…","grantId":"sg.abcdefghijklmnopqrstuvwxyz","org":"org-a","recipient":{"deviceId":"device-b","owner":"bob"},"service":{"deviceId":"device-a","owner":"alice","port":8447},"v":1,"wrap":"X25519-HKDF-SHA256-A256GCM"}
```

Construction (`H` = canonical header bytes, `kid` = recipient key id as ASCII,
`R` = recipient public key):

1. Draw a 32-byte data key `dek` and a 12-byte payload nonce.
   `ciphertext = AES-256-GCM(dek, nonce, secret, aad = H)`.
2. Draw an ephemeral X25519 key; `epk` is its public key.
   `shared = X25519(ephemeral, R)`; an all-zero shared secret is refused.
3. `kek = HKDF-SHA256(ikm = shared, salt = epk || R, info =
   "mobe/service-grant/wrap/v1" || 0x00 || H || 0x00 || kid, length = 32)`.
4. Draw a 12-byte wrap nonce;
   `wrappedDek = AES-256-GCM(kek, wrap nonce, dek, aad = H || 0x00 || kid)`.

Entropy is drawn in the order data key, payload nonce, ephemeral key, wrap
nonce. The fixed vector that pins this construction independently of the
implementation is `test_seal_matches_independent_fixed_vector` in
`tests/identity/sealed_envelope/test_service_grant_envelope.py` (synthetic keys
only).

Binding and refusals:

- Sealing refuses (`INVALID_ARGUMENT`) a recipient key that is not 32 bytes, is
  all-zero or low-order, or whose id does not match; an empty or over-16384-byte
  secret; and any header field outside the rules above.
- Opening rebuilds the expected header from the document being read (org,
  `grantId`, grantor from the path, `service.deviceId`, `service.port`,
  recipient, and the opener's own key id) and refuses unless the envelope's
  header is exactly that. Moving a ciphertext into another document, to
  another recipient, port, org or key fails.
- Every opening failure is one value-free `PAYLOAD_INVALID`. No refusal carries
  key material, plaintext or parser text.
- The provider-key profile shares the primitive but has its own wrap domain and
  a signature; an envelope of one profile never opens as the other.

## Limits

| Limit | Value | Applies to | When exceeded |
| --- | --- | --- | --- |
| Documents per grantor directory | 256 | every reader, per org | that grantor is unknown: the recipient keeps its previous answer for it; the exposing side admits nothing for that org (step `grants-limited`); `service.grants` names it in `limitedGrantors` |
| Listed bytes per grantor directory | 512 KiB | every reader, per org | same |
| Grantor directories per org | 1024 | every reader | the whole org is unknown for that pass |
| Periodic scan budget | 2.0 s per org per pass | recipient reconcile | the whole org is unknown for that pass |
| Startup check budget | 0.2 s in total | recipient startup check | the answer is "do not start" |
| New grant ids per grantor per org | refused at 240 documents, after cleanup | `service.grant` | `SERVICE_UNAVAILABLE` with a message naming the count and the way out; in-place updates are not limited |
| Cleanup age | 7 days after `revokedAtMs` or `expiresAtMs` | the grantor's own documents, on each grant or revoke | — |
| Admission keys per port | 4096 | exposing side push | retain only previously confirmed keys still eligible, using the earlier deadline for each. Log the limit and defer additions and extensions |
| `service.note` | 512 characters | document | invalid document |
| Sealed secret | 1..16384 bytes | envelope | refused when sealing |

A grant or revoke that reaches the OrgFS document write and cannot establish
whether the document was saved returns `SUBMIT_OUTCOME_UNKNOWN` with
`commitState` set to `saved` or `unknown`. A failure proved to occur before the
write remains `SERVICE_UNAVAILABLE`. The CLI shows the error and does not send
the request again. The user can check the current state with
`mobe org service grants --org <org> --include-revoked`.

"Unknown" is never "no grant": an unknown answer neither admits nor withdraws.

## Log events

All events are emitted through the daemon log; none carries a secret,
ciphertext, plaintext, or a parser or directory error text. Component is
`service` unless stated.

| Event | Level | Fields | Emitted by |
| --- | --- | --- | --- |
| `service.grant.created` | info | `org, grantId, grantor, serviceDeviceId, port, recipient, hasCredential, expiresAtMs` | grantor, new `grantId` |
| `service.grant.updated` | info | same as `created` | grantor, in-place update |
| `service.grant.revoked` | info | `org, grantId, grantor, revokedAtMs, tombstone` | grantor |
| `service.grant.cleaned` | info | `org, grantor, grantIds` | grantor, after a grant or revoke deleted long-dead documents |
| `service.grant.cleanup_failed` | warn | `org, grantor, grantId, errorCode` (`grantId` null when the grantor's documents could not be listed) | grantor; the grant or revoke itself still succeeded |
| `service.grant.received` | info | `org, grantId, grantor, entryId` | recipient, when it writes or replaces the Key. Recovering only the ownership ledger emits no receipt. |
| `service.grant.rejected` | warn | `org, grantId, grantor, reason` | recipient, once per grant and reason |
| `service.grant.withdrawn` | info | `org, grantId, grantor, reason` | recipient, once when a grant's Key is withdrawn or it stops being offered to service-connect. A pending Key withdrawal delays the event until cleanup is settled. A missing Key or an owner replacement also settles cleanup. |
| `service.grant.scan_limited` | warn | `org, phase, reason`, plus `grantor` for a per-grantor limit | recipient; `periodic`: when a limit starts or its reason changes; `startup`: once per check, so up to once every 60 s while service-connect is not running |
| `service.grant.recheck_failed` | warn | `errorType` | recipient, an activation recheck failed |
| `service.grant.gateway.state` | info, or warn for the states marked warn below | `org, grantor, grantId, state`, plus `step, reason` on a diagnosed warning | recipient, once per change of state or sanitized diagnosis for that grant |
| `service.grant.key_unavailable` | warn | `org, port, grantId, recipient, reason` | exposing side; once per `(org, grantId, reason)` until it changes or recovers |
| `service.grant.directory_unavailable` | warn | `org` (empty for `orgs`), `step` | exposing side; once per `(org, step)` until it recovers |
| `service.grant.roster_unreadable` | warn | `code` | exposing side |
| `service.grant.admission_limit` | warn | `port, count, limit` | exposing side |
| `service.grant.admission_unavailable` | warn | `errorType` | exposing side, unexpected derivation failure |
| `service.grant.admission_trigger_failed` | warn | `method, reason`, plus `errorType` when `reason` is `failed` | exposing side |
| `service.grant.admission_tick_deferred` | warn | `errorType` | exposing side |
| `service.grant.unexpose_revoke_failed` | warn | `port, org, grantId, code`, plus `errorType` when `org` is `*` (`org` is `*` when the whole step failed; `grantId` null when it is not known) | exposing side |
| `network.exposure.admission_rejected` | error | `port, code` | exposing side, push not confirmed by the sidecar |
| `org.directory_roots.failed` | warn, component `org` | `org, errorType, code` | org owner, creating the parent directory |

`recipient` in `created`/`updated` is `@members` or `<owner>/<deviceId>`;
in `key_unavailable` it is an object, `{owner, deviceId}`, or
`{"recipient": "@members"}` for a `@members` grant.

A `withdrawn` grant that only became unreadable is not reported. A key entry
withdrawn after a restart is reported then; a mapping that came down while the
daemon was stopped is not.

## Reason codes

`service.grant.rejected.reason`:

| Code | Meaning |
| --- | --- |
| `unnamed` | the grant has no `service.name`, so it cannot become a service entry |
| `service-device-unknown` | `service.deviceId` has no usable device row under the grantor |
| `service-device-invalid` | the device row or port fails service-connect validation |
| `device-conflict` | the same `deviceId` maps to different keys, addresses or generations across sources |
| `entry-invalid` | the derived catalog entry fails validation (for example the note) |
| `name-conflict` | both `<name>` and `<name>-<grantor>` are taken |
| `credential-unopenable` | the ciphertext is not sealed to this device and this grant |
| `key-unavailable` | this device cannot currently store or refresh the granted Key |
| `entry-exists` | the destination provider entry exists that this daemon did not write |
| `entry-modified` | the `KEY` value of an entry this daemon wrote was changed by the user |

`service.grant.withdrawn.reason`:

| Code | Meaning |
| --- | --- |
| `revoked` | the grantor revoked the grant |
| `expired` | the grant expired by this device's clock |
| `credential-cleared` | the grant is still offered but no longer carries a key |
| `grantor-device-gone` | the grantor's device row for `service.deviceId` is gone |
| `left-org` | this device left the org |
| `not-org-member` | this device is no longer a member of the org |
| `org-deleted` | the org was deleted |
| `grant-removed` | the grant document is gone |
| any `service.grant.rejected` code | the grant now fails that check (for example `device-conflict`) |

`service.grant.gateway.state.state`:

| State | Level | Meaning |
| --- | --- | --- |
| `ready` | info | the provider points at the listening mapping |
| `pending` | info | the grant is effective but has no listening mapping; any provider was withdrawn |
| `removed` | info | the grant no longer derives an entry; the provider was withdrawn |
| `held` | info | the grant is only unreadable now; the provider is kept as it is |
| `unavailable` | warn | the ledger cannot be read or written, or Magpie failed or gave an unknown outcome; retried next pass |
| `withdrawing` | warn | withdrawal, removal readback or the final ledger write failed. The next pass rechecks the recorded ownership |
| `conflict` | warn | the object under the id is not the daemon's; ownership is released and nothing is changed |

A gateway warning identifies the operation with `step`. The codes describe
local observations. A working service mapping alone cannot confirm that the
recipient's provider exists.

| Step | Observation |
| --- | --- |
| `ledger-read` | The private ownership ledger could not be read or validated. |
| `ledger-write` | The daemon could not reserve ownership before saving or persist its release after withdrawal. |
| `management` | Opening management access, listing providers or checking the current object failed. |
| `save`, `delete` | The respective management request failed, possibly while obtaining access. The event does not establish whether the write committed. |
| `save-readback`, `delete-readback` | The returned directory did not confirm the requested change. The next pass checks the directory again. |

`reason` is one of `ledger_unreadable`, `ledger_unwritable`,
`management_unavailable`, `authorization_rejected`, `gateway_address`,
`gateway_discovery`, `gateway_identity`, `gateway_offline`, `gateway_response`, `gateway_timeout`,
`private_state_invalid`, `private_state_unavailable`, `request_refused`,
`target_not_found`, `service_unavailable`, `service_missing`,
`service_manager_unavailable`, `outcome_unknown` or `conflict`.
Only a gateway response error with the adapter's exact timeout marker yields
`gateway_timeout`. An uncertain write still reports `outcome_unknown`.
Unrecognized step or reason values become `unknown` before deduplication.
Only these codes are added. The event never includes exception text, paths,
credentials, management request or response data. Normal states omit both
fields. A conflict takes precedence over a failure to persist that release.

`service.grant.scan_limited`: `phase` is `startup` or `periodic`; `reason` is
`documents`, `bytes` (per grantor, with `grantor`), `grantors` or `deadline`
(whole org).

`service.grant.key_unavailable.reason`:

| Code | Meaning |
| --- | --- |
| `member-not-in-roster` | the recipient is not an active member of the org's tailnet roster |
| `member-without-local-key` | the member has no `clientPublicByServer` entry for this device's server |
| `roster-unavailable` | the roster, or this tailnet in it, cannot be read or is not ready |
| `tailnet-unresolved` | the org's tailnet binding cannot be resolved |
| `key-malformed` | the roster key is not `nodekey:` plus 64 lowercase hex digits |
| `not-org-member` | sub-org on an inherited tailnet: the recipient is in the parent's roster but not a device of this org |
| `org-devices-unavailable` | sub-org on an inherited tailnet: this org's own device directory cannot be read |

`service.grant.directory_unavailable.step`: `orgs` (the device's orgs cannot be
listed), `grants` (an org's grant directory or current grantor membership
cannot be read, including an ambiguous directory space), `grants-limited`
(this device's own grants in the org are over a reader bound, so they count as
unreadable), `tailnet` (grants
read, tailnet binding not resolved), `devices` (a sub-org on an inherited
tailnet: its own device directory cannot be read). Every step closes the org's
grants on this device.

`service.grant.admission_trigger_failed`: `method` is `service.grant`,
`service.revoke`, `network.expose` or `sidecar-installed`; `reason` is `failed`
or `unscheduled`.

## Files on the recipient

| Path (under `MOBE_HOME`) | Mode | Content |
| --- | --- | --- |
| `secrets/providers/grant.<52 lowercase base32>.json` | 0600 | user-provider entry with field `KEY` |
| `state/service-grants/consumer-ledger.json` | 0600 | which entries and connections this daemon derived from which grant, with digests only (never the key) |
| `state/service-grants/gateway-ledger.json` | 0600 | `{"version": 1, "owned": [[org, grantor, grantId], ...]}`: the model-gateway grants whose managed provider may exist in Magpie; no key. An unreadable ledger changes nothing in Magpie |

The entry name prefix `grant.` and the field name `KEY` are fixed. For a new
entry, the suffix is the unpadded lowercase Base32 SHA-256 of the compact JSON
array `[org, grantor, grantId]` (ASCII-escaped, no whitespace). The inputs are
the organization ID, the canonical author ID from the document path, and the
full grant ID, not display names.

When `key-B` has been saved as a separate entry, an existing explicit binding
continues to use `key-A`, even if the grant is still effective and the ledger
uniquely identifies its source. Using `key-B` requires an explicit rebind. If
the service rejects `key-A` after it becomes invalid, an authentication error
is expected. Creation of `key-B`, deletion or invalidation of `key-A`, and
in-place rotation under the name `key-A` are separate operations.
