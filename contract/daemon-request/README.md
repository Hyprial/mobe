# Daemon request contract projections (A-03 skeleton)

`openapi.json` is generated from the daemon's pure `MethodSpec` declarations.
It is a **contract projection**, not a running HTTP gateway: A-03 starts no
server and the document contains no clock, home path, socket or live identity.

The internal `ping` request can opt in with `{"catalogReadiness":true}`. A serving
application adds a `catalogReadiness` object with boolean `onboarding` and
one boolean per registered HTTP readiness probe. These are the same in-memory
inputs that `daemon.catalog` uses. This probe omits the optional `storageHealth`,
`zenoh` and `forwarding` diagnostics. Ordinary pings and bootstrap responses keep
their original shape. The GUI checks the attached principal separately and
compares the probe, raw phase, epoch, version and node before reusing a validated
catalog. Missing readiness on a serving GUI binding requires a full lookup.
The GUI host also holds one internal `daemon.subscribe` stream per binding. While that
stream is healthy (a frame or heartbeat within 45 s, its last epoch and phase equal to
the view, not ended) and a probe or lookup made after it opened matched the view, it
stands in for this probe. It proves only that epoch, phase and readiness are unchanged;
call authorization, principal and contract pin are still checked as before.
The response headers are specified in the [HTTP contract](../http-request/README.md).

Regenerate and verify:

```sh
uv run python scripts/verify/dump_daemon_openapi.py --write
uv run python scripts/verify/dump_daemon_openapi.py --check
```

`auth.relogin` and `auth.logout` refuse a home with `identityMode: "casdoor"`
with `IDENTITY_SOURCE_UNAVAILABLE` and data containing `reason: "casdoor-retired"`
and `guide: "docs/guides/migration-casdoor-to-oidc.md"`. This refusal occurs before
an operation is accepted or identity artifacts are changed. Clients must initialize
a new home and sign in again following the [migration guide](../../docs/guides/migration-casdoor-to-oidc.md).
The same release removes `casdoorGroup` from `org.create` and `pending` from
`mobe login --json`.

Native Auth import provenance uses the existing `agent.provider.login` method.
The `agent.provider.auth.list` inventory was removed on 2026-12-10, and the
`agent.provider.logout` removal method was removed after it; both return
`METHOD_NOT_FOUND` and there is no replacement cleanup method. `importedAt` is a Unix millisecond value
from the registry clock, recorded after the complete native file set is installed.
The record stays in the existing Agent registry, outside the harness projection,
and binds the Agent entity token, home resource token, harness and file-set digest.
The daemon hashes at most 1 MiB per file and never returns credential contents,
paths or digests. Files larger than 1 MiB retain the
existing import behavior without provenance; a successful replacement clears any
old record and returns a null import time. Existing transport limits still apply.
Legacy files without a record, changed files, incomplete sets and crash residue
return a null import time.
Identical explicit reimports retain an already matching record; a replacement gets
a new import time. Explicitly importing legacy files creates a record of this new
import, even when the bytes match; merely reading or reusing them does not.
Agent home revocation clears the old incarnation's records in the same transaction;
authority rotation never carries provenance to a new incarnation.
Removal invalidates the record before touching files. An import
record failure is not successful login, even if the new files are already present.
`startupConfirmedAt` is the latest successful carrier response time for the current
import generation and unchanged file set. The carrier must select this Agent's
native authentication, and its admitted turn must complete with a nonempty reply.
Claude SDK native selection, Codex app-server file auth with an authenticated account,
and Pi RPC's explicit native DeepSeek selection supply this evidence. Other Pi
sources remain unknown. Key/environment grants, shared external
auth paths, readiness and unrelated replies never confirm an import. A true no-op
import retains the generation; replacement, removal, incomplete files and changed
Agent/home authority invalidate matching evidence, including delayed old turns.
The record survives daemon restart and exposes no digest, import ID, path or content.
Null means no matching evidence, not failed authentication or an Agent that never ran.
Both timestamp fields are positive integer Unix milliseconds or null. Import,
confirmation and rollback writers reject zero, negative, boolean and non-integer
timestamps before changing the record. Inventory exposes an invalid stored
confirmation as null; an invalid stored import time also prevents capturing or
publishing a confirmation for that record.

`x-mobe-methods` is the complete declared catalog (including methods that
are not HTTP-exposed). `paths` contains only `http_exposed=true` methods, one
`POST /daemon/request/<method>` projection each. `daemon.catalog` is the read-only
authority the HTTP entry consumes at runtime; it is catalogued with
`httpExposed=false` and has no path.

`httpBinding` (catalog entry and `x-mobe-http-binding` path extension) is a
**transport binding**, not an authorization claim. An explicit binding names the
HTTP identity mode/selector parameter and the readiness probe key. A declaration
with `http_exposed=true` but no explicit binding is still eligible for the
projection and receives the default no-selector binding (`identity.mode=none`);
that never infers a caller from a business parameter. Runtime routing additionally
requires an admitted audience and mode. The daemon checks session and domain authorization.

`daemon.subscribe` is a read-only `server-stream` method. POST a JSON object, the current
catalog digest and `Accept: text/event-stream`. The host injects the principal.
Use `{}` for catalog changes alone or select one history document with `conversationId`.
For a human chat awaiting its first document, `directPeer` accepts one canonical remote
user URI. The selectors are mutually exclusive. Bootstrap accepts only `{}`.
The daemon pins the operator’s active user address and login generation. A local interaction
commit for that pair signals `reset` with `reason=resync`. This notice contains no document
identifier, message, identity or membership information. A binding change ends the stream.
Reconcile via `conversations.list` and switch to the document scope once available.
History reads still require their own authorization.

A dedicated local IPC request sets `serverStream` to `true` and
receives newline-delimited envelopes with the same ID and version. The GUI host's own
stream also sets the envelope key `internal` to `true`. It is admitted from four internal
slots that do not count against the 32 public ones; any other value is `INVALID_ARGUMENT`,
and HTTP and mobile streams never carry it. A change of catalog readiness within one epoch
and phase ends every stream with a terminal `catalog` notice. Each carries one `result`
or `heartbeat: true`. Before admission the ordinary error envelope applies. The HTTP 200
schema describes one event. The first event is `reset` with `reason=open` and `seq=1`.
Subsequent `history`, `catalog` and `reset` notices have consecutive sequence numbers and
carry the daemon epoch and phase. A subscription that sends the optional boolean `agents: true`
also receives `agents` notices of exactly `type`, `seq`, `epoch` and `phase` when a row of
`agent.list` changed; reread `agent.list`. They are non-terminal and coalesced, and carry no
agent data. Without the parameter, or with `false`, none is sent and the sequence stays
contiguous, so a decoder that does not know the type is never sent one. Only a caller that
may use `agent.list` receives them: bootstrap and mobile streams never do, whatever they send.
The daemon tracks agent changes only while such a subscription is open; the first one waits,
bounded, for a baseline before its open event. The optional boolean `groups: true` works the
same way for conversations visible to the caller and is requested separately from `agents`.
A `groups` notice of exactly `type`, `seq`, `epoch` and `phase` tells the caller to reread
`conversations.list`. It covers group appearance, removal, name, member count and the caller's
membership, plus changes to the set of visible direct conversations with people or Agents.
The first visible record in a new direct conversation triggers a notice after local commit or
replication. Later messages in that conversation do not. No conversation id or content is sent. A `reset` also stands for any
`agents` notice still waiting, so reread the directory on `reset` as well. It never stands for a
waiting `groups` notice, which still follows. Reread the conversation list on every `reset` except
`reason=resync`, which speaks of the open conversation only. Only a caller that may
use `conversations.list` as the local owner receives them: bootstrap and mobile streams never
do, whatever they send. `: ping` comments have no sequence number. Read history
again after reconnect. A notice never confirms a write. See the [wire and lifecycle rules](../../docs/design/gui-sse-2026-12-18.md).

For `conversations.list`, `recordAvailable=false` means the list may be incomplete.
It can contain heads from readable records, including conversations known only through
replication, as well as local queue data. A refresh can add these heads but cannot
infer removal from an absent row. For direct `conversations.history`, a false flag
means the requested record could not be read and the local queue alone supplied that page.

 Error responses are a typed
`oneOf` over the method's declared domain codes and their `data` schemas.
Error declarations accept uppercase underscore codes and the shipped OrgFS
lower-kebab convention. Migration preserves their wire spelling; mixed-case,
whitespace and other separators remain invalid. `org.join` declares the
join error vocabulary, including the typed legacy OrgFS details map.
No undeclared error is accepted.

### External Agent communication

A local operator prepares a binding with `agent.connector.prepare`, confirms it through
`agent.start`, and can inspect or revoke it with `agent.connector.status` and
`agent.connector.release`. The [v1 contract](external-connector.md) separates these
local controls from the eight signed member actions on the fixed communication
program. The host keeps execution and wake authority. No production host has passed
admission yet. Old external registration remains retired.

`agent.start` may carry the optional `expectedAgent`, `expectedCwd` and
`expectedStopped` fences when a directory editor is starting a row it just read.
The daemon validates these values against the current Agent incarnation, working
directory and stopped state before it mutates durable launch intent. A stale
incarnation or directory returns `AGENT_VERSION_CONFLICT`; a running member
returns `AGENT_ALREADY_RUNNING`. Omitting the fields preserves the existing
start semantics. The fences are preconditions for the exact row read by the
caller and do not grant launch authority.

If a stopped retained member has a saved session and the caller omits
`sessionRef`, the daemon checks that the saved session is still usable and
requires the lifecycle receipt to return the same session reference. It refuses
an unusable or replaced session rather than silently opening a new one.

### Agent visibility in an organization

`agent.org.list {name}` returns the Agent ID and the owner's active organizations
with their display names, space IDs and listing preferences. `agent.org.remove`
and `agent.org.add` take `{name, org}`, where `org` is a display name or a
`spaceId`. A repeated mutation returns success with `changed: false`. A name
shared by several organizations returns `INVALID_ARGUMENT` with the candidate
space IDs. Clients with a selected organization should send its `spaceId`.

Before loading candidates, the organization owner's management page requests
`org.list {includeSelectionRevision: true}`. The response adds an opaque
`selectionRevision` from the start of the read. A change to the current
organization invalidates the revision, including a switch away and back.
The selected directory may belong to another organization. A revision
confers no authority and is valid only for the current daemon and home.

The page compares the revision again before confirmation. It sends
`agent.org.add` with the exact local Agent URI in `name`, the original
`spaceId` in `org` and the optional `management` condition. That object
requires `orgId`, `agentId` and the original `selectionRevision`. The daemon
checks the revision, target organization, owner, account, device and live
Agent registration through the file replacement. A stale revision, changed
target or lost authority returns `CALLER_NOT_AUTHORIZED`. If directory sync
fails after replacement on either add or remove, the daemon still schedules
a refresh and reports `SERVICE_UNAVAILABLE` with `retryable: true` and
`outcomeUnknown: true`. Read the original listing to check the result.
Never automatically repeat the write. Personal listing settings omit the
management condition and retain the existing membership rules.

These requests act only on an Agent in this device's registry and require a
local operator: any local process of the same system user, including an Agent
session ([d-agent-acts-as-user](../../docs/reference/decisions.md#d-agent-acts-as-user)).
Other origins return `LOCAL_OPERATOR_REQUIRED`.

The registry alone decides whether the Agent is local. For an Agent that is not
in it, the daemon looks for a hint in the organization lists visible on this
device. If they show the Agent on another device of the same owner, the request
returns `AGENT_NOT_ON_THIS_DEVICE`, otherwise `AGENT_NOT_FOUND`. The hint is
best effort: an Agent whose list has not synced yet, was removed from every shared list, or belongs to no
shared organization, returns `AGENT_NOT_FOUND` although it exists elsewhere.
When exactly one device matches, `data.deviceId` and the message identify it.
Several matching devices produce a generic message with no error data. The lists
carry no device display name.

A mutation without active membership returns `ORG_SPACE_NOT_JOINED`. Unreadable
or unadopted transfer settings return `SERVICE_UNAVAILABLE` with `data.retryable`
set to `true`. Success confirms local persistence. Publication happens
asynchronously, and existing conversations and full-address delivery remain
available.

### Interrupted explicit organization join

If `org.join` joins the directory space and is
interrupted during the ACL space join, retry the same unexpired invitation
on the same device. The daemon checks the invitation payload and device
against the saved attempt and verifies that the original directory membership
is still present and the ACL space is missing. It then continues with the ACL
join and the remaining workflow steps. Once the ACL space has joined, the
consumed invitation returns `INVITE_CONSUMED` on replay. A previously consumed
invitation requires a saved matching attempt to be eligible for this retry.

### Organization mailbox creation refusals

`org.invite` with `verifyAccount=true` and `org.request_policy.set` with
`accept=true` may need separate mailboxes. An issuer refusal to create one
because the account has reached the open mailbox limit is reported as
`ORG_MAILBOX_LIMIT_REACHED` without data (HTTP 409, `dispatch=dispatched`).
An existing mailbox can still be used. A time-based creation limit is
`RATE_LIMITED` with a positive `retryAfterMs` value (5000 ms if the issuer
does not provide a positive delay). Neither refusal issues a link or opens
requests. Both methods keep `retry=never`. No mailbox addresses, credentials,
or remote response bodies are returned with these errors.

Before it reports the open mailbox limit, the daemon closes one of this home's
invitation mailboxes whose last invitation expired at least an hour ago and
repeats the create once.

Any other mailbox failure of these two methods, and of `org.request_policy.set`
with `accept=false`, is `SERVICE_UNAVAILABLE` with `{phase, reason}`:

| `phase` | Failing part | `reason` |
| --- | --- | --- |
| `discovery`, `token`, `mailbox` | a request to the issuer | `timeout`, `unreachable`, `refused`, `invalid-response` |
| `local-state` | mailbox records or locks on this device | `unavailable` |
| `daemon` | an unexpected error | `unexpected` |

Both fields are closed vocabularies. The daemon logs the same pair as
`org.mailbox.failed`; an unexpected error adds only its class name. The data is
absent when the mailbox service is not configured or network access is disabled.
`AUTHORITY_UNREACHABLE` no longer covers an issuer failure.

If the membership service times out during `org.invite`, the daemon returns
`MEMBERSHIP_SIDECAR_TIMEOUT` without data (HTTP 500, `dispatch=dispatched`).
The service's internal operation and timing details stay local. The caller
cannot assume that no link was issued. Check the outcome before another
submission. The invitation dialog allows closing without resubmission.

### Local forwarding failures

`FORWARD_PROTOCOL` means that the daemon could not complete the work through
its local forwarding component. What it covers depends on the method:

- `network.exposures` and `network.modelGateway`: the saved exposures cannot be
  read or have an unsupported format.
- `org.delete`: the sidecar was overloaded, exited, closed its pipe, sent an
  invalid reply or reported an unspecified failure. A membership command that
  the sidecar does not answer in time is `MEMBERSHIP_SIDECAR_TIMEOUT` instead.

The code does not tell these apart. A client must not treat it as a version
mismatch or as proof that a retry will succeed.

### Organization actor wait timeout

`org.create`, `org.delete`, `org.invite`, `org.join`,
`org.leave`, `org.network`, `org.remove`, and `org.repair` can return
`ORG_ACTOR_TIMEOUT` when an organization actor accepts a command but does not
complete it within the caller's wait budget. The error data is
`{"timeoutSeconds": <positive number>}`. When exposed over HTTP, the error
uses status 504 with `dispatch=dispatched` because the daemon returned a typed
reply. The command may still run or already have made changes. Check the
operation's current state before deciding whether to submit it again.
`ORG_ACTOR_TIMEOUT` is part of the frozen IPC error code set (负责人 2026-12-05 批准).

### Model-gateway exposure with a PROXY preface

`network.expose` returns `MODEL_GATEWAY_PROXY_UNSUPPORTED` when `kind` is
`model-gateway` and `proxyProtocol` is `v2`, including when `proxyProtocol` is
omitted and takes its `v2` default. The refusal comes before the forwarding
sidecar is called, so nothing is exposed and no exposure record is written.
Retry with `proxyProtocol: "none"`. The error carries no data.
`MODEL_GATEWAY_PROXY_UNSUPPORTED` is part of the frozen IPC error code set
(owner 2026-12-08 批准).

### Explicit recovery of a held worker

`workflow.worker.restart` is an IPC-only owner operation on one graph-owned
worker. It does not automatically retry work. On a held workflow, it may rearm
the relative timeout of a failed request that expired in the scheduler or
inbox. A recorded worker failure does not qualify, even when its reason text
matches the system expiry reason. An unfinished task keeps a live deadline.
Completed and cancelled work stays intact.

The daemon checks the roster and the affected deadlines. Before rearming
expired requests it also verifies the original specification and the current
Agent against the worker receipt. A missing or changed identity returns
`WORKFLOW_WORKER_RECEIPT_MISMATCH` without resetting the tasks. A mismatch
at launch instead records a launch failure for the pending operation.
A launch observation missing a previously pinned token also fails this check.
An expired absolute deadline, a
passed parent limit or an expired task without a verifiable relative budget
returns `WORKFLOW_DEADLINE_EXPIRED`. An inaccessible or altered specification
returns `WORKFLOW_ARTIFACT_UNAVAILABLE` or `WORKFLOW_ARTIFACT_CHANGED`.
A closed graph returns `PAC_GRAPH_CLOSED`.

For a rearmed task, the old clock is removed and the journal records a
`workflow_changed` event with state `pending` and reason `pac:deadline-rearmed`.
The old request loses its authority. Worker readiness and the replacement
intent change in the same transaction. The next eligible request gets a new
ID and one clock, capped by its parent. A running graph may still be waiting
for that request.

### Missing Agent runtime executable

`agent.start` returns `HARNESS_BINARY_MISSING` when a fresh Claude, Codex or Pi
launch cannot resolve its executable on the daemon's `PATH`. This replaces
`INVALID_ARGUMENT` for that specific refusal; malformed parameters keep their
existing codes. The check runs before Agent record or durable launch intent
mutation and does not automatically install programs, change `PATH` or retry.
It also applies to an existing Agent without a saved executable command.
Existing pinned launch commands keep their current resolution and failure path.

The error has no data payload. HTTP keeps its redacted generic message, with
the declared code and `dispatch=dispatched`; GUI maps the code to an installation
and daemon `PATH` hint without displaying raw backend error text or local paths.
A missing HTTP reply remains an unknown outcome and is never automatically retried.

### Agent directory and home census

`agent.home-census` reports home and configuration facts for supported agents.
Agent, target and process results no longer include `hosted` or `hostedBy`.
A retired hosting marker reserves its original name on disk. It is excluded
from the directory and census. The old row cannot be used to create a new
local identity. An `agent.get` lookup returns `AGENT_NOT_FOUND`. Creating an
agent over the reserved row returns `INVALID_ARGUMENT`.

The `agent.grant.check` and `agent.grant.visibility` simulations reject the
removed `scenario.hosted` parameter. Visibility results omit `hosted`.
Neither simulation authenticates an actual caller.

### Organization content reads

The guest-only refusal `ORG_CONTEXT_NOT_AUTHORIZED` has been retired from
the IPC registry, request declarations and HTTP mappings. The `org-context`
grant remains available for hypothetical checks. A caller presenting a
session to `orgfs.ls`, `orgfs.stat`, `orgfs.read` or `orgfs.export` must still
own that session. The daemon rejects stale or superseded sessions before
reading content. Organization membership and file access rules still apply.

### Confirmed Agent destruction

`agent.destroy.preview({name})` and `agent.destroy({operationId})` are a paired
confirmation surface. Execute accepts only the operation ID; the former
name-based execute payload is rejected on both IPC and HTTP. The CLI keeps
`mobe agent destroy NAME`, but always obtains a preview first, including with
`--yes` (which only omits the interactive prompt).

A preview expires after 300 seconds and belongs to one daemon epoch, caller,
transport session, and Agent entity token. The admitted GUI view session narrows
this binding; a body-supplied identity is not authority. Any local
caller may confirm, an Agent session included; another origin is refused (see
below) and the worker relay allowlist is unchanged. Private IPC relies on
socket OS access: it does not prove a human issued the call.

Execute reuses the existing destroy reservation, verifies the entity token and
observed home token, adapter bindings and routine registration IDs before
effects, and claims the preview once. A completed result (including a terminal
failure after claim) is retained for readback/replay within that registry. Unknown outcomes are not
retry instructions; clients inspect the Agent before explicitly requesting a
new preview. Restart invalidates outstanding operation IDs.

The preview describes stopping the Agent, removing its home and bindings,
removing bound routines, and discarding pending messages. Workspace counts and
pending-message counts are observations, not frozen snapshots. This does not
purge consumed message history or create a composite filesystem version.
Missing-Agent recovery remains an internal cleanup path, not name-based public
execute. GUI cancellation sends no execute request.

While a confirmed deletion is in progress, the Agent's row in `agent.list` and
`agent.get` carries `status` `deleting`. Clients show it as `正在删除` ahead of
`runState`; `runState` is not rewritten, and `--json` keeps the daemon's answer.
The `status` property remains an open string, so this value adds a state rather
than narrowing an enum. Both destroy methods may refuse with
`ROUTINE_UNAVAILABLE` when the Agent's scheduled tasks cannot be read: the
deletion does not complete instead of treating an unreadable list as no
routines. When a stopped deletion is continued, earlier steps may already have
run, so this refusal does not mean that nothing was deleted. The
`AGENT_EXISTS` and `TARGET_UNRESOLVED` refusals are declared here too. When a
caller passes `expectedRegistrationId`, the removal is reserved only for that
routine registration, so a task re-added under the same name is not removed by
a deletion that confirmed the old one.

### Local operator topology

Every process that reaches this home's private IPC socket is the local
operator, an Agent session included (#1637). Socket OS access admits only the
same OS user, so neither the peer's place in the process tree nor `actor`,
`sessionRef` or `onBehalfOf` changes admission. A method with a closed
parameter schema still answers `INVALID_ARGUMENT` for a field it does not
declare. A request from any other origin (a worker relay, another member or
device) receives `LOCAL_OPERATOR_REQUIRED`; retrying from there cannot succeed.

Methods under this rule: `user.provider.*`, `agent.model.configure`,
`agent.model.status`, `agent.model.cancel`, `doctor.model-catalog`,
`agent.secret.provider-list`, `userKey.*`, `user.device.*` (pairing and
receiver votes included), `user.profile.*`, `message.member_delivery.retry`,
`daemon.proxy.*`, `autoupdate.check`, `autoupdate.configure`, `config.get`, and every method that
confirms through the daemon preview protocol (`agent.destroy.preview`,
`agent.destroy`, `agent.reset.preview`, `agent.reset`,
`management.adapter.remove.preview`, `management.adapter.remove`). Each
declares `LOCAL_OPERATOR_REQUIRED`.

Three answers differ. Opening `daemon.subscribe` from a peer that is not this
user answers `SENDER_NOT_AUTHENTICATED`. The phone listener answers
`METHOD_NOT_FOUND` for a method outside its allowlist, before this rule.
Member terminal attach also refuses, with `LOCAL_OPERATOR_REQUIRED`, a process
inside a member terminal: a terminal attached to itself would loop.

### Main Agent and Agent reset

Each logged-in device has one main Agent: an ordinary visible Agent the daemon
creates for the owner (decision `d-main-agent-impl`, #1518). Every row built by
`agent_status_row` (`agent.list`, `agent.get`, `agent.create`, `agent.rename`,
harness-args and admin results) carries a required boolean `main`; it is
`true` on that Agent only. The daemon owns the marker: `agent.create` and
every edit neither accept nor clear it, rename keeps it, and `Agent.to_json()`
(the durable, teleport and landing payload) never carries it, so an imported
record cannot claim it. At most one Agent per device is main.

Creation. On startup of a home with a committed owner, before `agent.list` is
served, the daemon creates the main Agent if no Agent carries the marker. It
is named `mobe`; when a user's own Agent already uses that name the daemon
uses `mobe-2`, `mobe-3`, … and leaves the user's Agent alone. It never adopts
an existing Agent. A failed attempt is logged, startup continues and the next
`agent.list` retries; until then the list has no `main: true` row, which a
client renders as a retryable read error, not as a placeholder card.

No harness. The fresh main Agent and an Agent after `agent.reset` are in
exactly the state `agent.create {name}` without harness, provider or model
produces today (measured on dev `f18af14059b`):

- `agent.list` row: `preferredHarness`, `lastHarness`, `provider`, `model`,
  `harness`, `runtime` and `sessionId` are `null`; `status` is `"offline"`;
  `runState.state` is `"unknown"` (reason `source-unavailable`).
- `agent.cell.get`: one member with role `harness` whose `ref` is the Agent's
  own address, no `cell.entry`, and no `cell.members[<ref>].kind` or `model`
  (`params` is `{}`); the snapshot member has `kind: null`.
- `message.send` from the owner to it is accepted (`accepted: true`,
  `queued: false`) and held as a pending inbox message until a harness starts;
  it is not refused.
- `targets {kind: "agent"}` lists it as a deliverable chat target
  (`status: "offline"`, `deliverable: true`, with its `agentId` and
  `displayName`), so a client opens its conversation by `targetUri`.

Setting a member kind or model with `agent.cell.update` changes no
`agent.list` row field, so the row alone cannot say a harness was chosen. A
client shows 「给 mobe 选一个 harness」 when the row's `preferredHarness` is
`null` and `agent.cell.get` gives no `kind` for the entry member (or, without
`cell.entry`, for any harness member). The examples carry this state: the
`agent.list` case `with-main-agent` (the Contract Mock default; every row
carries an `agentId`, which a client uses to recognise the main Agent's
conversation), the `targets` case `deliverable-agent` (the main Agent row
first) and the
`agent.cell.get` case `main-agent-no-harness`; `two-harnesses-no-entry` is an
Agent with two harness members and no entry, which cannot start until one is
chosen.

Undeletable. `agent.destroy.preview` and `agent.destroy` refuse the main
Agent with `MAIN_AGENT_UNDELETABLE`; PAC GC skips it with the same code.

Not movable (#1570 MD-G7). `teleport.run`, including its `dryRun` plan,
refuses the main Agent with `MAIN_AGENT_NOT_MOVABLE`: the main Agent belongs
to its device. Other Agents are unaffected.

By agentId. A client that names an Agent by the `agentId` its `agent.list`
row reports gets the same answer as by name; the examples carry `-by-agent-id`
cases for the main Agent (`agent.cell.get`, `agent.reset.preview`,
`agent.destroy.preview`), for `pair` and for `worker`.

Reset. `agent.reset.preview({name})` and `agent.reset({operationId})` are a
confirmation pair with the same binding and replay rules as destruction
(300-second preview, one daemon epoch, caller, transport session and Agent
incarnation; execute accepts only the `operationId` and answers
`PREVIEW_STALE` when the Agent changed, or when a reset would now remove other
items than the preview listed). Execute checks the removals again after stopping
the runtime. When the cell changes before the write, it reads and compares again:
other edits are kept, changed removals return `PREVIEW_STALE`, and so does a cell
that keeps changing. The preview lists `clears`
(`harness`, `modelBindings`, `cwd`, `launchSpecs`, `harnessArgs`,
`preferredHarness`, `provider`, `model`, `lastHarness`, `lastSessionId`,
`runtimeCapabilities`), led by `customDeny` and then `customAllow` when a
harness member has tool rules other than the defaults the daemon seeds.
Clients show the list in this order: a harness chosen after the reset runs with
the default rules, so a lost custom `deny` must be seen first. The default
`deny` rules do not apply to the main Agent: they are ignored in this
comparison, and after a reset it has no `deny` rule at all. Preview and
result name the extra harness members in `removedMembers` (empty when there are
none); `cell.entry` counts as part of the default harness. The preview also lists `keeps`
(`address`, `displayName`, `avatar`, `memory`, `conversations`, `groups`, plus
`adapters` when the Agent has a connected platform and `main` for the main
Agent only), and whether the Agent is `running`. Preview
and result carry `displayName` as `agent.list` does: `null` when none is set.
Execute first checks what a later step would fail on: that the cell update is
valid and the organization source reachable, and that the Agent's workspace is
private and holds its own Git repository. A refusal (`INVALID_ARGUMENT`,
`ORG_SOURCE_UNREACHABLE`, `AGENT_HOME_ACCESS_FAILED`) states the reason, changes
no setting and leaves the `operationId` usable until it expires. A workspace
refusal names no host path or file; those details are in the daemon log.
It then stops the runtime and removes launch specs, rechecks the cell removals,
clears stored model bindings, and resets the cell using the same cell revision
as the last recheck. The fresh cell has one harness member named by the Agent
address, no `cell.entry`, and no harness kind, model or tool rules. Extra harness
members are removed; adapter members stay with their data and connections, as
do other cell params such as the responsibility. Finally, reset clears the
listed record fields, including the runtime facts a launch wrote into
`capabilities` (`harness`, `interactive`, `provider`, `model`, `tier`,
`proactive_send`, `tool_injection`, `updated_at_ms`); `cwd` returns to the daemon's
default workspace for that Agent. Reset is open to every ordinary Agent; the
owner's user agent is refused with `USER_AGENT_IMMUTABLE`.

### HTTP-only parameter constraints

`HttpBinding.params_constraints` optionally exports `httpBinding.paramsConstraints`.
It narrows only the HTTP request body; `paramsSchema` remains the IPC authority.
Use `{type: "object", properties: {...}, required: [...]}` to require a stable
HTTP business key while retaining optional legacy IPC parameters and handler
errors. Constraints may only name declared, non-host-only properties. Property
rules intersect the original schema using `allOf`; they cannot relax its types
or additional-properties policy. Constraints must be inline (no references).
Declarations must add a new required field or a validation assertion: empty,
annotation-only, and obviously repeated/weaker rules are rejected. Formats known
to the default `jsonschema.FormatChecker()` are executable assertions, matching
the embedded HTTP app and Contract Mock; unknown formats remain annotations. Schema
`pattern` anchors follow ECMA-262: `$` matches only at the end of the value,
not before a trailing line feed. Exported
HTTP examples use that same format checker. This guard is not a general JSON Schema
implication solver; arbitrary equivalent combinators are not proved distinct.
The safety guarantee is the `allOf` intersection: an HTTP constraint cannot
broaden the original allowed inputs. Method owners must still demonstrate the
intended restriction with accepted and rejected request examples.
Host-only fields are still removed before browser validation and injected only
by the authenticated HTTP host according to the identity binding.

`project_http_params_schema` in the kernel public API is shared by OpenAPI export
and request-http catalog assembly. Invalid constraints fail assembly; rejected
requests are `INVALID_ARGUMENT` / `not-dispatched`. Constraints affect declaration
and HTTP digests, so changing them requires rebuilding the GUI host's catalog
snapshot on restart and handling the client's catalog pin. The projection
preserves the method's retry policy.
Non-invalid-params examples must satisfy the narrowed HTTP schema; Contract Mock
and generated clients consume this same projection. Legacy IPC-only success
examples that omit an HTTP-required field must not be published as HTTP success.

`message.send` over HTTP requires a single recipient in `to`, either a canonical
agent URI or a verified remote member's `user:u.<sub>` address under
[UC11](#bound-uid-recipients-uc11). It requires a nonblank `message` and
`summary`, a 22-128 character URL-safe
`idempotencyKey`, and a nonblank `conversationId` only when the caller names one
(optional since 2026-11-18, see below). Its invalid-params example proves the HTTP-only
rejection while handler tests pin the unchanged raw IPC compatibility and
idempotency behavior. The registered HTTP write uses `retry=never`: a lost
response remains `dispatch=unknown` and is recovered by `message.send.key_lookup`,
never by an automatic resend. Generated clients and Contract Mock consume the
same projected schema.

`targets` builds an organization's agent rows from the agent cell documents in
its directory space that pass the writer check, against the members and devices
read on each call. During the transition from the per-device
`agents-<device>.json` lists, a cell written by a device on an earlier version
is listed only if that device's list also names it, and an agent known only
from such a list is still listed. A retired cell is never listed.
`orgDirectoryStatus` keeps its three values:

- `unavailable`: the space, its members, its devices or its cells could not be
  read. None of that organization's agents are listed.
- `partial`: the organization's writers are not confirmed, or were carried over
  from an earlier check; a current member's document has not arrived or failed
  the check; two owners claim one agent id (neither row is listed); a device has
  no agent cell; an agent is known only from a per-device list; the first scan
  has not finished; or no other replica is online to compare with. "No agents
  on this device" and "not synced yet" look the same, so both are `partial`.
- `ok`: none of the above.

A standalone `targets` read has a 45-second deadline. The daemon verifies
membership across the available organizations, which can take several
network round trips. The GUI keeps other requests responsive during
discovery and rechecks the session owner and daemon epoch before using
the result. The generated client allows 55 seconds including its transport
margin. Direct IPC uses the declared deadline unless given an explicit
timeout or `MOBE_IPC_ROUNDTRIP_SECONDS`. The pre-send check below uses
the remaining send budget.

The HTTP `message.send` deadline is 90 seconds. A remote member's directory
check and the send share that deadline. This allows for roster reads during
admission and route selection, plus time for local processing. The server
rechecks the binding before dispatch and passes only the remaining time to
the daemon. With the binding unchanged, a failed directory read (including a
read timeout) or an unverified target returns `TARGET_UNRESOLVED`. A budget
already exhausted before the check or after a successful check returns
`HTTP_TIMEOUT`. Both cases have `dispatch=not-dispatched`. The generated
client defaults to 100 seconds including the standard transport margin.
Direct IPC also uses the declared 90 seconds by default, unless the caller
specifies a timeout or sets `MOBE_IPC_ROUNDTRIP_SECONDS`. A missing receipt
never authorizes a second write.

`message.send` conversation attribution (2026-11-17): a `conversationId` the
caller passes is used verbatim for every target. When the caller passes none
(over IPC, and over HTTP since 2026-11-18), each target's message
belongs to the default conversation of the stored sender and that target. Its
id is derived from one key per end, is the same in both directions, and has
the form `dc.` plus 26 lowercase base32 characters. An id-form agent address
(`agent:<owner>:<machine>:a.<id>`) is keyed by its `a.<id>` alone, so the
conversation does not move when the agent's owner or machine segment changes;
every other end (name-form agent, `user:`, `adapter:`) is keyed by
its canonical address. For an owner message the stored endpoint is defined by
the [public recipient contract](#owner-messaging-versions). Historical rows
keep the address used when they were stored. An agent on another machine
addressed by its registry-minted ID remains an ordinary agent. The derived id replaces the
random id an omitted `conversationId` used to produce, so repeated sends
between the same two addresses share one conversation. Each `deliveries` entry
carries the `conversationId` its message was stored under. The top-level
`conversationId` is the explicit id when one was passed and otherwise the
first target's, so for a single-target send the two agree. The delivery field
is optional in the schema: a result relayed from a daemon older than this
change omits it. The derivation is
`endpoint_key` and `default_conversation_id` in
`mobe.core.domain.messaging.conversations.ids`; clients must
read the id from the response and must not re-derive it.

Over HTTP the host injects `user:<owner>` through the
`local-owner-user-selector` binding. It refuses a browser-supplied `from`,
`actor`, `sessionRef` or `onBehalfOf` before dispatch, even if the supplied
identity matches the operator. An HTTP `conversationId` that is present stays
nonblank-string-only and is used verbatim, as before. `message.send.lookup`
still takes the original `conversationId` as a selector, so a caller that
omitted it and lost the response reconciles with `message.send.key_lookup`
(the `idempotencyKey` alone), whose accepted result returns the stored
`conversationId`; a caller that has the send response uses the returned id.

### Owner messaging versions

In this release, public sends to the local owner use a **bound UID recipient**. The display-name rules below describe older installations.

A deployment switches Routine and PAC producers, public Messaging and owner
Agent provisioning in the same release. The daemon selects the contract
from the installed version. An old request does not select old behavior on
a daemon that has switched. Use the [cutover guide](../../docs/guides/user-cell-manual-cutover.md)
to reconcile outstanding operations before replacing a deployment.

#### Bound UID recipients (UC11)

For an HTTP direct message to a person, take the stable `uidRef` from the
[verified organization member](#verified-organization-member-identity) and
prefix it with `user:`. The UID is `u.ou_` followed by 16–64 lowercase hex
digits or `u.` followed by a lowercase hyphenated UUID. Display names and
owner labels cannot select a recipient. Malformed addresses or multiple
recipients return `INVALID_ARGUMENT` before dispatch.

Before forwarding each such write, the HTTP host reads `targets({kind:"user"})`
through the same admitted daemon binding, within the original request budget.
Exactly one row must identify the recipient. Its `actor` and `targetUri` must
both equal the requested address, with `targetKind: "user"`, `status: "unknown"`,
`deliverable: true` and a nonempty list of organization IDs in `orgs`.
Missing, ambiguous or unreadable evidence and the local `local-inbox` row
yield `TARGET_UNRESOLVED` with `dispatch: "not-dispatched"` for the write.
The mobile RPC profile keeps its existing agent-only direct recipient rule.

The daemon independently verifies the current shared organization and
admitted devices at send time. A remote direct message uses the durable
in-app path. An unverified recipient cannot fall back to an external push.
Acceptance records local custody. A transport acknowledgement confirms
receipt by the destination inbox. Each participant opens history using
the document ID from their own `conversations.list` and uses the listed
`legacyConversationId` for a subsequent send.

For messages the signed-in operator sent to another person, a visible
`conversations.history` entry can include `deliveryReceipt`. A value of
`delivered` confirms receipt by the other person's device. It says nothing
about whether the person has read the message. A value of `expired` means
the delivery TTL elapsed without confirmation. Local acceptance alone is
insufficient. Show delivery as unconfirmed if the field is absent.

An entry of a conversation file also carries `states`, one item for the other
end of a private conversation or one for each Agent a group message mentions,
and `reactions` when there are any. A state without a basis stays at the one
before: `saved` means no more than saved on this device. Entries of other
conversations have neither field.

When an Agent was interrupted in a message, the Agent that sent it gets a row in
`message.pending.list` with an ID of its own. `origin.interruptedMessageId` is
the ID of the original message, there and in `message.read_body`. The row can
come again after a restart, with both IDs unchanged; show it once.

The daemon checks the current page against local sender copies and terminal
records in one read, up to 200 entries. It matches the original send
conversation, endpoints, message, operation key and payload. Pending, missing,
inconsistent or unavailable evidence leaves the field absent. A local edit
also drops the field because the receipt covers only the original message.
The field is absent for incoming messages, groups, Agents, adapters, delegated
reads and signed-out users. Rereading the tail can update an existing entry
without a new message. History reads initiate no delivery, remote query or
resend. `message.status` remains IPC only.

A registered, authenticated Agent may use `message.send` over IPC to open or
continue a private conversation with a remote canonical UID. The caller
must be the publishing Agent or its verified entry member. The daemon checks
the Agent publication and both current seats in the same organization.
An unverified author or route is refused. Use `message.reply` for an original
pending request. Passing `replyTo` on a proactive Agent send to another user
returns `MESSAGE_REPLY_UNAVAILABLE`. An explicit conversation ID grants no
access. The [direct transport](../sidecar-tailcat/dm-messages.md) retains
the Agent as author, queues the original once and makes no platform copy.
An older or unavailable receiver may leave the send pending.

For a session send to a user without an explicit key, current CLI and MCP
clients allocate an opaque IPC request ID in the `dm1.<uuid4>` namespace.
The daemon uses the same implicit key on reconnect. A worker relay still
binds its key to the actor, session, daemon epoch and request ID. For an
admitted remote Agent send, an existing local submission receipt takes
precedence. A new implicit direct operation does not depend on a legacy
platform status query. Older request IDs, recorded operations and explicit
`idempotencyKey` values (even with that prefix) retain the prior receipt
checks. An explicit key for a remote Agent-to-user send must be a nonblank
string. Invalid keys return `INVALID_ARGUMENT` before queuing or sending.
The request ID grants no authority.

Over IPC, `message.send` to this node's bound `user:u.<sub>` still records
the canonical recipient in the durable inbox. `accepted` and `queued`
describe local custody. A legacy user Agent cannot act as a fallback route.
A `role` on a user target is refused with `DISPATCH_ROLE_MISMATCH` before
any target receives the message.

A bound sender Cell can also post a platform copy. Its emitting member's
`user` connections select the targets; when the Cell has no `user` connections,
its adapter members use their configured default routes. Adapter-originated
messages do not go back out. An unreadable binding or a missing route is not
permission to choose another chat. `pushed: true` and `via: "cell"` mean that
at least one text post succeeded. `pushCode` reports an incomplete copy;
`SUBMIT_OUTCOME_UNKNOWN` means a post might have landed. Local custody is
unchanged in either case.

For a direct operator send, if the serving daemon has an
admitted receiver roster, its explicitly selected **local** device can post the copy
(`via: "selected-device"`). A gateway default alone is not a selection.
The device, named route, current local key and committed User Cell must match
the receiver installation. Local copy admission uses the device handoff fence;
unknown platform outcomes keep an operation outstanding. Before each text or
attachment post the daemon checks the current login generation and admission.
An interruption leaves confirmed posts in the receipt and does not repeat them.
If the sender lost its result after the local receiver committed it, replay can
read that receiver's original receipt without making another platform request.
Without a current roster, new copies are not admitted. No local path or
attachment bytes are sent to another device.

On IPC, a nonempty `resourcePaths` is admitted only for the bound local UID
and an authorized caller. A mixed or foreign target is refused before any file
is opened or any target is submitted. A `replyTo` cannot carry attachments.
The daemon reads authorized file or image bytes before queuing the message.
Each chat receives the text followed by those bytes in request order;
`resourceDeliveries` lists only confirmed resource posts. A repeat of the same
operation reads the push receipt, including partial results. If the receipt
was lost after reservation, the push stays unknown. Neither case reposts to
the old chat or to a newly configured route. Cross-owner sends do not accept
local attachment paths.
`message.reply` to the bound `user:u.<sub>` is delivered to this node, recorded and
acknowledged, but never pushed to the owner (UA2b decision: before UA2 a
reply to the owner never reached Lark either); `message.send` with `replyTo`
to the owner is a send and is pushed like one. Such a reply answers
`queued: false` (before UA2 it waited in the outbox and answered `true`), and
`message.pending.list` for the bound UID lists it until the daemon has
acknowledged it.
`message.status` for such a message reports the queue only (`fetched`,
reason `ACK_RECEIVED`, once this node's inbox holds it), never the push.
`message.send.key_lookup` resolves a send to the bound UID like an agent
send. `targets` lists the serving account's canonical `user:u.<sub>` with
status `local-inbox` only while the trusted binding matches and a local inbox
route is configured. This row does not certify an IM route or a human read.
A retained legacy user Agent does not supply a directory entry. Reading the
directory does not register a recipient or create an Agent.

The local HTTP session identifies its operator as `user:<owner>`. When the
home has a verified binding, Messaging records new operator sends under the
bound `user:u.<sub>`. History retains the original sender and recipient of
each message, including messages recorded before binding. An operator reading
history can therefore see both addresses in the same conversation.

#### Agent Cell replies

For a managed headless turn, the daemon authenticates the live member
session and checks that the member is the current entry of the receiving
Agent Cell. `message.reply` uses the registered Agent address to find and
acknowledge the original and as the sender of the reply. Replacing the
entry lets the new entry answer an earlier pending question in a conversation
it is handling, with the same peer and conversation attribution. Local
inbox arrival order excludes later messages outside the active turn. The
original message fixes the return route. An unrelated message, another
Cell's message or a displaced entry gets `MESSAGE_REPLY_UNAVAILABLE`
without acknowledgement. The session fence still applies. This grants no
additional inbox reads or standalone acknowledgement rights to the member.

Conversation scope comes from the current turn of this Cell, entry and
live worker session. Queued work and another process's pending results
grant no access. Acknowledging one question does not end the turn. An
already submitted direct reply can rejoin its deterministic receipt after
the turn, subject to the current entry and command digest checks. Messages
explicitly addressed to a member retain their separate recipient and
cannot be claimed by a successor.

#### Display-name recipients (before UC11)

In older releases the machine's own registered user Agent and any machine's
`agent:<owner>:<machine>:mobe-user` name mapped to `user:<owner>` before
conversation ID derivation. Another machine's id-form Agent remained an
ordinary Agent. The recorded user endpoint matched the HTTP session principal.
Historical reads preserve it.

| Pre-cutover send | Stored and returned outcome |
| --- | --- |
| To this owner on a home with its user Agent and recorder | The durable inbox accepted the message. The recorder acknowledged it after reading back the body. `accepted` and `queued` described the queue, and `pushed` described the optional IM copy. |
| Unbound sender or operator | The local user Agent Cell's `user` connections chose the copy routes in document order, or each adapter member used its gateway default. A posted copy returned `via: "user-agent"`. An empty Cell produced `TARGET_UNRESOLVED`. An unreadable Cell produced `USER_DELIVERY_UNAVAILABLE`. |
| Sender whose Cell declared an adapter member | Only that Cell's emitting-member `user` routes could receive its copy. Without `user` connections, each adapter member used its default route. The result used `via: "cell"` when any chat received the message, even if another failed. There was no fallback to the user Agent. |
| Adapter address sending to the owner | No IM copy. The log recorded `pushSkipped: sender-is-adapter` and the delivery carried `TARGET_UNRESOLVED`. |
| This owner on a home without a local queue | A configured Cell could post a push-only copy. With no route it returned `TARGET_UNRESOLVED`. An uncertain post returned `SUBMIT_OUTCOME_UNKNOWN`. A definite failure returned the first target's code. |
| Another owner's display-name address | The receiver on the owner's machine attempted the copy through its user Agent Cell. A receipt could include `receiverAdapter`, `nativeMessageId` and `duplicate`. A missing target gave `TARGET_UNRESOLVED`. Unknown or unexpected provider failures returned `USER_DELIVERY_FAILED` without another attempt. |

For local Cell copies, `pushCode` described a partial outcome or the first
target's failure, including unresolved configuration, `USER_DELIVERY_UNAVAILABLE` before
a send, `USER_DELIVERY_FAILED` for provider refusal, or `SUBMIT_OUTCOME_UNKNOWN`
after an ambiguous post. Local queued delivery stayed accepted. The daemon did
not look up the owner's IM account or wait for an external receipt. Retrying
the same key found the existing queue row but could post again using the same
per-target keys, subject to the platform's deduplication window.

A worker role was rejected with `DISPATCH_ROLE_MISMATCH`. `message.reply`
queued a local reply without an IM copy and answered `queued: false`.
`message.send` with `replyTo` used normal send routing. Pending rows remained
visible until recorder acknowledgement. `message.status` reported queue
custody (`fetched`, `ACK_RECEIVED`), and `message.send.key_lookup` returned
the original IDs. `targets` listed the local `user:<owner>` with status
`user-agent` while the user Agent was installed.

### Legacy IPC parameter admission

`MethodSpec.ipc_param_validation` defaults to `schema`. The following legacy-backed
methods set it to `handler`: `message.send`, `message.send.key_lookup`, `targets`,
`progress.list`, `identity.users.add` and `agent.secret.grant`.

`handler` skips registry-side raw IPC schema validation so the bound handler keeps
its established unknown-field admission, coercion and error order; it never
weakens the HTTP body, which still uses the strict projected schema, nor the
registry's declared-error and result checks. The catalog exports
`ipcParamValidation` only for non-default methods, and OpenAPI carries
`x-mobe-ipc-param-validation`. Do not opt in unless that handler is the
authoritative validator for the method.

## Historical lowercase error codes

MethodSpec and the H-03 HTTP projector accept the uppercase error-code grammar
or an exact member of the frozen list below. These are compatibility entries
(historical lowercase code, kept for compatibility; 历史小写码，保留兼容): the
lowercase spelling stays on the wire, and a new lowercase spelling cannot
enter by matching a pattern. `src/mobe/kernel/impl/contracts/daemon/legacy_error_codes/`
is the single source; both `http-envelope.schema.json` and
`contract/http-request/http-contract.v1.json` carry the same enum, and tests
keep the three copies equal. Adding a member requires an explicit snapshot and
contract change with a reviewed reason.

| Historical wire code | Uppercase name | Notes |
| --- | --- | --- |
| `already-exists` | `ALREADY_EXISTS` | historical OrgFS document register code, kept compatible |
| `ambiguous-path` | `AMBIGUOUS_PATH` | historical lowercase code, kept compatible |
| `ambiguous-space` | `AMBIGUOUS_SPACE` | historical lowercase code, kept compatible |
| `bad-cursor` | `BAD_CURSOR` | historical lowercase code, kept compatible; StoreError re-raised through OrgFS |
| `blob-unavailable` | `BLOB_UNAVAILABLE` | historical lowercase code, kept compatible |
| `checkout-io` | `CHECKOUT_IO` | historical lowercase code, kept compatible |
| `closed` | `CLOSED` | historical lowercase code, kept compatible |
| `content-pending` | `CONTENT_PENDING` | historical lowercase code, kept compatible; existing `ipc_errors.ORGFS_CONTENT_PENDING` constant |
| `cross-space-uri` | `CROSS_SPACE_URI` | historical lowercase code, kept compatible; existing `ipc_errors.ORGFS_CROSS_SPACE_URI` constant |
| `invalid-argument` | `INVALID_ARGUMENT` | historical lowercase code, kept compatible |
| `invalid-uri` | `INVALID_URI` | historical lowercase code, kept compatible; existing `ipc_errors.ORGFS_INVALID_URI` constant |
| `log-key-conflict` | `LOG_KEY_CONFLICT` | historical lowercase code, kept compatible |
| `no-holder-online` | `NO_HOLDER_ONLINE` | historical lowercase code, kept compatible |
| `not-a-member` | `NOT_A_MEMBER` | historical lowercase code, kept compatible |
| `not-owner` | `NOT_OWNER` | historical lowercase code, kept compatible |
| `out-of-range` | `OUT_OF_RANGE` | historical lowercase code, kept compatible |
| `pending-meta` | `PENDING_META` | historical lowercase code, kept compatible; StoreError re-raised through OrgFS |
| `projection-behind` | `PROJECTION_BEHIND` | historical lowercase code, kept compatible; StoreError re-raised through OrgFS |
| `protected-path` | `PROTECTED_PATH` | historical lowercase code, kept compatible |
| `purged` | `PURGED` | historical lowercase code, kept compatible |
| `resource-exhausted` | `RESOURCE_EXHAUSTED` | historical lowercase code, kept compatible |
| `snapshot-barrier` | `SNAPSHOT_BARRIER` | historical lowercase code, kept compatible |
| `snapshot-unavailable` | `SNAPSHOT_UNAVAILABLE` | historical lowercase code, kept compatible; StoreError re-raised through OrgFS |
| `space-purge-incomplete` | `SPACE_PURGE_INCOMPLETE` | historical lowercase code, kept compatible |
| `space-purge-refused` | `SPACE_PURGE_REFUSED` | historical lowercase code, kept compatible |
| `stale-plan` | `STALE_PLAN` | historical lowercase code, kept compatible |
| `stale-write` | `STALE_WRITE` | historical lowercase code, kept compatible |
| `sync-peer-incompatible` | `SYNC_PEER_INCOMPATIBLE` | historical lowercase code, kept compatible; StoreError re-raised through OrgFS |
| `too-large` | `TOO_LARGE` | historical lowercase code, kept compatible |
| `unavailable` | `UNAVAILABLE` | historical lowercase code, kept compatible |
| `unknown-blob` | `UNKNOWN_BLOB` | historical lowercase code, kept compatible |
| `unknown-doc` | `UNKNOWN_DOC` | historical lowercase code, kept compatible |
| `unknown-space` | `UNKNOWN_SPACE` | historical lowercase code, kept compatible |
| `unsafe-space-path` | `UNSAFE_SPACE_PATH` | historical lowercase code, kept compatible |

The snapshot is pinned by
`tests/tooling/contracts/test_daemon_openapi_contract.py`; that test also
fails on empty/boolean schemas, duplicate or unbound handlers, an unregistered
method, and an execute method that accepts replacement params.

Preview capacity must not erase execution custody. An unclaimed preview may
expire or be evicted; an executing claim survives expiry, capacity pressure and
discard attempts until the domain records its outcome. A completed record is
retained through its original expiry while capacity permits only unclaimed
evictions. If all slots hold executions, issuing another preview returns
`RATE_LIMITED` before creating a record. Preview MethodSpecs using this registry
must declare that refusal. A repeated running claim returns
`OPERATION_IN_PROGRESS`; no automatic write replay follows expiry. This remains
an epoch-local protocol: durable business recovery belongs to the domain.

## Verified organization member identity

`orgfs.members` may add `uidRef` (`u.<sub>`) to a member of an organization
directory. The value is available only for a unique, current seat in the
requested organization verified by its fixed authority. Missing, stale,
revoked, ambiguous and other-organization evidence leaves the field absent.
Clients keep `user` for display. They must not infer a recipient from that
label. This read projection does not modify admission descriptors, stored
membership or the result of `orgfs.invite`.

The optional result field `identityError` reports a closed diagnostic code for
the directory-wide identity lookup. Directory rows remain available. An absent
code does not imply a verified seat. Only a valid per-member `uidRef` enables
private chat. `AUTHORITY_UNREACHABLE` also covers an authority that could not
return a roster. Clients must not infer that the remote device is offline.

## Org membership receiver and binding semantics

Personal organization receiver storage was removed (OC4 / J21) and S3a deleted
`org.receivers.get`, `org.receivers.set` and `receivers.json`. Local credentials and owner
records are stored locally under `<MOBE_HOME>/state/`, not in an OrgFS
personal space.

## Lark history coverage

The adapter returned by `adapter.list`, `adapter.status`, `adapter.start` and `adapter.stop` may include
`historyHealth` for the current worker. Missing or `unknown` means no observed result, including an
empty scan. `checking` means a sweep is in progress. `complete` covers only the chats and time window
actually checked in the latest sweep. `restricted` means at least one chat could not be read. Check
membership and the app's effective read permissions. `incomplete` means the sweep did not finish
or left work unresolved. Live readiness remains in `online` and `status`. No history identifiers,
message contents, platform errors or credentials are part of this field.

## Per-method migration discipline

Methods leave the legacy string router one name at a time, never one family at
a time:

- `MIGRATED_METHODS` in `daemon/impl/request_catalog/migration.py` is the
  precise record of the method names that the catalog owns.  `freeze()`-time
  assembly refuses a declaration the record does not own, so a new method
  cannot be served by the registry while the router still classifies it as
  legacy.
- The router consults that record *after* the catalog: a migrated name with no
  binding is refused with `METHOD_NOT_FOUND` and never reaches a compatibility
  branch.
- `MIGRATED_FAMILIES` (`daemon`, `link`, `work`) holds only a family whose every member has migrated (a
  family-level name is refused too, so a removed handler cannot resurrect
  through the legacy chain).  A family with legacy-only members must stay out
  of it; the precise set is what protects the partially migrated family.
- Adding an entry to `MIGRATED_METHODS` is a declaration-and-binding change:
  it moves with the `MethodSpec`, its handler and the regenerated snapshot,
  never on its own.
## Same-source examples and Contract Mock (M-03)

`openapi.json` also carries the validated development examples when a method has
an example set:

- `x-mobe-examples` on the operation: labelled success, empty/unconfigured,
  a true schema-invalid `invalid-params` case, and schema-valid
  `semantic-param-error`/`domain-error` cases.  The kind declares the validation
  boundary; the error code does not.  Legacy handlers keep authority over
  durations, coercions, requiredness and combined inputs, so a schema-valid
  value may still be an `INVALID_ARGUMENT` after dispatch.  An `invalid-params`
  case may carry any raw JSON value, including a non-object; for an
  object-universal schema such as `agent.provider.default/login`, that is the
  only true structural negative and the declaration is not tightened to create
  an object negative;
- `x-mobe-example-gaps`: explicit reasons when a method has no legal
  empty/unconfigured state or no non-parameter domain error;
- JSON Schema `examples` inside the projected request/result schemas.

Error `data` is optional, including when its error declares a `dataSchema`.
An omitted value stays omitted through examples, OpenAPI, HTTP and Contract Mock;
no layer supplies `{}`. Without a data schema any present data is rejected. With
a data schema a present object (including `{}`) must validate against it.
`MethodExampleError.data=None` means omission; that Python type cannot represent
explicit JSON `null`. Serialized contract examples reject an explicit `data:null`,
as the OpenAPI error schema does. Error responses require only `code` and `message`.

The cases are declared in
`src/mobe/core/edge/api/request_catalog/examples.py` and validated against the
owning `MethodSpec` schemas by `export_openapi()`. The current combination
candidate contains the five Agent methods and 23 cases; the gate passes:

```sh
uv run python scripts/verify/check_agent_contract_examples.py
```

Run the Contract Mock (loopback only, no daemon, no real credentials). It is
JavaScript (`gui/contract-mock`), needs Node 24 and no build step:

```sh
node gui/contract-mock/serve.ts --scenario success --host 127.0.0.1 --port 8770
```

`--scenario` is required: `success`, `empty`, `unconfigured` or `error`.
The `error` scenario serves either a `domain-error` or a schema-valid
`semantic-param-error`; use `--case METHOD=CASE` to choose among them.
Per-method overrides use `--method-scenario METHOD=SCENARIO` and
`--case METHOD=CASE`; `--preset NAME` picks a named preset from
`gui/contract-mock/presets.json`, and `--check` prints one line per method and
exits. The startup line prints the synthetic bearer token and the contract
digest. `GET /healthz` is unauthenticated; `GET /mock/contract`
reports the selected scenario, gaps, skipped un-mockable methods and each method's
declared `mutates` (`x-mobe-mutates`, the value the GUI host turns into CSRF
requirements). A method
with no selected scenario returns 409 `MOCK_SCENARIO_MISSING` rather than a
fabricated result. A method whose selected scenario has cases but none whose
declared selector fields describe the request returns 409
`MOCK_EXAMPLE_MISSING` instead of answering with a different example's
`conversationId`, `view`, `spaceId` or other published object.

### Member delivery recovery

On the private local operator IPC path, `message.query` with `view: inbox` and `from` set to a local agent projects `memberDeliveries` for the resolved actor. The ordered page (50 rows) is independent of pending message entries; continue with `deliveryAfter: nextDeliveryAfter`, restart from zero to see changes to earlier attempts. Each row contains only `member`, `deliveryId` (the first original inbox message ID), `attempt` and `state`. `unknown` means native injection may already have happened; `confirmed` means the attempt was confirmed, not that the message was answered. `retry_authorized` permits a fresh attempt but is not confirmation of it. Non-operator, remote and ordinary HTTP reads do not expose this metadata.

`message.member_delivery.retry` accepts exactly `{recipient, member, deliveryId, expectedAttempt, acceptPossibleDuplicate: true}`. Only the local operator can authorize an unknown attempt on its original, wholly pending delivery; `recipient` is the exact local `actor` from the inbox result. The inbox writer refuses stale attempts, wrong scope, state changes and settled or partially settled deliveries. Success means authorization, not receipt. There is no automatic reconciliation, no generic retry, and no exactly-once guarantee: the next attempt may inject the original input twice. No HTTP route, MCP tool or worker relay capability is added. See the [operator commands](../../skills/mobe/references/messages.md#inspect-or-retry-an-unknown-native-member-delivery-local-operator-only).

An ordinary daemon restart preserves unused authorization. A [member handover](external-connector.md#2-本机操作者的控制面) expires unused authorization for that recipient and member only. An affected attempt returns to `unknown` with its original identifiers. The operator must inspect it again before granting another attempt. A stale retry does not interrupt a newer reserved attempt. From reservation through confirmation or exit, a retry of the active attempt returns `SERVICE_UNAVAILABLE`. A handover can still pause after the frame is written. On `SERVICE_UNAVAILABLE`, check the member and delivery status first. Never repeat a write automatically.

### Update preferences

`autoupdate.status` reports effective `autoUpgradeEnabled`, `installKind`, `track`
and `supportedTracks` alongside scheduler observations. The daemon matches
the running wheel to its installer receipt. Developer installations always
report false, a null track and an empty list of choices. `retryAt` is the
scheduled retry time or null. `nextRunAt` reports the earlier of the pending
retry and the daily schedule. A `lastRun.code` of `UPGRADE_INTERRUPTED` means
an upgrade run ended without a result. `autoupdate.trigger` returns the same
scheduler fields in its `scheduler` object.

An admitted local operator can send `autoupdate.check` with `{}` to fetch the
platform manifest for the installed track. It returns `currentVersion` from
the matching installation, the offered `availableVersion`, `track`, and
`availableDecision` (`upgrade`, `current` or `downgrade`). A downgrade leaves
the installed version in place. The check reads only the manifest, using
the current home's daemon proxy policy. It does not download a wheel, save
settings or trigger a scheduled upgrade. Reading `autoupdate.status` does
not initiate a check.

Parameters are refused with `INVALID_ARGUMENT`. Developer installations
return `UNSUPPORTED_CAPABILITY`. An unavailable proxy or manifest, a timeout,
a concurrent check or a change of installation or track during the check
returns `SERVICE_UNAVAILABLE` without server addresses or exception details.
The desktop compares `currentVersion` with the running daemon version before
displaying an update decision. It asks the user to reopen mobe if they differ.

An admitted local operator can send `autoupdate.configure` once with exactly
one of `{"enabled": false}` (a boolean for this home) or `{"track": "stable"}`
(a supported track shared by all homes on this installation). The result
contains the four preference fields read back after the write. Changing tracks
takes effect at the next upgrade. It never starts an upgrade or permits an
automatic downgrade. The existing trigger stays IPC-only.

Invalid shapes and unsupported tracks return `INVALID_ARGUMENT`. Developer
installs reject writes with `UNSUPPORTED_CAPABILITY`. An unavailable store
returns `SERVICE_UNAVAILABLE`. On `SUBMIT_OUTCOME_UNKNOWN` or a lost response,
read status before deciding whether to submit another change.

While installer recovery is pending, an otherwise valid track change returns
`SERVICE_UNAVAILABLE` without saving or queuing the selection. Complete recovery
from the original local mobe command, then explicitly select the track again.
The automatic upgrade switch remains a separate per-home setting.

### Regenerating clients

A pull request that changes `contract/daemon-request/openapi.json` (a new,
changed or removed method, a `x-mobe-mutates` or example change) MUST
regenerate `gui/src/dev/contract-mock/contract.generated.json` in the same PR with
`node gui/scripts/generate-reference-client.mjs`. That file is generated and is
never edited by hand; `npm --prefix gui run client:reference:check` fails when it
is stale. A new method needs no other GUI change: the Contract Mock, its
in-browser form and the same-origin host derive the method list, `mutates` and
examples from that table.

The same module also runs inside the browser for front-end development
(`connectContractMock` in `gui/src/dev/contract-mock`). The Python package
`contract/daemon-request/contract_mock` no longer serves anything: it loads and
validates the examples (`load_contract`, `check_contract`) for the exporter and
the example gates. Both the JavaScript Contract Mock and the Python
`contract_mock` validator evaluate schema `pattern` end anchors with the same
ECMA-262 meaning as the daemon (`$` matches only at the end of the value, not
before a trailing line feed).

`http-envelope.schema.json` pins the transport envelope/status map read from
H-01 candidate `02b9001fae32bd998a75654c0ea259d94276c7c5`. It is a temporary
M-side seam for frontend development, **not same-source with H-03**. The final
mock must consume the accepted H-03 projection and HM-01 must verify parity;
until then the mock does not prove real HTTP, browser, permission or
credential-write behavior.

Breaking changes are reviewed with:

```sh
uv run python scripts/ci/check_daemon_contract_diff.py \
  --base <old-openapi.json> --head contract/daemon-request/openapi.json \
  [--pr-body-file pr-body.txt]
```

A `BREAKING` finding stays red unless the PR body declares
`Contract-Impact: <reviewed reason>`. See
`docs/guides/daemon-request-contract-mock.md` for startup, scenario, field-map
and sensitivity details.

The catalog also declares the read-only `message.status` projection. It is
catalogued for IPC validation and is not present in `paths` because its
trusted caller and delivery-status mesh context are not HTTP-safe.

## Phase-gated methods

A method the daemon exposes over HTTP that the current phase cannot call is
`not-ready` in the GUI entry's catalog, never `disabled`: reason
`ACCOUNT_REQUIRED` while the home has no account, `BOOTSTRAP_ONLY` for
`onboarding.device.ensure` and `onboarding.initialize` once serving. The method
set and both digests (`catalogDigest`, `declarationDigest`) therefore do not
depend on the phase. Over HTTP such a call is 503 `HTTP_NOT_READY` with
`data.reason` set to that reason, `dispatch: not-dispatched`; a daemon that
answers `ACCOUNT_REQUIRED` to a forwarded call (the entry's view was one tick
behind) is mapped to the same refusal. `GET /readyz` ignores routes that are
not-ready only for the phase. No error code or status-table row is added.

## Declared-only methods

A method may enter the contract before the daemon implements it, so the GUI
and the Contract Mock can work against its declaration and examples. Its
handler is bound to `DeclaredOnly`
(`src/mobe/core/edge/api/request_catalog/daemon/declared.py`); the binding is
the record, there is no separate list.

- `daemon.catalog` reports it `unsupported` with reason `DECLARED_ONLY`, in
  every phase and restore state; it is never `callable`.
- The HTTP entry builds no route for it (skipped with that reason), so an HTTP
  call answers `METHOD_NOT_FOUND` and `GET /readyz` never waits for it.
- An IPC call is refused with `METHOD_NOT_FOUND` and
  `data: {method, reason: "DECLARED_ONLY"}`; that error is in every such
  method's declared errors.
- `openapi.json` still carries the path, schemas and `x-mobe-examples`; the
  Contract Mock answers from those examples. A mock answer says nothing about
  the daemon.
- Domain error codes that appear only in its examples are registered when the
  method is implemented; implementing it replaces the binding and keeps the
  declaration.

The declared-only methods are `conversations.title.set`, `conversations.find`,
the `avatar.*` family, `agent.library.list`, `user.device.list`, `daemon.restart`
and `autoupdate.history`.

Avatar pictures move in chunks (`avatar.image.upload.begin/append/commit`,
`avatar.image.read`; 64 KiB per chunk) because the GUI session host caps a
request body at 128 KiB. The examples' picture bytes are the synthetic sentinel
text, so the sensitive-material scan applies to them unchanged.

## Owner display name

A local operator can read `user.profile.get` with an empty object and save a
name with `user.profile.set`. Both use the active login and its existing user
cell. Neither accepts an account selector. A permanent home binding alone
does not authorize a logged-out account. The owner must match the current
login, issuer, subject, writer and cell. An unavailable store never supplies
an empty default profile.

The read returns `displayName` and the cell's actual `revision`. An unnamed
new cell starts at revision 1 and returns a null name. Send that revision as
`expectedRevision`. The wire format limits the name to 1–64 Unicode code
points. The GUI trims before sending. The daemon validates the wire format,
trims the value and rejects empty text, controls, unpaired surrogates and
line or paragraph separators. The acknowledgement returns the committed
name and revision. An unchanged value keeps its revision. Concurrent writes
with an old revision return HTTP 409 (`PROFILE_REVISION_CONFLICT`) with the current
profile in `data`. The request commits the local User Cell cache and schedules
OrgFS replication asynchronously. A lost response can still leave the request
outcome unknown, so read `user.profile.get` before another profile write. A
background replication failure is recovered by the cell runtime and does not
change the successful local request outcome. Changing this label leaves login,
organization membership, device identity and delivery addresses unchanged.

## Conversation recaps and the feed

To write a recap, send `kind: "recap"` and optional `tags` with
`conversations.post` or `message.send`. Read the block with
`conversations.history`. Only its author can use `conversations.block.edit`.
The owner controls who may publish with `conversations.members.publish.set`.

All ten `feed.blocks.*` methods are live. `feed.blocks.publish` sets
`published` on the source block. Readers need access to the conversation.
The pair `(conversationId, blockId)` identifies that same block in history,
in the feed and in `mobe://feed/<conversationId>/<blockId>` links. An edit
updates the published view. Unpublishing removes it from the feed and
leaves the block in the conversation. A write whose OrgFS result cannot be
established returns `SUBMIT_OUTCOME_UNKNOWN` with `commitState` set to `saved`
or `unknown`. The GUI reads the block again and does not resend the write.

For a confirmed post from another account in a shared root group, list,
get and recover include `remoteOnly: true` and `remoteSource: "group"`.
The reader can resolve the link, read existing replies, open the original
conversation, save the post and mark it read. The last two actions change
only the reader's own state. Both `canReply` and `canUnpublish` are false.
The authority retains publication and editing rights. Likes are unavailable
on this view. Clients hide the compatibility values `liked: false` and
`likeCount: 0`. Recheck access before reading or writing personal state.

While the group is readable but publication confirmation is pending,
list can return `partial: true` with the verified subset and its count.
Recover reports `partial` with a null total. Detail and reference reads
return `DAEMON_UNAVAILABLE` until confirmation arrives. A confirmed
withdrawal or absence returns `BLOCK_NOT_FOUND`. Membership errors take
precedence. Restart pagination if a change of admission or publication
invalidates the cursor (`INVALID_ARGUMENT`).

Paired-device exports exclude guest projections. For each nonempty page,
`localGroups` lists the group IDs backed by the exporting owner's own
verified documents. A receiving device checks the pair and organization,
its own documents and present or former guest admissions. It discards
unattributed group rows from older exports. Only the authority can refresh
a guest view. Paired-only rows lack `remoteSource` and permit no actions.

For a feed continuation in a group, pass the source recap ID as
`feedBlockId` to `conversations.post`. Pass the recap or a message in
its reply thread as `replyTo`. The daemon checks publication against the
local group document when writing, including on a version conflict.
A missing, withdrawn or unrelated source returns `BLOCK_NOT_FOUND` without
a new message. Replaying a successful key returns the original result.
Ordinary group replies omit `feedBlockId` and remain available after
withdrawal. This check observes the local replica at commit time.

## First login driven by the daemon

`auth.login.begin` takes an optional `until`: `authenticated` (the default, and
what an absent parameter means) leaves the clock of the flow with the client,
which polls `auth.operation.get`; `serving` makes the ownerless daemon drive the
login itself. It polls the issuer until the login is authorised, registers the
device, ensures the user key, accepts initialize and promotes itself to serving in
the same process, so a client needs no polling for progress. The result and the
login operation then carry `completion` (`stage`: `authorizing`, `device`,
`starting`, `serving`, `stopped`; plus `identity`, `device` and `failure`); it
appears only on logins started with `until: serving` and is visible to every
reader of that operation, for example a GUI polling a login the CLI started. It
is the daemon's in-memory projection, a snapshot taken at the end of the login:
the three receipts stay the durable truth and `onboarding.status` is the source of
truth for the device afterwards. It never carries a device code, a token, key
material, exception text (an error is a code with a fixed message), a pid or an
epoch; read `ping` after `stage: serving` for the latter two.

When `completion.failure.code` is `ORG_REGISTRY_UNAVAILABLE`, the failure may
include `registryReason`, a client-authored reason from a closed set, and
`registryHttpStatus`, the integer status observed on the registry request. A
failure before any HTTP response omits `registryHttpStatus`. The CLI preserves
these optional fields in `data.failure`. The staging evidence formatter
accepts only known reason values and valid HTTP status integers.

After registry discovery and any default reservation succeed, login can reach
`serving` while organization admission is still pending. The daemon continues
admission in the background through the ordinary request and join path. A join
failure leaves the login at `serving`. Use `org.request` with the same verified
address to resume the durable request and `org.list` to check joined
organizations. Daemon logs record `org.request.pending`, `org.request.joined`,
and `org.request.failed` separately from login completion.

`auth.operation.get` takes an optional `waitSeconds` (0 to 900). For a login the
daemon drives, the call is parked in the daemon without holding its dispatch lock
(`ping` and `auth.operation.cancel` are answered meanwhile) and answers when the
stage is `serving` or `stopped`, when the daemon is ending (`stopped`), or when the
seconds run out, with the current record. The wait spans the listener swap: a call
parked while the daemon starts serving is answered by the serving daemon. For any
other operation, and on a serving daemon, the parameter is ignored and the call
answers at once. The parameter exists on the daemon's own wire only: it is
`x-mobe-http-forbidden`, so the HTTP projection does not accept it.

`user.provider.login.status` takes the same kind of optional `waitSeconds` (0 to
900, `x-mobe-http-forbidden`) for a subscription sign-in. The daemon parks the
read and answers at a terminal state (`done`, `failed`, `canceled`), when
`verificationUrl` or `userCode` differs from the start of the wait, or when the
seconds run out, with the current flow. For both methods the IPC server keeps
the request open for `waitSeconds` + 15 seconds; a sign-in status wait also ends
when its client disconnects. The method table is in
`contract/identity/provider-key-methods.md`.

`until: serving` is refused with `IDENTITY_CONFLICT` by a daemon that already has an
account (including one whose owner comes from the environment), with
`OPERATION_IN_PROGRESS` while a login the client polls is in flight, and a second
`until: serving` begin while a daemon-driven login is in flight returns that same
operation, whatever its `operationKey`.

A device that cannot be registered during a first login does not fail it: the login
succeeds, `completion.device.ready` is `false` and `completion.device.retry` is
`serving-start`: the only retry is the existing one, a single recovery attempt at
each daemon serving start, including the start this login leads to (that pass now
also runs on a start that promoted a bootstrap), with no loop and no other retry;
the initialize receipt stays `promoting` until the device is registered. The
explicit `onboarding.initialize` keeps refusing with `DEVICE_ENSURE_FAILED`.

## Phone pairing decisions

`mobile.pair.create` returns a fresh `pairingId` for each QR code. The same value appears on
`mobile.pair.status.pending`. Older daemons may omit this 32-character lowercase hexadecimal
identifier. It conveys no authority and is independent of the device's short `requestId` and
connection generation.

After a phone has claimed the code, a desktop window sends both `clientPublic` and `pairingId`
to `mobile.pair.confirm` or `mobile.pair.reject`. The daemon checks the owner, phone and
unexpired request under the same lock as its decision. A successful rejection returns
`{ "rejected": true, "pairingId": "…" }` and invalidates the QR and short codes immediately.
A confirmed request rejects further decisions carrying its pairing ID. Existing bindings survive.
A missing or expired request returns `PREVIEW_EXPIRED`. A mismatch returns `TARGET_NOT_FOUND`.
After an unknown outcome,
read status again and leave any further decision to the user.

Legacy confirmations by `clientPublic` or `requestId` alone still select the current phone.
They cannot distinguish successive requests by that phone. A client using a pairing ID must
never retry without it. Explicit rejection requires a daemon advertising the new method.
The [phone's rejection receipt](../mobile-bridge/README.md#pairing-rejection) uses the existing
pair-status exchange.

## Mobile G1 conversation access

A phone that negotiates `method-metadata-v1` has the methods and rules of the desktop
page; see [methods of a paired phone](../mobile-bridge/README.md#methods-of-a-paired-phone-daemon-side).
The rest of this section describes a phone that does not negotiate it.

For a paired PC, the mobile session exposes the subset in
`src/mobe/core/edge/api/request_catalog/mobile/admission.py`. The PC rechecks the
binding and supplies the owner identity. The GUI uses the negotiated catalog,
callability and verified writes for that host and generation.

| Action | Existing daemon requests | Scope |
| --- | --- | --- |
| Read status and recent conversations | `daemon.status`, `conversations.list`, `conversations.history` | Use the listed document ID for direct history. Request direct and group heads together when group reads are available. |
| Send text in an existing direct conversation | `message.send`, `message.send.key_lookup` | Use the listed agent URI and legacy conversation ID. Resolve an unknown result by the original key on the original PC. |
| Inspect an existing group and post text | `conversations.get`, `conversations.post` | Use the group ID. The PC checks membership. Reconcile uncertain posts with group history. |
| Name agents, pick an agent, start a chat with it | `targets` | Read-only, agents only: the phone must pass `kind: "agent"`; `user`, an absent kind, `actor`, `from` and `sessionRef` are refused. The PC answers from its own directory, the same one the desktop GUI reads. |

Only the two send methods mutate state. The owner approved the agent directory
for the phone on 2026-12-20 (#1487), so the phone names agents as the desktop does,
offers the agent picker and starts a chat with an agent. Those sends use
`message.send`. A listed direct conversation the phone cannot write to (a person, or
an agent no longer in the directory) stays listed and opens read-only. No inbox
query, group creation, membership changes or attachment reads are admitted, and
contacts stay unreachable. A catalog
without the group detail read still supports existing direct conversations.

<a id="service-sharing-http"></a>
## Service sharing over HTTP

The session host binds the admitted local principal. The browser cannot
choose a caller or supply an arbitrary forwarding target. The daemon verifies
the local model gateway again when exposing it. A grant still selects one member
device or `@members` and uses the existing absolute expiry, with no expiry for a permanent grant. A listening
local mapping alone does not establish that a model request succeeded.

A property marked `x-mobe-http-forbidden: true` belongs to IPC. On a request
the HTTP projection omits the marked top-level parameter and rejects input
that supplies it. On a successful response the host validates the full daemon
result before removing marked properties, including properties of nested
objects and array elements. The HTTP schema omits those properties and their
required entries. The generated HTTP examples and Contract Mock expose the
same filtered shape. The full IPC declaration remains in `x-mobe-methods`.
Transport filtering grants no authority to perform an operation.

For `service.grant`, the host injects `confirmedBy` using the admitted owner's
user URI. Supplying that field in the HTTP request body is forbidden.
IPC and HTTP accept the same business fields, including a saved credential
reference and a note. Neither accepts raw key material. The GUI share dialog
omits both fields. The daemon applies the same [renewal rules](../service-grants/README.md#renewal)
to either transport. HTTP responses omit notes and all credential values.
The CLI keeps its existing grant view, including the note and the
`hasCredential` flag.

<a id="group-conversations"></a>
## Conversations inside one group

The original group conversation ID is the stable `groupId`. An owner creates
a conversation with `conversations.group.create` using `groupId`, `title` and
`idempotencyKey`. Reusing a key in the group returns the same conversation.
A different title with that key is refused. A member can call
`conversations.group.list` with the root ID to see the root first and the
associated conversations after it. Equal titles do not establish identity.

Use `conversationId` for posting, replies, history and read positions. The
root document remains the only authority for membership, including removal.
Only the root accepts membership changes. Group heads and `conversations.get`
carry both IDs. The underlying message IDs and mention rules stay the same.

`conversations.unread.list` accepts group conversation IDs, omits groups
unavailable to the caller and defaults to all their groups. Each `preview`
describes the latest visible non-system entry, including a reply's own text,
even when already read or sent by the caller. It is null when there is no
such entry. Only other senders' non-system entries after the caller's read
position contribute to `unreadCount`. A read through
`conversations.read.mark` uses the same viewer state as `feed.blocks.read`.
Marking a message from another conversation is refused with
`MESSAGE_NOT_IN_CONVERSATION`. Explicit direct or mixed selections still
return the existing declared-only refusal.

### Authenticated root group exchange

The [decision of 2026-12-16](../../docs/reference/decisions.md#d-group-peer)
permits one exception to same-owner groups. It covers authenticated users
and Agents in one organization, online plain text and the root conversation
only. It does not extend to child conversations, offline queues or sharing
the owner's chat space. This section defines the rules for implementations,
without declaring any new method available.

**One document and one writer.** The organization's authority device must
own the root. It alone commits entries to the existing group log in the
creator's private chat space through the Storage Port. Folding the root's
system entries by `entryId` determines membership, removals and the current
join of each member. A peer can submit a post for validation. It cannot
append to the root, grant membership or promote its local view to a writer
when disconnected. Neither a delivery receipt nor an approval record
establishes membership.

Creating a local group on another account or device still writes to that
creator's own private chat space. Creation does not designate an organization
or move the document. To share a root, the creator must own the organization
space identified by the authenticated route. The single creation entry must
name that creator and record the same device as the route's authority.
A mismatch prevents adding an organization seat and executing a reception
request. A second device of the same owner cannot take over a shared log.
The receiving peer checks the creator and creation device against the
authenticated source before accepting a projection.

**Why a filtered view is necessary.** The [chat space access assessment](../../docs/design/chat-space-and-group-chat-probe-2026-11-17.md#5-文档当作传输时的准入问题-5)
concerns the difference between storage access and admission to a group.
OrgFS and the Storage Port still persist the original document. Replicating
the private space would expose unrelated conversations. Even a read-only
copy of the whole root would expose pre-join history and quoted excerpts.
Storage replication alone cannot validate a sender's current seat and
join on each post. Giving peers write access would also let them bypass
that check. The authority therefore derives a limited view from the same
log and accepts writes only through its own admission checks.

**Visibility and lifetime.** Authenticate both devices and bind each request
and response to their identities, organization and request. For a device
with eligible members, send the system entries needed to reconstruct the
roster and messages from the earliest current eligible join on that device.
Suppress excerpts of earlier messages. The receiving daemon must enforce
each reader's own membership and history boundary. A snapshot may contain
at most 700000 encoded bytes. Reject oversized or unverifiable snapshots.
A read-only projection expires 60 seconds after its last authenticated
confirmation. Withdraw access on loss of eligibility and refuse new posts
at the authority immediately. Previously delivered content may remain on
the recipient device. An unavailable view proves neither that a group
exists nor that a member was removed.

**Publication confirmation.** The [frame example](group-publication.example.json)
uses placeholders for the local test group's IDs, times, hashes and array
of serialized history lines. Both peers authenticate the compact UTF-8
JSON body under `mobe.group.v1`. The reader sends `snapshot-v2` with
integer version 2, root creation entry, organization scope, seat, reader,
current join and route pin. The authority returns `snapshot-v2-result` on
the same query. It reverses the device and account binding, echoes the
original frame ID and request digest, and signs the response digest.
Only accept a matching in-flight reply before five seconds, with timestamp
skew at most 30 seconds. Reject duplicate keys, unexpected fields and any
body over 700000 encoded bytes, including the envelope.

The response echoes all seven request fields and adds `authorityEpoch`,
`lines` and `publishedBlocks`. Use the [reader and revision rules](../../docs/design/feed-cross-account-publication-2027-01-01.md)
for the epoch, content digest and per-block publication version. Use only
recaps proven against the first valid admission. Apply effective text and
ordered tags together. Keep operation keys and admission evidence local.
Validate both arrays together against the reader's authenticated history.
A withdrawal retains its version with `published: false`, `publishedBy: null`
and `publishedAtMs: null`. Reject missing known records, rollback, conflicting
versions and out-of-scope rows. An empty array can confirm an empty set.

Probe after joining, reconnecting or receiving history and refresh every
20 seconds. History and publication confirmations expire independently after
60 seconds. Invalidate pending reads on account, route or admission changes.
Older peers continue exchanging `snapshot` history as a list of strings.
Only a verified v2 response can renew publication confirmation.

**Voluntary departure.** A verified user on a different account can ask
the authority device to check (`leave-check`) or end (`leave`) only their
own current admission. Both group actions carry exactly `rootId` (creation
entry), `joinId`, `scope`, `seat` and `operationId`. The last is derived by
the existing group entry ID algorithm from the group ID, `leave`, authenticated
user URI, creation entry, join entry, scope, seat and writer device, in order.
A device cannot name another member or submit a system event. The writer
rechecks the original admission in the final document before committing a
single `member-left` event. Concurrent removals follow the same commit order.

Both departure actions return a reverse authenticated body on the original
query. Its array contains the protocol, timestamp in milliseconds, group ID,
`leave-result`, action, request digest and result. The reply uses the same
random frame ID, opposite sender and recipient, its own digest and the same
30-second freshness check. Ordinary empty receipts never attest departure.
The result echoes `rootId`, `joinId` and `operationId`. Its `status` is
`active`, `left`, `removed` or `superseded`. Only `left` and `removed`
include `entryId` and `createdAtMs` for the confirmed end of that admission.
A later admission supersedes the original even after another departure.
Unverified queries receive no result. Departure replies omit rosters and messages.

**Local departure progress.** The three methods below accept only the signed-in
local operator. The host binds the account. An agent session, delegated
principal, member selector or caller supplied by a browser is refused.
Only verified admissions to another account's shared root group qualify.

* `conversations.members.leave.status` reads this account's local records,
  including groups whose projections have expired. Pass `conversationId` for
  one group, or page in group ID order using `after` (previous `next`) and
  `limit` (1–100, default 50). Follow non-null `next` even on an empty page.
  A single-group lookup with `recheck: true` also asks the sharing worker to
  check a pending departure. It cannot authorize another write. A missing
  row, expired view or timeout is not evidence of success.
* `conversations.members.leave` takes `conversationId`, `joinId` and `version`
  from that local record. The daemon atomically saves a pending departure
  and stops this reader's access, then wakes the sharing worker. A duplicate
  confirmation returns progress. Only an explicit retry in phase `retry`
  includes the pending `operationId` and keeps the same target and key.
* `conversations.members.leave.cancel` takes the same three mandatory fields.
  The local transaction invalidates the version even if confirmation has not
  arrived. Only a current admission or an unsent wait can be cancelled. After
  cancelling a saved wait, access requires a fresh authenticated projection.
  Cancellation on one device cannot cancel another device's request.

Changes return `item`. The status page returns `items` and `next`. Each item
identifies the local account, group and, when known, organization, original
join and local version. It contains no messages or roster. `available` requires
a current, readable view. `operationId` is present only while pending, null
otherwise. `needsHelp` marks an unresolved departure after a minute.

| Phase | Local meaning |
| --- | --- |
| `member`, `rejoined` | Known admission. A new join replaces old progress. |
| `waiting` | Access stopped locally. The first submission has not been attempted. |
| `verifying` | Submission may have reached the writer. Only check the original target. |
| `retry`, `retrying` | The original join was still active at verification. Await explicit retry or process that confirmed retry. |
| `left`, `removed` | The writer confirmed self-departure or removal respectively. |
| `superseded`, `unverified` | No submission. The original target has changed or cannot be verified. |

A check must confirm the original admission before a waiting or retrying
operation is marked as possibly sent, durably, before network submission.
Uncertain submissions are never automatically replayed. The worker reconciles
one due target per round, backing off 20, 40, then 60 seconds. The writer also
sends authenticated `left` notices with the corresponding result to the same
account's other devices. A notice cannot create an admission or end a later
one. An independently admitted agent may still receive snapshots. A pending
device must not downgrade to a build without these local restrictions.

**Removal reason.** HTTP maps `CONVERSATION_NOT_MEMBER` to 403. A refusal from
the daemon carries `dispatch=dispatched`, with `code` and `data` at the top
level of the error envelope. The authority device repeats a removal notice until the
member device acknowledges it, sending at most one repeat per sharing round. The
member device durably keeps the newest fact about its own account in each group
(joined, left or removed), pinned to the authority's account, organization scope
and device. A snapshot or notice that is older than that fact, or that comes from
another account or scope, is refused. A snapshot from the current authority device
replaces a fact pinned to an earlier device; a notice never does. While the newest fact is a removal, that account
receives `CONVERSATION_NOT_MEMBER` with
`{"conversationId": "g…", "reason": "removed"}` from every method that reads or
writes the group as a member, except three methods that act on blocks:
`conversations.block.edit`, `conversations.members.publish.set` and
`feed.blocks.publish` answer `CONVERSATION_NOT_FOUND`, or
`CONVERSATION_NOT_MEMBER` without `reason` while a local Agent keeps the group
readable. A later join clears the fact. The fact never changes the
answer for a local Agent: `CONVERSATION_NOT_MEMBER` without `reason` while the
group is readable, otherwise `CONVERSATION_NOT_FOUND`. A device that never
recorded the group acknowledges the notice and keeps its answer. A child
conversation has no fact of its own and answers `CONVERSATION_NOT_FOUND` once
the root projection is gone. Voluntary departure, organization departure, an
offline authority, an expired projection and an unknown group keep their existing
responses and do not carry `reason`. The field is optional and its only
permitted value is `removed`; `CONVERSATION_NOT_FOUND` is unchanged.

**Posts.** Recheck the authenticated sender, device, current join and
mentioned members at commit. Resolve quotes against the authoritative
log. Deduplicate retries by entry identity. A receipt confirms storage
only. Only an eligible, explicitly mentioned Agent can be woken.

### Adding a member in a shared organization

The creator-manager controls admission. The first remote admission fixes
the organization for the root's lifetime. Verify both parties' current
seats in that organization. For an Agent, match its canonical identity,
owner and exact device against the live directory. A name, an invitation
or a device address alone is insufficient. An Agent and its owner require
separate admissions. A retry cannot change the beneficiary or restore a
removed member. A new join creates a new membership generation.

<a id="bound-root-admission"></a>
## Confirmed admission to an online organization root

The [16B decision](../../docs/reference/decisions.md#d-bound-root-admission)
allows a designated receptionist Agent to execute one preapproved join.

1. The applicant explicitly confirms the organization, exact root ID and
   title, and receptionist identity for a fresh request. Derive the applicant
   and device from the authenticated request. Reject ambiguous titles,
   mismatched roots and attempts to reuse a past direct message.
2. Only the creator acting as group administrator may preapprove that
   request once or revoke it before execution. Record the decision durably.
   The grant is valid from the approval instant until, but excluding, the
   instant 60 seconds later. Delivery, reading and retries never reset it.
3. Only the designated Agent's authenticated session may explicitly execute
   the grant against its matching, fetched and still pending delivery.
   Reading, acknowledging or replying does not execute it. Recheck the
   organization, identities, devices, current seats, root, title, applicant
   eligibility and receptionist membership generation at execution. Reject
   any mismatch, expiry, revocation or reuse. The Agent cannot substitute a
   beneficiary or acquire administrative rights.
4. Serialize execution with revocation. Persist the approval outcome and
   commit one deterministic join entry to the same root log. After an
   interruption, reconcile against that entry before any retry. A committed
   join consumes the grant even if the approval record update was interrupted.
   Revocation cannot undo that join. Restarting cannot renew a grant or
   admit an applicant twice.

### Root group request bindings

The following request fields implement the [admission rules](#bound-root-admission)
and [seat checks](#adding-a-member-in-a-shared-organization).

`conversations.get` reports `canManageMembers` for the caller on the current
device. Only the creator-manager on the root can receive `true`. Once the
root is bound to an organization, the creator must still own that space
and use its verified authority device, even after the last guest leaves.
Losing this authority sets the flag to `false` while a current member can
still read the roster.

On an existing root, a manager may pass `org/<encoded-org>/<address>` to
`conversations.members.add`. Encode the selected organization as a URI component.
The address is a canonical user address or a complete, device-qualified Agent URI.
An unscoped reference retains local resolution. Remote names alone are insufficient.
Unverified identities and changed seats return `UNSUPPORTED_TARGET`.

For manual `conversations.members.add` and `conversations.members.remove`,
each attempt checks current authority on the root, including on replay.
The owner may remove a member who has gone offline or left the organization.
The owner cannot be removed. An Agent that left can still replay its own
leave with the original target and key. Bound admissions use the separate
flow below.

Within the same root, operation and caller, `idempotencyKey` binds the
target even if no change was needed. Reusing a key for a different target
returns `INVALID_ARGUMENT`. Concurrent requests for the same change commit
one membership entry and notify once. A different key that finds the
desired state already reached returns a null `entryId`. A retry returns
the original `entryId` (including null) with the current member list.

The first daemon read identifies the membership being changed. If satisfying
the request would undo a later join or departure, the request and its
replays return `INVALID_ARGUMENT`. Read again and confirm a new operation.
The root keeps private retry results for unchanged and superseded operations.
They never appear in history or in a peer's view. A client cannot identify
a rejoin that completed before the first read using `memberId` alone.

After `SUBMIT_OUTCOME_UNKNOWN`, read `conversations.get` before deciding
whether to retry with the original key. A matching list proves the current
state only. A definite failure before storage leaves no durable result.
Recheck the intended member before resubmitting.

For a group message or reply, the daemon checks the sender's and each
mentioned member's original join again at commit. A sender who has left
receives `CONVERSATION_NOT_MEMBER` if the root is visible. If the sender
has rejoined or a mention no longer matches, the local check returns
`INVALID_ARGUMENT`. Check the current members before sending a new message.
An in-flight post cannot use a later join. A rejected post adds no message
and wakes no Agent. A remote caller without a receipt still sees
`SUBMIT_OUTCOME_UNKNOWN` if the request was sent. After withdrawal, an
unavailable group view returns `CONVERSATION_NOT_FOUND`. Group removal
leaves organization membership and ordinary direct messages unchanged.

Group requests use a separate query key and versioned encrypted payload
over the authenticated device transport. Replies bind the request digest,
devices, users and nonce. A missing or revoked route cannot yield a receipt.

* The operator calls `conversations.admission` with `action=apply`, the
  exact root ID, title, organization, receptionist Agent URI, a fresh
  32-character lowercase hexadecimal request ID and explicit confirmation.
  Only an authenticated organization device query supplies the requester
  account and device. Historic direct messages confer no authority.
  When the selected organization's roster cannot be fetched because the
  authority is unreachable, the membership sidecar times out, the local
  device membership lease expires or forwarding fails at the protocol
  layer, the daemon returns `DAEMON_UNAVAILABLE`
  before sending the application. A missing receipt after sending also
  returns `DAEMON_UNAVAILABLE`, so never retry automatically. Check the
  creator's list before a new submission. An unauthorized caller, a revoked
  seat or a mismatched binding still yields `CALLER_NOT_AUTHORIZED`.
* The creator-manager uses `list` and selects one request to `approve`
  or `revoke`. Approval releases a private request to the named Agent.
  An acknowledgement confirms recording of the application only. If the
  outcome is uncertain, read the list before any further action.
* Only that Agent's bound session may submit `application:<request>` as
  the member argument of `conversations.members.add`. It names no arbitrary
  beneficiary. Managed MCP workers explicitly call `harness_admit_member`
  with that exact `messageId` and root `conversationId`. The tool binds its
  own session and returns the committed entry and conversation IDs. The
  original delivery must be fetched, still pending and match the sealed
  request. Read, reply and acknowledgement never execute admission.
