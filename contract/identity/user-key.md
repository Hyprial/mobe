# Local user-key core (U1, X1, U2)

This is the local-core contract, not activation of provider credentials.
Production composition has no active signing purpose, OIDC issuer, publication
path, revocation service, or personal-org naming rule. U2 adds local verification
against explicitly injected sources, not production activation. Positive signing is tested with
an injected **test-only** purpose. Provider formats remain deferred to E1/G1
under R1. X1 supplies local X25519 custody only; encryption-key declarations
remain blocked on R1/U2/R6.

The public key is not secret. An organization's authority device publishes it to
that organization's members, as `(deviceId, deviceUid, publicKey)`, in the
[signing keys of the DM roster](../sidecar-tailcat/dm-roster.md#signing-keys).
The sidecar part is implemented.

> **Not implemented yet** ([design](../../docs/design/roster-signing-keys-2026-12-21.md),
> #1768). The daemon does not hand its public key to the sidecar yet, so no key is
> published. Group entries will be signed through a direct in-process interface
> that adds the `mobe-group-entry-v1` prefix itself; it will not be exposed over IPC.

## Storage and lifecycle

The OIDC format requires a newly initialized home for Casdoor users. Data
encrypted to old user keys cannot be decrypted by the upgraded version. Use
the old version to decrypt and export any data you need before upgrading.
See the [migration guide](../../docs/guides/migration-casdoor-to-oidc.md).

A key belongs to `(OIDC subject, deviceUid)`. Signing and encryption keys are
rows of one private SQLite file, `identity/keys.sqlite`, under the configured
daemon state root ([decision](../../docs/reference/decisions.md#d-user-key-sqlite)). The actual deviceUid
comes from device provisioning; login never invents a substitute. Local key
creation follows identity commit and successful device provisioning. The platform
machine reading has three states. `KNOWN` supplies a platform fingerprint,
`UNREADABLE` is temporary and leaves existing records untouched while background
recovery retries, and `ABSENT` means the platform has no identifier: new records
use the fallback fingerprint (hostname and hardware node), and existing records are
kept with one warning when it differs. A `KNOWN` reading rewrites a stored value in
place only when that value equals the fallback fingerprint computed on this host at
that moment. An existing
same-identity, same-machine key is reused. A missing device or sub reports
`unavailable`; binding issuance is not available in U1, so generated keys are
`unbound`. Login itself remains successful when this optional stage is unavailable.
The login device result carries a public `userKey` object and a next step.
An already-logged-in session also initializes or reuses this key under the home
identity fence. It retains `status:"already-logged-in"` and adds the same public
`device.userKey` result. This requires neither `--force`, reauthentication nor
re-provisioning a complete device. Optional key-stage failures do not fail the
session; a later ordinary login retries the stage. Existing copied keys are
quarantined/replaced once the device binding is valid for this machine.
This is an additive change to published `login --json`: existing identity and
device readiness fields retain their meaning. Missing device/sub yields
`device.userKey = {"state":"unavailable","code":"USER_KEY_ABSENT",
"nextStep":"complete device provisioning and log in again"}`. Successful local
creation returns the public status fields below plus `code:"USER_KEY_UNBOUND"`
and `nextStep:"trusted user-key binding issuance is not yet available"`.
A storage refusal returns `state:"unavailable"`, its user-key error `code`, and
`nextStep:"inspect user-key storage before retrying login"`. The device's `ready`
field is independent of this optional stage. Human output warns that the key is
not active; JSON progress/warnings use stderr, never a second stdout object.

> **Decided on 2026-12-21, not implemented yet** ([design](../../docs/design/roster-signing-keys-2026-12-21.md),
> #1768). When its sidecar starts, the daemon will create this key only if no
> key exists at all for a committed account with a provisioned device. A key in
> any state, including `quarantined` and `retired`, will be left unchanged, and
> no login credential will be read. Until this is implemented, only login and first
> device provisioning create the key.

User-key storage works on Linux, macOS and Windows. It needs a private file:
POSIX ownership and mode bits, or a Windows ACL. The same shared check serves
the other private files of a home. Where that check is unavailable, the
daemon catalog and application still import and compose normally, public key
status is `unavailable`, and local key operations fail closed with
`USER_KEY_UNBOUND`. Login returns `state:"unavailable"`, that code and
`nextStep:"local user-key privacy and locking are unsupported on this platform"`.
There is no permissive fallback. SQLite supplies locking, atomic writes and crash
recovery on every platform. Windows was tested on GitHub-hosted machines only,
not on a real Windows device.

Managed directories are 0700 and files 0600, owned by the process uid; on Windows
only the daemon's account, SYSTEM and Administrators have access. A symbolic link, another
file type or looser access is refused; the daemon neither repairs the access nor
deletes the file. The configured
state root is checked for ownership/type but retains its pre-existing mode, as
other daemon state shares it. Every operation is one write transaction, so callers
take turns. The database uses no write-ahead log, and cleared private halves are
overwritten in the file. No private material enters agent
home, bundles, public status, audit, or exception messages.

<a id="never-had-a-key"></a>
**No key and unreadable key are different answers.** A new key database is
published complete. An existing file that is empty, truncated, damaged, of a newer
version, without one of its tables, or not private is kept as it is. The same
holds for a database in WAL mode, for a rollback journal beside it that is not
private, and for a journal whose database is gone. Every operation, also
`Store.presence()` and status, then answers
`USER_KEY_QUARANTINED`. It never counts as "no key yet", so no key is created.
`Store.presence()` answers `never` or `present` without changing anything and
raises when it cannot tell. A key in any state counts as present, and so does
any key file of an earlier version. If the whole database is deleted, this
device cannot tell that from a new home.

A busy database has the same code. Signing in the background waits 0.25 s, other
operations 15 s.

A signing key row holds the key ID, both key halves, owner, subject, device UID,
machine fingerprint, creation time, state, whether it is the current key, and the
date it was set aside. An account has at most one current key. `subject` stores the issuer's exact OIDC `sub`, not the account's
canonical owner, current username, or the prefixed user ID. The key pair and
key ID are checked on every read. Public/private keys use
canonical padded base64; keyId is `ed25519:` plus
the first 32 lowercase hex characters of SHA-256(public key bytes).
States: `unbound`, `bound`, `quarantined`, `retired`. A bound flag on disk is **not**
a trust anchor. U1's production signer always remains disabled.

<a id="unknown-local-identity"></a>
When the local subject or device UID is unknown, IPC status is `unavailable` and
signing key access is refused without writing key or lock files. These refusals
are never written to the audit log. When no valid signer is cached, the next use
retries identity resolution even when the machine fingerprint is unchanged.

A fingerprint mismatch under a `KNOWN` reading quarantines the record, unless the
stored value is this host's current fallback fingerprint. A deviceUid or sub mismatch
quarantines it too, or only refuses it while the reading is `UNREADABLE`, but only
against a complete identity that is still current: before it decides, the daemon's
signer reads the local account and device record again. If they can no longer be
read, or name another account or device than the one the signer was built for, a
valid record is not quarantined because of its deviceUid or sub, and the next call
uses a signer built from the records as they are by then. The fingerprint rules
above still apply to such a signer, and an absent, damaged or already quarantined
key keeps its own error. An identity that was never known follows
[unknown local identity](#unknown-local-identity) instead. When the
fingerprint, deviceUid and sub match under a `KNOWN` reading, `ensure` can restore
an intact quarantined signing key as `unbound`. An eligible current key takes
precedence over a saved one. For an already registered device, startup
recovers offline under the identity transaction. It can
restore a current or saved key, retire a revoked current record in any state,
and clean up saved keys. If neither a current record nor a usable saved key
exists, it reports `USER_KEY_ABSENT`. An unrecoverable current record stays
quarantined or retired. Offline startup recovery and its retries neither
generate nor bind a signing key. After each recovery or login key step that leaves
a usable key, the serving daemon asks again to hand the public key to its sidecar,
because an earlier hand-over that met a quarantined key has already ended.
Offline recovery sets the current key aside only when it switches to a
saved key. Startup uses the login key step, including binding when available,
when it provisions the device. A delayed startup attempt also uses that step
if it provisions the device itself or is retrying a key step after provisioning.
A successful signing-key step, `USER_KEY_ABSENT`, or `USER_KEY_UNBOUND` ends the
offline signing retry. `USER_KEY_QUARANTINED` or an exception is retried up to
three times, including when no matching saved key is available. Relogin
starts with a fresh retry budget and initial delay after it reads the device and
operation journal. If either read fails, it leaves the pending retry intact. A
successful synchronous key step cancels the pending retry once the encryption
step is also ready.

When login or startup replaces a current record, one transaction sets the old key
aside and installs the other one. A process that stops midway leaves the state
from before the switch. A quarantined, non-revoked key keeps its private half in
its row, dated with the UTC day it was set aside. It can be restored through 30 days
afterwards, both days inclusive. At most three such keys are kept; the
oldest go first, by that date, then creation time. A key set aside by the
current call always survives its own cleanup. An expired, surplus or
future-dated key loses its private half, and its row stays. Restoring a key clears its
date. An `ABSENT` reading allows login to set an already quarantined signing key
aside and replace it. Restoration requires `KNOWN`.

Recovery consults the caller's cached issuer revocation snapshot. An unreadable
or corrupt snapshot prevents recovery and cleanup without retiring a usable key. A
missing snapshot supplies no known revocations. Revocations are recorded in the
database by key ID, also for keys it does not hold and on a device without any
key, and in the same transaction
matching keys are retired and lose their private halves. The database holds no
second copy, so a revoked key cannot be recovered. Restoring the whole
state directory from a system backup is the exception. After verifying an issuer
revocation document for the current subject during login, the daemon records it
here before it saves the issuer snapshot. If that fails, login returns
`unbound`, leaves the previous snapshot in place, and the next login retries.

### Key files of earlier versions

Earlier versions kept `identity/user-keys/<identity_slug(owner)>/key.json`,
`quarantine/` and `quarantine/recovery/<YYYYMMDD>-<keyId>.json`, and
`identity/encryption-keys/<locator>/key.json`. The first use of a key moves them:

1. One transaction adds what the files hold. A row that already exists is not
   overwritten, and a recorded revocation blocks the same key. A retired record in
   a file is recorded as a revocation, also when it can only be read later.
2. The rows are read back and compared with what the files say.
3. Only a file whose key the database holds is removed; the private half may be
   missing there only after a revocation or past the 30 days. A difference keeps
   the files and answers `USER_KEY_QUARANTINED`. An interrupted move continues at
   the next use.

- **The current `key.json` cannot be read or is not private:** nothing is moved or
  created; the answer is `USER_KEY_QUARANTINED`.
- **A recovery copy cannot be read or is not private:** it stays and is not
  used, and the daemon log says why. Until it can be read, login does not create a
  replacement key, and surplus saved keys are not cleaned up. To use it again, give
  the file back to the account that runs the daemon, allow only that account (POSIX
  mode 0600; on Windows no entry for others besides SYSTEM and
  Administrators), then log in again. The copy keeps the date in its filename, so
  this does not extend the 30 days. A copy is identified by its filename; one
  renamed by hand has no guarantee.
- **An invalid copy** (damaged, link, second name, oversized, or of another
  account) stays, is not used, and blocks nothing. The log says so when the other
  files are moved, not at every start. The same holds for a copy that may not be
  read and whose filename names a revoked key.
- **A file is removed only after it was read**, and only if it still has the content
  that was compared. A new key written there meanwhile stays for the next use.
- **The same saved key in the database and in a copy:** the later date counts. A
  private half past its date is never put back.
- **An earlier version ran again after the move** and created other keys: the
  database keeps its current keys. The other signing key is set aside for 30 days.
  The other encryption key stays, so that what was sealed to it can be opened.

Two limits remain. If the file of a revoked key is still there and the database alone
is lost afterwards, only the issuer's snapshot still blocks that key. An operation that
read a private key just before another process revoked it still completes.

There is no way back: an earlier version does not read the database, finds no key,
and creates a new one at login.

Two owners whose names map to the same directory name have separate rows. A key
file of the other owner is refused and never adopted. Teleport and agent destruction leave this
root untouched.

## IPC and CLI

The catalog registers local-only methods; none is HTTP-exposed:

| Method | Params | U1 result |
| --- | --- | --- |
| `userKey.status` | `{}` | public local status |
| `userKey.sign` | `{purpose,payload,actor?,sessionRef?}` | refusal: no active production schema/trust |
| `userKey.rotate` | `{}` | `USER_KEY_UNBOUND`; no mutation |
| `userKey.revoke` | `{deviceUid}` | `USER_KEY_UNBOUND`; no mutation |
| `userKey.renew` | `{}` | `USER_KEY_UNBOUND`; no issuance or publication |

Unknown fields are rejected. `actor`, `sessionRef` and worker origin never
become operator authority. Since R29 no local IPC peer is classified by its
process. Worker requests are refused before
schema validation, even if they claim `caller:"operator"`. The trusted origin is
an in-process transport argument, not JSON data. Operator IPC comes through the
local socket; direct in-process origin is daemon, not operator. Rotate/revoke are
operator-only. No request can enable signing, inject a schema, or supply a trust
port. Unknown signing purposes return `PURPOSE_UNKNOWN`; reserved but inactive
purposes return `USER_KEY_UNBOUND`.

Status fields are exactly `keyId`, `publicKey`, `state`, `bindingExp`,
`revocationSeq`. Missing local key gives `absent`; missing device/sub gives
`unavailable`. The two binding metadata fields are null in U1. Self-reported
`bound` is projected as `unbound` until U2 verifies trust.

CLI: `mobe user key status|rotate|renew|revoke --device <uid> [--json]` (the device
option applies only to revoke). CLI calls IPC only; it never reads key files.
Worker shells are refused before contacting the daemon. Standard centralized CLI
output applies: one JSON object, `ok:false` exits 1. U2 registers `renew` as an
explicit unavailable operator-only operation; workers cannot invoke it.
Status is safe to retry. Signing and lifecycle methods prohibit automatic retry.
Their audit records are durable even when an operation is refused, subject to the
[unknown local identity exception](#unknown-local-identity).

Accepted same-uid limitation: an unidentified process using the operator socket
can look like the operator. This is not isolation from hostile same-uid code.
Known worker/session/interactive identities are refused. No squire/personal-org
exception is enabled before #2078 supplies a trusted resolver.

## Purpose, trust and encoding boundary

`contract/fixtures/user-key/purposes.json` is the closed reservation list. User domains are
`mobe-orgfs-decl-v1` and `mobe-user-op-v1`; neither overlaps the transfer or
device signing domains. Each eventual production schema must determine its kind
and exact allowed fields. U1 deliberately leaves production kinds/schemas inactive
rather than guessing the absent OrgFS mapping contract or provider R1 format.

The test-only injection exercises strict fields, forced matching owner, caller-org
authorization and daemon-generated `issuedAtMs`. Unknown/missing fields and a
caller-supplied timestamp are refused. The local deterministic encoder accepts
UTF-8 strings, booleans, null, arrays, objects with string keys, and integers in the
exact JSON-safe range. It rejects floats, surrogates, depth over 20 and encoded
payloads over 64 KiB. Object keys sort by UTF-16 code units; separators have no
whitespace and non-ASCII text remains UTF-8. Input is
`domain || NUL || kind || NUL || canonicalPayload`. This constrained internal
fixture is **not** a frozen production OrgFS/provider wire envelope.

The synthetic envelope has `domain`, `kind`, `payload`, `signer`, `signature`;
`signer` has `keyKind:"owner"`, `owner`, `keyId`. Verification checks the registered
kind/domain/key kind, exact field sets, owner, keyId and signature. Public keys
must come from a trusted caller-supplied verification result, never the envelope.
Golden signatures use a publicly documented synthetic seed, never production keys.

The daemon signer requires all of: enabled service, a bound local record, an
active schema, authorized caller/org, and an independently verified U2 `Trust`
result matching the public key, finite future freshness deadline, and nonnegative
integer revocation sequence. No production trust source is installed in U1.
An unconfigured `OwnerKeyPort.lookup` returns `unavailable`, not `absent`.
U2 verification is described below. Production activation remains deferred.

## Policy, limits and audit

Operator policy admits the reserved user purposes; internal daemon policy admits
`orgfs.commit-as-user`, plus R4/R5 only when an in-process operation carries its
operator-initiated provenance. Other callers are refused. This policy does not
activate a reserved schema. Per `(caller class, actor, purpose)` token buckets:
operator 30/minute, revocation-ledger append 60/hour. Internal commit-as-user is
unlimited but counted. Squire is denied in U1, so no squire rate bucket is active.

Audit is append-only `audit.jsonl`, 0600, at most 16 MiB per file with four retained
rotations. Exact fields are in `contract/fixtures/user-key/audit.json`. It records
success and refusal, subject to the
[unknown local identity exception](#unknown-local-identity). It omits raw payloads
and session references. Unknown purpose and invalid payload metadata are null.
Audit failure prevents signature delivery. Only validated metadata is logged.
Each signer serializes its rate and audit decisions. A file lock protects audit
rotation and append across local processes. The log and its lock stay in
`identity/user-keys/<identity_slug(owner)>/`.

New public codes: `USER_KEY_ABSENT`, `USER_KEY_UNBOUND`,
`USER_KEY_BINDING_EXPIRED`, `USER_KEY_QUARANTINED`, `PURPOSE_UNKNOWN`,
`PAYLOAD_INVALID`, `RATE_LIMITED`. Authorization uses `CALLER_NOT_AUTHORIZED`;
a request that did not arrive over local IPC gets `LOCAL_OPERATOR_REQUIRED`
([daemon request README](../daemon-request/README.md#local-operator-topology));
invalid IPC shape uses `INVALID_ARGUMENT`. Error text never interpolates key
records, parser errors or payload values.

## U2 local verification (not production issuance)

`UserKey.verify_binding` and `verify_revocations` are network-free. Inputs are a
compact JWT, an exact issuer, an explicitly trusted kid→RSA public-key map, and a
clock. Nothing in a token selects its verification key source. Header fields
must be exactly `alg`, `kid`, `typ`; only RS256 with RSA keys of at least 2048 bits
is accepted. JWT segments use canonical unpadded base64url. Duplicate JSON keys,
unknown/missing fields, invalid types and oversized tokens (>64 KiB) are refused.
Errors contain no token, parser exception or supplied key bytes.

Binding typ is `mobe-user-key-binding+jwt`. Exact claims are `iss`,
`aud:"mobe-user-key"`, `sub`, `name`, `owner:"mobe"`, `keyId`, `publicKey`,
`keyAlg:"Ed25519"`, `deviceUid`, `iat`, `nbf`, `exp`, `jti`. Public keys use
canonical padded base64 and must match the Ed25519 keyId hash. Date values are
nonnegative JSON-safe integers; `iat <= nbf <= now < exp <= iat + 30 days`.
A binding's name/sub/device correspondence is checked by the consumer, after
cryptographic verification. No key-binding token is a Lark identity assertion:
the legacy verifier explicitly rejects both reserved user-key token types,
even if other legacy claims are otherwise valid.

Revocation typ is `mobe-user-key-revocations+jwt`. Exact claims are `iss`,
`aud:"mobe-user-key"`, `sub`, `seq`, `revokedKeyIds`, `iat`, `exp`. Sequence is
a nonnegative JSON-safe integer; keyIds must be valid and unique (at most 4096).
`iat <= now < exp <= iat + USER_KEY_REVOCATION_MAX_AGE`, where the exported kernel
budget is 86400 seconds. There is no signature-time exemption for revoked keys.

`daemon.UserKey.OwnerKeyPort` accepts daemon-owned callables for trusted
owner→sub resolution, JWKS, binding and revocation sources, plus optional fallback
sources. The default instance has no sources and always reports unavailable.
Source tokens are tried in directory-then-fallback order; a cached token may be
used on missing/unreachable sources only after revalidation with current JWKS and
clock. A newly supplied invalid token cannot silently fall back to an older cache.

Lookup results:

- `verified`: public key, matching device/sub, deadline `min(binding.exp,
  revocations.exp)`, and anchor `{iss,jwksKid,credentialSha256,revocationSeq}`.
- `absent`: fresh, verified positive revocation evidence or a verified binding
  for the requested keyId belonging to another owner/sub. No old-signature grace.
- `unavailable`: missing source/mapping/JWKS/document, malformed/bad signature,
  expired evidence, mismatched keyId, or rollback/conflict.

Within one port instance, revocation sequence and issued-at cannot decrease,
revoked IDs cannot disappear, and equal sequence cannot change the revoked set.
The daemon-side issuer state persists only already verified binding and
revocation documents and re-seeds that sequence memory after a restart. It is
scoped by owner, issuer and subject at
`identity/user-key-issuer/<owner-slug>/<sha256(issuer NUL subject)[:32]>/state.json`
(0700 directory, 0600 atomic file), so an issuer or subject switch uses a new
file and an owner-slug collision is refused by the stored owner field. It is not
a second database, inbox or shared cross-daemon ledger. It is a cache, not the
authority: runtime signing still requires the cached binding and revocation
documents to verify, and the issuer remains the source of truth for freshness.
The snapshot is replaced only by a successful binding step during login, or by
an identity refresh supplied by the login/identity service; this contract does
not define daemon-side polling. Two real daemon E2E remains a release gate. A
revocation issued after that snapshot is not visible until the next refresh; it
remains invisible no longer than the revocation document's `exp` (the issuer
contract caps that at 86,400 seconds), after which verification fails closed
rather than treating stale evidence as fresh. The state file is a
verified-document cache: a removed file is refetched at the next login; a
quarantined file is not auto-recovered and requires the local operator/user to
remove it before the next login can refetch. Deleting the file cannot resurrect
a revoked key. The trust adapter also requires binding public key, deviceUid and
sub to match the local signing record, and requires the binding `name` claim to
equal the local owner string used for `lookup`. `name` comes from the issuer's
`preferred_username`; it is not a separate owner field. Local `bound` state
remains insufficient, and the production signer stays off.

The shared JWKS reader enforces exact discovery issuer, same HTTP(S) origin for
jwks_uri, no URL credentials/fragment, RS256/signature-use RSA keys, unique kid,
and a 300-second cache. A failed refresh does not extend stale keys. Token jku/x5u
is never followed. The legacy identity verifier consumes the same parser while
retaining its existing transport and cache/unknown-kid refresh discipline. U2
only instantiates injected test transports; it installs no production endpoint.

`directory/user-keys/<owner>/<leaf>` is reserved as a protected partition.
Unsigned key-document writes are denied in every space, including personal
spaces, even to the path owner. Mutations of the reserved partition in existing
organization-directory trees are also denied. This does not install personal-org
creation or tree projection. `origin.author` alone cannot establish a key anchor. `daemon.UserKey.publish`
explicitly refuses with `USER_KEY_UNBOUND`. This reservation does not choose a
personal org or grant any reader/writer. The dispatcher confirmed #2078's naming
ruling at `4bee2117a` (§8.1): `personal-<userKey>`, with its long-name hash rule.
That input is used only in isolated admission tests, not production naming or
publication. Production publication remains blocked on #2078 implementation and
the approved authenticated publication integration.

Actual OIDC issuance, renewal, revoke, rotation/re-signing and publication are
not implemented here. CLI/IPC renew/rotate/revoke refuse without mutation. Local
verification of synthetic fixtures is not UK-CAS acceptance. Provider record
re-signing also awaits its unapproved R1 format. The binding fixture contains
only public synthetic issuer material and signed test documents.

## X1 local encryption core (not activated)

`identity.EncryptionKey.Store` is an in-process daemon custody primitive, not an
IPC or login API. It generates independent random X25519 keys; it never converts
Ed25519 keys or reads Tailcat/transfer recipient files. User keys are scoped by
`(OIDC subject, deviceUid)`; host keys by `deviceUid` only. A host constructor
rejects a non-null sub, so a login-owner change cannot change its key. Callers
must supply identity from trusted device context; accepting a string here does
not authenticate a device or a user.

Local storage is the same `identity/keys.sqlite`, one or more rows per locator, of which
one is current and published, where locator
is SHA-256 of the compact JSON array `[keyKind, subject, deviceUid]` (default
Python ASCII escaping). This is a local
storage locator, not a directory publication path. Privacy, capability and lock
checks reuse U1. Mismatched key pairs, unsafe files, and a moved file whose fields or
identity do not match are refused. Public keys use canonical
padded base64; local keyId is `x25519:` plus the first 32 SHA-256 hex characters.

The local record adds the machine fingerprint, creation time and
private key to the public fields `algorithm`, `keyKind`, `subject`, `deviceUid`,
`keyId`, `publicKey`, `state`. `algorithm` is `X25519`; `keyKind` is `user|host`.
`subject` is the exact OIDC `sub` for user keys and `null` for host keys. Neither
store reads records written with legacy field names; the destructive home
migration requires newly created records. `local` means local generation
succeeded, **not** that an anchor or recipient is trusted. `UNREADABLE` does
not generate or rewrite a key and schedules a local retry with bounded backoff.
Once the identity is readable, a step that keeps failing is retried at most three
times; the next daemon start or login tries again.
`ABSENT` keeps an existing key and warns once when the fallback fingerprint differs.
A `KNOWN` mismatch with any value other than this host's current fallback fingerprint
durably quarantines a local record. For a user encryption key, `ensure` may restore
it to `local` when a `KNOWN` reading matches the recorded fingerprint, deviceUid
and subject, and the existing storage and key-pair checks pass. Exchange requires
a `local` record. Quarantine preserves the existing private bytes and does not
implicitly replace or scrub the key.

Exchange returns raw X25519 shared bytes only to its in-process caller; it does
not export private-key bytes, derive a DEK, select HKDF parameters, or wrap a
provider value. It requires the exact expected local keyId and rejects invalid
or low-order peer keys. The caller must authenticate the peer separately. No
exchange operation is exposed to an agent or IPC. `revoke` is an unwired local
disable/scrub primitive, with an idempotent `revoked` tombstone; it is not remote
revocation and not a complete rotation workflow. Future orchestration must
complete rewrap/read-back before invoking destructive lifecycle operations.

Policy requires an owner signer for user declarations and a device signer for
host declarations. `signer_kind_allowed` checks this policy only; it is **not**
signature verification. No declaration schema, purpose/domain, signature format,
trusted lookup or publication service is implemented or frozen here. R1, U2,
R6/T7 and #2078 remain explicit blockers. The draft encryption fixture records
those blockers instead of providing a self-signed compatibility format. No
production wiring, CLI/IPC fields, errors, login behavior or existing signer
behavior changes in X1; it does not close PK-1/3/6.

Contract-Impact: additive, inactive U1 IPC/CLI and local storage contract;
X1 adds an in-process local core only, with draft declaration fixtures. U2 adds
local verification, an unavailable renew command/method and a deny-all reserved
key partition. OpenAPI and CLI surface are updated for renew.
Skill-Impact: new user-key CLI; installed mobe-ops skill must be synchronized by
its owner before release. This slice does not write user-level skill/config files.
