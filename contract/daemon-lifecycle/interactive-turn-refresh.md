# Interactive current-run refresh

Status (2026-12-25, #2464): the daemon no longer receives these reports. Every
member runs in one terminal of the private hc core, the daemon reads its state
from hc, and the member relay with its report registry is removed. The text
below describes the reports as the remaining senders write them (the Claude
channel server and the Pi attach extension, which nothing starts any more) and
the rules of `RunLedger.refresh`; it goes away together with them.

`agent.member.turn.refresh` is the data-only current-run report that an
interactive member's carrier sends on its member relay. Turn receipts
(`agent.member.turn.started` / `agent.member.turn.ended`) cannot survive a
disconnect, a lost end pulse or a daemon restart; the refresh is the recovery
edge. It changes no delivery, settlement, turn or supervision policy.

The published `session.turn.refresh` that carried this report for
self-registered interactive sessions was retired in S9 layer B (2026-12-09),
after the interactive session table left in layer F. Calls to it return
`METHOD_NOT_FOUND`. See `docs/guides/migration-interactive-sessions-retired.md`.

Executable vectors: `turn_refresh.py` (called by `run.py` in the isolated
lifecycle runner) holds 12 open-set and producer-fence cases against
`RunLedger.refresh`.

## Daemon-managed interactive members

Each managed member reports against one terminal launch. The daemon verifies the current launch binding before dispatch. `actor`, `member` and `sessionRef` must match that binding. `sessionRef` identifies the model session, which can span multiple launches.

The daemon chooses the expected reporter at launch. Claude runs its carrier in an MCP child of the terminal program. Pi loads its carrier into the terminal program itself. The relay checks the corresponding process relationship, process birth identity and per-launch credential on each request. Pi uses the existing `worker.channel.request` envelope for inbox reads, tools and settlement. A surviving Pi extension repeats its handshake and refreshes its open turns when the daemon epoch changes.

Codex runs its app-server and TUI in two terminals of the same launch. Its carrier runs inside the daemon and uses the private report registry after verifying both terminal identities and the native thread. On adoption the new producer connects to the existing server, verifies the thread, sends hello and refreshes the open set. A verified idle thread can establish an empty open set when there are no outstanding receipts. Settling an outstanding delivery requires evidence for its native turn ID. Business requests from the carrier use the existing `worker.channel.request` envelope.

A private relay registry defined and validated the parameters and results for the four reports below. Only the carrier bound to the launch could submit them. The closed schemas exclude `channelLeaseToken`.

| Report | Effect |
| --- | --- |
| `agent.member.carrier.hello` | The carrier identifies its process generation with `producerEpoch` and reports its build, protocol version and capabilities. The daemon returns its own `daemonEpoch`, `ready` and `refreshRequired`. |
| `agent.member.turn.started` | Records one start per `reportId` for the member. A duplicate returns the recorded time. |
| `agent.member.turn.ended` | Records one end per ID in `reportIds`. Replaying an end leaves the turn count unchanged. |
| `agent.member.turn.refresh` | A surviving carrier repeats hello after daemon replacement and reports its current `openRuns` against the confirmed epoch. Duplicate or older `seq` returns `applied: false` and `stale_sequence`. A superseded producer cannot update the ledger. |

Public Daemon Request dispatch, including bootstrap, returns `METHOD_NOT_FOUND` for these four names. S5 defines `agent.tui.attach` as a System API method for the local operator over IPC.

Receipt identity is scoped to the member and terminal launch. After a daemon restart, replaying a completed report for the same launch must preserve the recorded time and turn count and must not emit a second completion. A new launch has its own receipt scope even if it resumes the same `sessionRef`.

## Request (schema version 1)

```json
{
  "actor": "agent:owner:node:name",
  "member": "main",
  "sessionRef": "session-1",
  "producerEpoch": "carrier-boot-id",
  "daemonEpoch": "confirmed-daemon-epoch",
  "schemaVersion": 1,
  "seq": 4,
  "openRuns": [{"reportId": "turn-1", "phase": "executing", "elapsedMs": 12000}],
  "capabilities": {
    "wholeSessionTurns": true,
    "preparation": true,
    "permissionWait": false,
    "producerActivity": false
  }
}
```

- All nine keys are required and no other key is accepted; a violation is
  `INVALID_ARGUMENT` before the handler runs. `schemaVersion` must be exactly `1`.
- `actor`, `member` and `sessionRef` must match the launch binding, otherwise
  `SESSION_SUPERSEDED`. A `producerEpoch` other than the one the last accepted
  hello named is `SESSION_SUPERSEDED`. Without an accepted hello whose build
  and protocol versions match the daemon (`ready: true`) the report is
  `STALE_SESSION`.
- `daemonEpoch` is the epoch the hello returned. A mismatch is not an error:
  the response carries `applied: false` and `stale_daemon_epoch`.
- `producerEpoch` is the carrier process boot identity (opaque, 1–128
  characters). `seq` is a non-negative integer that starts over in a new
  producer epoch.
- `openRuns` holds at most 64 entries. `reportId` is 1–128 characters and
  `phase` is `prepared` or `executing`. `elapsedMs`, when present, is
  producer-local elapsed time (at most 7 days).
- `capabilities` must declare exactly the four keys, all booleans. A partial
  object is malformed, not "the rest unsupported".

Response: `{"ok": true, "schemaVersion": 1, "refreshedAtMs": <daemon ms>,
"applied": <bool>, "resyncCleared": <bool>, "observationGapCleared": <bool>,
"rejectionReason": <null|string>}`.
`rejectionReason` is null for admission, or one of `stale_sequence`
(duplicate or older sequence), `retired_producer` (previously replaced boot),
`producer_history_exhausted` (bounded history cannot prove a safe transition),
`mount_unavailable` (no current fence) or `stale_daemon_epoch`. Rejection keeps
all three booleans false; `ok: true` means the observation request was
processed, not that the snapshot was admitted. `refreshedAtMs` is daemon
receipt time; it is not a turn start and not an activity time.
`observationGapCleared` has the same value as `resyncCleared` on the member
path.

## Daemon semantics

- The refresh replaces the current open set. A receipt start the carrier no
  longer lists is dropped without publishing `turn.*`: a stale observation is
  not a business turn transition. A report id the inbox already recorded as
  ended for this launch is left out of the refreshed set, so a refresh never
  reopens a completed turn.
- A receipt start and a refreshed run with the same `reportId` are one open
  run. The oldest known start wins.
- Elapsed time is provenance, not authority: `since = receipt − elapsedMs`.
  Without `elapsedMs` the start instant and turn age stay unknown (`null`),
  never zero and never the receipt time.
- Duplicate or older `seq` inside one `producerEpoch` is an idempotent no-op
  (`applied: false`). A previously unseen `producerEpoch` restarts the sequence
  and is applied while history has capacity. Replacing a producer retires its
  epoch for this mount; any later replay is rejected, even with a higher seq.
  Retired identities are never evicted to admit another producer. The ledger
  retains at most 1024 retired epochs plus the current epoch. A further
  transition latches unknown/resync-required and rejects all snapshots until
  the mount fence changes; receipts and current-producer refreshes cannot clear
  that latch. Retired epochs still return `retired_producer`. Boot identities
  have no intrinsic chronological order: an unseen boot is admitted on
  authenticated arrival, not by its string value or wall clock.
- An accepted refresh makes the open set authoritative: an evicted-receipt
  completeness gap is cleared (`resyncCleared: true`). It does not clear
  package staleness, a conflicting mount or a verified process exit — those
  still outrank it in the C precedence.
- A hello answers `refreshRequired: true` when the ledger's current producer is
  not the greeting producer or a completeness gap is open, so a surviving
  carrier knows it owes a snapshot.
- Each launch binding advances the ledger's mount; an identical mount never
  resets history. Only the current mount is retained per member; the launch
  binding, not caller data, establishes a new mount.
- Daemon restart is a new observation epoch, not persistent turn storage.
  Snapshots carrying a previous epoch are rejected with `stale_daemon_epoch`;
  before a fresh snapshot is admitted the projection is unknown. No old
  monotonic timestamps or run facts survive restart.

## Coverage negotiation

`runState.scope` is negotiated, never inferred from the carrier's name:

- `wholeSessionTurns=true` → `whole-session`; the daemon may report idle or
  in-turn for the whole member. The member's open turns count as complete only
  when the carrier is ready, the ledger is authoritative with no gap, its
  producer is the current one and `wholeSessionTurns` is true.
- absent capability (carrier never refreshed) or `false` → `carrier-deliveries`
  and therefore `unknown` / `partial-turn-coverage`. A missing capability is
  not an empty active set and does not inherit whole-session coverage.
- `permissionWait` and `producerActivity` drive
  `coverage.permissionWait` / `coverage.producerActivity`.

## Carrier behaviour

- The Claude Channel, the Pi attach extension and the interactive Codex
  carrier answer every register, refresh and heartbeat step of their inbox
  watch with the member hello, followed by a refresh when one is owed.
- A refresh failure never fails delivery or turn reporting. Retry handling of
  refused reports differs per carrier; the open cases are recorded as KP-300
  (Pi does not re-inject kept messages after an epoch change) and KP-301
  (Codex retries a refused turn report without bound).

## Non-goals and evidence boundary

The refresh publishes no `turn.*` event and never reads, fetches, settles, acks
or replies to an inbox row beyond reading which report ids already ended; it
renews no lease; it starts no worker, process or timer; it never kills,
restarts, approves or denies anything. It is not a durable turn ledger: neither
receipts nor refreshed sets survive a daemon restart.

Unit and protocol tests prove the request and response fences, ordering and
idempotency. They do not prove that a real Claude Code or Pi TUI emits these
pulses. Attended native runs are reported separately as PASS/FAIL/BLOCKED; a
skip is not a pass.
