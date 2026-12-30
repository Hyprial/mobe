# Local model binding storage, runtime admission and configuration

The authority is the existing desired-state SQLite database. Three MethodSpecs
are projected through the existing IPC/HTTP transport and CLI; they add no separate
transport or storage authority.

`DesiredStateStore.model_binding_store` provides prepare/finalize/cancel, status,
agent cleanup marking/takeover/rollback and destroyed-agent purge. The caller must
derive `agent_id` from `Agent.agent_id` (immutable incarnation), resolve the stable
Cell member ID, authorize the operation, and confirm external Cell/identity effects.
The storage API never resolves display names, reads a Key or grants permissions.

## Records and versions

First prepare or cleanup marking atomically promotes the root to schema 4 with the
new row. Legacy stores remain schema 3. Schema 4 survives cancellation and empty
purge; unknown versions and unknown binding fields are rejected. JSON projection
requires three arrays: `modelBindings`, `modelBindingOperations`,
`modelAgentLifecycle`. Existing fields retain their meanings. New configuration
fields are the exact model, harness and member-intent digest; no secrets.

Bindings have `(agentId, memberId)`, a stable `bindingRef`, `bindingRevision`,
`configuration`, `operationId` and `phase=active`. Configuration contains
`schemaVersion=2`, model, harness and intentDigest. Model IDs are not normalized.

### Records of older versions (#2464)

- A logical record with a `mode` field is read as it is. The mode is ignored and
  the model is used. The member-intent digest never covered the mode, so it stays
  valid; the digest of the old operation receipt is kept as written and is not
  recomputed. The field goes away the next time the row is written.
- A connection or native record (`authKind`) has no reader any more. Opening the
  store deletes it with its operations, and clears the model of the launch row that
  referred to it. The agent stays; the user selects a Magpie model for it.

Operations retain `(agentId, memberId, operationId)`, requestDigest, expectedRevision,
bindingRef, candidate, phase and resultRevision. The digest is SHA-256 of UTF-8
canonical JSON (sorted keys, compact separators, Unicode preserved) containing
version=1, agentId, memberId, expectedRevision and configuration. Terminal receipts
are immutable; resultRevision describes that operation, not the current binding.
Cleanup records are keyed by agentId, with cleanupPending.entityToken/destroyAttempt.

Successful launch rows may carry `modelBinding={bindingRef,bindingRevision}`. This
is a snapshot reference, not current configuration. It requires root schema 4.
Old schema-3 binaries refuse the whole schema-4 store; enabling it is not a
reversible downgrade. A residual legacy JSON import cannot overwrite schema 4.
Adding the nullable launch column alone leaves a legacy root at schema 3; old
readers ignore that column. It does not repeat historical ghost-row migration.

## Logical binding format

The configuration record is closed: integer `schemaVersion=2`, `model`, `harness` and `intentDigest`. The runtime derives the digest from the stable member ID, harness and exact logical model. The durable request digest also covers the expected revision and the Cell coordination plan. Gateway endpoints live only in the in-process execution result.

A caller resolves an owned agent and member with `gateway_binding(app, params, supports=...)`. The daemon supplies the harness capability predicate. Pass the closed selection to the returned coordinator's `configure_selection` method. Use `status` or `cancel` for the same member. New operations and prepared retries check the live directory. A terminal replay reads the original receipt while the gateway is offline. Before launch, `GatewayModels.prepare_launch` checks the pinned binding, pending and cleanup markers, and Cell intent on both sides of provider I/O. For session recovery, pass the session's saved logical model ID. A change to the resolved group member preserves that ID. A renamed or missing ID requires explicit reconfiguration.

A saved session uses its original member, harness, session reference and logical model ID. Reconfiguring that same ID on the same binding preserves the private transcript root. Restore pins the current revision for the new launch and checks it before and after gateway preparation.

## Transaction boundaries

All conditions and mutations use one existing StateDatabase transaction. Prepare
checks cleanup → same operation digest/receipt → other prepared → expected revision
→ new-ID capacity. A partial unique index enforces one prepared per binding.
Finalize/cancel commit binding and terminal receipt together. An agent cleanup
marker blocks every member's prepare/finalize/cancel. Marker takeover, rollback and purge
compare the exact incarnation and attempt; purge deletes the three tables' entries
for that agent in one transaction. A different incarnation is untouched.
Every write validates the resulting projection before commit; invalid output rolls
back. Prepared references match an existing binding. Finalized receipts share its
reference and cannot claim a later revision. A cancelled initial attempt at revision
zero may retain a different reference from the binding created by a later attempt.

The default capacity is 10,000 retained operations per binding. A supplied limit
must be an integer from 10,000 to 2,147,483,647; it is trusted local settings input,
not a configure payload field. Invalid capacity blocks only a new ID after earlier
checks. Full capacity does not block existing-ID replay, cancel, finalize or reads.
Receipts have no expiry/eviction. Ordinary whole-document writers must carry exactly
the committed model projection, or fail; they cannot erase or revive operations.

Errors consume existing `mobe.error.codes`: configuration-invalid (validate /
invalid-connection or operation-limit-setting), conflict (bind / revision-mismatch,
operation-digest-mismatch, operation-already-completed), incomplete (bind /
operation-in-progress, destroy-cleanup-pending), capacity-exceeded (bind /
operation-capacity). Data is a closed classification, never exception/upstream text.
The gateway maps incomplete configuration to HTTP 409. The existing `agent.start`
MethodSpec declares its closed phase/reason diagnostics; no new transport is added.

## Runtime admission and destruction

Application writes use typed commands through the existing StatePersistenceAuthority.
An accepted cleanup write joins its original settlement before releasing the destroy
reservation. The caller cannot time out and leave an unobserved late marker.

Agent start resolves the saved binding. Lifecycle projections, desired-state launch
rows and Cell config digests retain bindingRef/bindingRevision. Restore refuses an
absent/stale snapshot. Cell facts also read the binding before the first successful
launch; the selected member's harness/model must match its recorded intent digest.
The digest includes binding revision, never grant state or Key bytes. Key rotation
and revocation do not become configuration drift or trigger a reconcile restart.
No legacy model default or ambient credential fallback is allowed for bound launches.

No granted key goes into a terminal, because the terminal host stores its environment
on disk. Without a Magpie model, a granted model key (also `default-claude`) refuses the
start with `INTERACTIVE_KEY_CONNECTION_UNSUPPORTED`. A granted service key, or one whose
purpose is unknown, stops no start: the `warnings` of `agent.start` and the daemon log
name its entry. Unbound launches with the sign-in of the program
itself are unchanged.

Destroy marks cleanupPending by immutable Agent.agent_id before destructive effects,
even with zero bindings; every member's new configure/start is blocked. Failure before
entity deletion can roll back only the same live incarnation and destroy attempt.
After authoritative deletion, purge removes bindings, operation receipts and marker
in one transaction. Recovery retains markers when the registry is unreadable and
purges only proven absent incarnations; a same-name replacement is untouched.
Ordinary stop leaves bindings and receipts intact. Cleanup marking promotes schema 4
even for a legacy agent without bindings, with the downgrade refusal described above.

`agent.destroy.preview` adds modelBindingCleanup counts. The field is optional in
the wire schema for compatibility with older results; this server always emits it.
Confirmation hashes
include non-secret binding/operation state, so intervening configuration invalidates
the preview. Failed destroy and idempotent replay preserve
MODEL_CONFIGURATION_INCOMPLETE / bind / destroy-cleanup-pending and entityDeleted
(true, false, or null when registry outcome is unknown). No Key enters that result.

## Agy and schemaVersion 2 logical model bindings

Selecting an Agy logical model returns
`MODEL_COMBINATION_UNSUPPORTED` with `phase=admission` and `reason=runtime-option`
before provider lookup, binding preparation or a Cell write. Starting or restoring
an existing Agy logical binding returns the same error before worker launch. The
result carries no gateway address or credentials. Native Agy launches without a
logical binding continue to use the existing harness configuration.

## Public configuration

`agent.model.configure`, `agent.model.status` and `agent.model.cancel` require the
trusted local operator and an owned local agent. `name` resolves to its immutable
incarnation. Optional `member` defaults to the agent URI; the actor-name alias is
normalized to that URI. A supplied member must be a harness member in that Cell.
All three have module-level MethodSpecs, closed params/results/errors and HTTP POST
projections. There is no worker permission or caller-provided trusted identity.

Configure requires `operationId`, `expectedBindingRevision` (zero for an initial
binding), `expectedCellRevision` and one of these closed configurations.

- Pi, Claude and Codex accept a logical selection with `harness` and the
  exact `model` from the gateway catalog. A missing model returns `TARGET_NOT_FOUND` with `phase=validate`
  and `reason=model-not-found` before preparation. Status returns the saved
  logical configuration with `schemaVersion=2` and the binding revision.
- A Jev selection uses `harness=jev` and an instance-qualified
  `model`. A single ordinary gateway inference to `/v1/systemone` validates the
  selection before preparation. A gateway refusal returns `SERVICE_UNAVAILABLE`
  with `phase=validate`, `reason=gateway-refused` and numeric `gatewayStatus`.
  An operation replay after preparation reuses the probe. If the daemon stops
  after sending the probe but before recording preparation, a retry can send
  another probe. The saved logical configuration carries `schemaVersion=2`.

The server derives `intentDigest`. A separate start reads the saved binding and
checks its revision and Cell intent before handing execution inputs to the worker.
When `agent.start` or `routine.add` saves a requested model before launch, a
configure refusal keeps its exact code, message and closed error data instead of
folding to `DAEMON_ERROR`; a failed `routine.add` removes its registration and
starts nothing.

Preparation atomically stores the candidate and the original Cell member's kind/model
(including absent keys). Its immutable coordination plan contains schemaVersion=1,
cellId, expectedRevision and previousIntent. Digest version=2 includes that plan.
Existing uncoordinated operations keep digest version=1 and remain readable; public
cancel refuses them with `coordination-unavailable` because compensation is unproven.
SQLite candidate_json uses a `mobe-model-operation/v2` envelope containing
configuration and coordination. JSON operations include the closed coordination
object. Readers from stage 4a reject these new operation shapes instead of ignoring
the recovery data; no automatic downgrade is available after the first such write.

Configure performs prepare → Cell CAS → proof read → applied checkpoint → finalize.
Cell writes use the existing Cell editing service with the original incarnation ID.
The global persistence fence never spans Cell I/O. Per-Cell coordination serializes
this daemon's configure/cancel requests; external writers are checked by Cell CAS.
A failed/unknown Cell effect leaves prepared durable and launch blocked. A retry
with the same ID, digest and expected revisions resumes; a different digest conflicts.
The operation's terminal receipt is immutable even after a later configuration.

Cancel requires operationId and expectedBindingRevision. It first persists the
cancelling choice, then restores only kind/model while retaining other Cell changes.
Unknown results or conflicting member intent keep the blocker. A proof read permits
the compensated checkpoint and atomic cancelled receipt. A crash between compensation
and its checkpoint can be retried without another Cell write. Configure cannot finalize
an operation already cancelling; a finalized operation cannot be cancelled.

Status is read-only: current binding and the requested/pending operation receipt are
distinct. Cell revision and intentMatches are null when observation is unavailable.
`runtime=not-verified` never claims a running process. cleanupPending is observable;
it refuses new configure/cancel and start across every member of that incarnation.
No operation response contains Key bytes. Transport deadlines do not cancel durable
configuration writes; after a lost response, inspect status or explicitly retry the
same operation ID and payload, never a newly generated ID.

`mobe config set modelBinding.operationLimit 20000` writes the existing private
settings.json atomically and offline, preserving other settings. Default=10000;
valid range=10000..2147483647. It affects the next new operation. Invalid/unreadable
settings refuse new IDs; replay/cancel/finalize of existing operations remain usable.
The offline writer has a single exact import exception in both CLI architecture
gates; the shrink-only baselines are unchanged. Its count, path and public symbol
are pinned, and extra imports remain violations. No configure/status/cancel business
operation is exempted from daemon requests.
Capacity refusal maps to HTTP 409 with bind/operation-capacity. Additional closed
diagnostics include bind/cell-revision-mismatch, cell-intent-mismatch,
agent-incarnation-changed, state-unreadable and cell-outcome-unknown; see MethodSpec
for the authoritative per-code reason lists.
