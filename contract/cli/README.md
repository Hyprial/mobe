# CLI command-surface contract

`surface.json` is the canonical inventory of the Typer/Click application used by
the installed `mobe` console entry point. It includes every command path,
including groups and hidden commands, plus arguments, option spellings, stable
literal defaults, choices, deprecation/visibility flags, and first-line help.

Regenerate it from the repository root:

```sh
uv run --python 3.12 python scripts/verify/update_cli_surface_snapshot.py
```

The generator selects fresh private `HOME`, `XDG_CONFIG_HOME`, `MOBE_HOME`,
and `HARNESS_STATE_DIR` directories before importing the application. It only
walks registration metadata: it does not invoke commands, start a daemon, or
contact one.

A PR that changes the command surface must update `surface.json` in the same PR
and explain why in the PR body. A removal or rename of a command introduced
after CLI refresh #1830 requires an explicit reason. The main pytest suite shows
removed, added, and changed command paths and options, then prints the exact
regeneration command.

## Implicit daemon start

Before the single request of a business command, the CLI tries to connect to
the home's socket (no frame is sent). Only when that connect fails (no socket
file, connection refused) it starts the daemon once through the launch
primitive and then sends the request once; nothing is ever retried. A daemon
that accepts the connection and answers `DAEMON_UNAVAILABLE` is reported as
before and never restarted. The start is implicit: it never installs an OS
service unit (only `init`, `daemon start` and `daemon service install`
register one), and it prints one notice on stderr, so stdout under `--json`
stays exactly one JSON object.

- Never started implicitly: `daemon status|start|run|stop|restart`,
  `agent top`, `daemon service *`, `daemon upgrade *`, `doctor`, `profile *`,
  `login`, `logout`, `init`, `version`, `help`,
  `socialware`, and the commands that work with no daemon: `adapter add`,
  `adapter remove`, `agent tiers` (including `probe`), `org context import`.
  `ping` and `shutdown` never start one either.
- A command run inside an agent session (a complete or partial worker binding
  in the environment) never starts the daemon.
- `MOBE_DAEMON_AUTOSTART=0`, those commands and agent sessions leave
  stdout and stderr byte-identical to a CLI without this feature: the decision
  is made before any output.
- On a home with no owner the daemon runs in bootstrap and answers a method it
  declares but cannot serve yet with `ACCOUNT_REQUIRED` itself; the CLI keeps
  that text and adds `data.nextSteps: ["mobe login"]`. A method name the
  bootstrap daemon does not know stays `METHOD_NOT_FOUND`.
- A `METHOD_NOT_FOUND` for any method but `ping` and `ps` costs one `ping`
  (1 s, no restore wait, never starts a daemon). When that daemon reports a
  `version` different from the CLI's, the code stays `METHOD_NOT_FOUND`, the
  message keeps the daemon's text and names both versions, and `data` gains
  `daemonVersion`, `cliVersion` and `nextSteps: ["mobe daemon restart"]`. Any
  other probe outcome returns the daemon's answer unchanged.
- `daemon restart` on a bootstrap daemon restarts it; `before` and `after`
  carry `phase: "bootstrap"`.
- `mobe init` never logs in. On a home with no owner it starts the bootstrap
  daemon and prints the launch result with `phase: "bootstrap"`, `owner: null`
  and `nextSteps: ["mobe login"]` (exit 0); it has no `identity`, `device`,
  `verificationUri` or `userCode`. A bootstrap daemon that is already running
  gets the same `nextSteps`. The macOS shell invokes the idempotent
  `mobe init --service --json` for the selected home before each GUI launch. It
  requires exit 0 and the JSON boolean `service.ok` to be `true`.
- `mobe login` on a home with no owner (a bootstrap daemon answers, or no daemon
  answers and the home has no owner) is one daemon operation: one
  `auth.login.begin` with `until: "serving"`, the verification URL and user code
  on stderr (the browser opens unless `--no-open`), one `auth.operation.get`
  with `waitSeconds`, and on Ctrl-C one `auth.operation.cancel`. The result keeps
  the keys `ok, identity, device, daemon, migration, pending, verificationUri,
  userCode` (plus `nextSteps`). When a successful local `org.list` is empty,
  `nextSteps` starts with `mobe org list` so the user can check again after
  discovery. An empty list does not establish that this account has no memberships.
  A device that cannot be registered is exit 0 with
  `device.ready: false` and `device.retry: "serving-start"`; Ctrl-C after the
  identity is committed exits 130. A login that ends before the identity is
  committed with a failure the daemon recorded on the auth operation returns that
  operation's code and fixed message (for example `USER_ID_INVALID`), with
  `data.state: "failed"`; nothing was written. When the daemon stops after the identity commit and before serving, the result
  has `data.identityCommitted: true` and `data.nextSteps: ["mobe daemon start"]`;
  its code is the code recorded in `completion.failure` on the parked
  `auth.operation.get` reply (for example `FORWARDING_TARGET_INVALID` or
  `IDENTITY_UNBOUND`), with one stage-neutral fixed message that names only the
  code, and when no specific code was recorded (none, or generic `DAEMON_ERROR`)
  the code is `SUBMIT_OUTCOME_UNKNOWN`. A serving daemon on a home with no owner
  refuses with the daemon's own `IDENTITY_CONFLICT`. `login --no-daemon` does not
  exist.
- `mobe provider login <provider> --subscription` is one daemon operation in
  the same way: one `user.provider.login` with
  `kind: "subscription"`, then at most two `user.provider.login.status` calls with
  `waitSeconds`, in order (one for the verification URL when the flow began
  without it, one for the end). The URL and user code go to stderr once and no
  browser opens. Ctrl-C sends one `user.provider.login.cancel`. `done` is exit 0
  with `ok, provider, operationId, state`; `failed` and `canceled` are
  `MODEL_AUTH_UNAVAILABLE`; a flow still open after the waits is
  `SUBMIT_OUTCOME_UNKNOWN` with `nextSteps: ["mobe provider list"]` and is not
  cancelled. `--stdin` with `--subscription` is `INVALID_ARGUMENT`.

## 0.5.5.2 group and migration behavior

All groups, including the root, print help and exit 2 on a bare invocation.
The exact exceptions are `init` (initialization), `daemon upgrade` (upgrade
report), `agent tiers` (tier report), and `routine templates` (template list).
Each exception has an owning decision and reason in
`tests/shell/cli/surface/test_cli_group_help.py`; traversal asserts equality,
not just membership.

| Removed top-level group | Registered path |
| --- | --- |
| `service` | `org service` |
| `fs` | `org fs` |

`host` remains top-level. `daemon service` remains the supervisor group, not
the destination of `service`. Removed paths have no alias and do no work.
They exit 2 with empty stdout, including under `--json`, and exactly one stderr
line: `moved: mobe <old argv>  →  mobe <new argv>` plus a newline.
There are two spaces on each side of the arrow; remaining arguments are kept.
No fabricated JSON result is emitted for these usage errors.

## Adapter route configuration

`mobe adapter route list`, `candidates`, `add`, and `remove` operate through
the local daemon. They require the daemon to be reachable and do not fall back
to direct local configuration or observation-store access when it is unavailable.
The existing adapter operator policy applies: worker requests, explicit
actor/session claims, and matching interactive process identities are refused.
Successful output retains the existing route configuration and reload receipt.
Configuration-domain error codes and messages are preserved; unexpected local
exceptions now cross the standard IPC error boundary and may receive a
`DAEMON_ERROR` code.

## Local member terminal

`mobe agent start HARNESS --name AGENT [--member MEMBER]` sends `agent.start`
with `mode: interactive` for Claude, Pi and Codex.
With a local input and output TTY the CLI then runs the same
attach operation as `mobe agent tui attach AGENT [--member MEMBER]`. Redirected
I/O and `--json` return the start receipt with `attachCommand` for reconnection.
Headless start continues to use `mode: headless`.

When a managed member confirms readiness, the daemon records activity for the
agent incarnation that started it. `agent list` reports this in `lastActiveAtMs`
using the usual one-minute write interval. A failed, rolled-back or unconfirmed
start leaves the timestamp unchanged.

When the default member confirms startup and reports its native session ref,
`agent.start` records the harness and ref in that agent incarnation's history.
While the member is live, a harness-bound reuse returns `AGENT_ALREADY_RUNNING`.
After `agent.stop`, or after reconciliation observes that the program ended,
the same agent can move to another harness. Its `harnessHandover` includes
`previousHarness`, `previousSessionId` and `contextCarriedOver: false`.
A released named member starts fresh.

The attach command queries `agent.tui.attach` through local operator IPC. It does
not implicitly start a daemon. With redirected I/O or `--json` it reports the
current `terminalState` and `attachCommand` without opening a viewer. On a TTY,
the viewer uses the local terminal until it exits or the operator detaches with
`Ctrl+\`. The member continues running. The next query carries the previous opaque terminal reference. The
same reference finishes the command. A new reference opens its viewer. A run
of 20 pending replies (250 ms between polls) returns `terminalState: pending`
with the reconnection command. After Claude exits, explicitly resume its saved
`sessionRef` with `mobe agent start claude --name AGENT --resume SESSION_REF`,
adding `--member MEMBER` for a named member. Pi uses the same command with `pi`
in place of `claude` and requires a unique saved native session for the requested
working directory. An offline Pi session that exits before writing its first
transcript may have a retained `sessionRef` with no native history to resume.

Codex attaches only to the TUI; the daemon owns the companion app-server.
Resume an existing Agent with `mobe agent start codex --name AGENT --resume THREAD_ID`
(and `--member MEMBER` when applicable). The requested thread is not replaced
with a fresh one. Interactive Codex declares `SESSION_LIFECYCLE` as `NATIVE`
through `app_server`.

- **Linux verified.** After an orderly daemon restart, the new daemon adopted
  the live TUI and app-server on the same thread. The local PTY viewer detached,
  restored terminal settings, and reconnected to the same pair.
- **macOS UNKNOWN.** Verification requires the same restart, thread identity,
  and viewer detach/reconnect checks on a native macOS PTY.
- **Windows UNKNOWN.** Verification requires working local IPC for hc and Codex,
  terminal handoff to a native Windows console, and the same restart, thread
  identity, and viewer detach/reconnect checks there.

The Linux verification ran offline. Authenticated model turns remain unverified.
The CLI does not choose the remote endpoint or disable approvals.

### Managed headless Codex recovery

For Agent home P2 and Magpie, a new headless Codex thread can be ready
before it has a rollout. Its ID stays local to the connection until the
first `turn/start` attempt. Restarting an unused worker starts a new thread.
Once a turn may have been submitted, the worker exposes the original ID
for normal session synchronization even if the reply was lost. A saved
or explicitly requested ID is never treated as evidence of an empty thread.

If an older launch saved an ID without a rollout, first verify the owner,
the selected `MOBE_HOME`, the Agent and its private native root. For Magpie,
check `mobe agent model status AGENT --json` against the expected binding.
If the root is wrong or history is needed, stop here and recover the correct
root and original transcript. A missing file alone cannot establish that
the thread was unused.

Only if the operator explicitly chooses a new session for a single-member
Agent, record the previous ID and launch options, then run
`mobe agent stop AGENT --json`. This releases **all** of that Agent's launch
intents, including the automatic resume target. Check that `removed` names
the expected connector. The native files and saved model binding remain,
but a released Magpie session can lose eligibility for explicit resume.
Verify the binding again and run
`mobe agent start codex --name AGENT --headless --json` without `--resume`.
Check `running` and `mobe agent list --json`. An accepted start alone does
not confirm readiness. Do not apply this procedure to an Agent with other
members that must keep their launch intent.

## PAC launch validation

Ordinary workflow and routine compilation validates the shape of explicit
`launch.harness`, `launch.provider`, and `launch.model` values. Plan output
preserves those values. Workflow submission and routine registration also
use this schema, so an incompatible or retired selection can pass compilation
and fail at worker startup. Expansion preview and completion check explicit
selection compatibility and enforce the trusted tier ceiling.

For `launch.tier`, the authoring CLI or daemon supplies the first declared
candidate in that exact tier. Plan output includes the resulting launch
fields, and authored YAML retains its `tier` value. A PAC node's
`requires.tier` continues to set the minimum tier for candidate selection.

## Restarting a held PAC worker

The workflow owner can run `mobe workflow worker restart GRAPH ACTOR` after a
daemon outage. Inspect the affected task and check the work already performed
before continuing. In a graph with `on_failure: hold`, a system-expired
request with an authored relative timeout can receive that budget again.
The task waits for the replacement worker and all other prerequisites.
Only the new request starts its clock. Use its request ID for completion.

This is a manual action. Repeating it during startup keeps the pending start.
A retry while the old deadline is still valid preserves that deadline.
An expired fixed deadline or parent limit returns `WORKFLOW_DEADLINE_EXPIRED`.
A closed graph returns `PAC_GRAPH_CLOSED`. The owner cannot use this operation
to reopen an explicit failure as a timeout. `workflow reset` still applies
only to a set flag.

## Routine plan validation

`mobe routine plan <file>` reads the named UTF-8 file on the CLI host and
sends its contents and diagnostic label to the local daemon for validation and
plan projection. A readable file therefore requires host daemon IPC that
supports `routine.plan` and is subject to the daemon's restore gate and
ordinary IPC errors; there is no local-validation fallback. Managed workers can
use their restricted relay, which retains `ROUTINE_SCHEMA_ERROR` while replacing
detailed error messages and data with a generic message. Worker relay frames have
a strict 8 MiB limit including their JSON envelope; host IPC has its own buffer
limit. Failure to read the file remains a local
`ROUTINE_SCHEMA_ERROR` before a daemon request. Successful text and JSON plan
shapes retain the existing fields and formatting.

The IPC request and response readers use an approximately 8 MiB buffer bound.
JSON encoding and escaping count toward the request frame; a read can cross the
boundary in its final chunk. Large files or plan responses that previously fit
local validation can therefore fail at the IPC boundary, so 8 MiB is not a
promised exact file-size cutoff. Oversized requests can close the connection;
oversized responses can produce `IPC_RESPONSE_TOO_LARGE`. No automatic fallback
or retry bypasses that boundary.

`mobe agent top` obtains the human-readable process metrics from the daemon
using `top.inspect`; this requires a daemon that supports that method. Text mode
adds five seconds for sampling to the configured IPC round-trip timeout. The
combined request has one timeout budget rather than the former separate IPC
and local sampling budgets. Sampling failures display unavailable metrics. The
`--json` form continues to use `top.snapshot` and does not sample processes.
## Grant simulations

`mobe agent grant <actor> check` and `visibility` evaluate hypothetical
inputs through the daemon. A readable command therefore requires a serving
daemon, is subject to its restore gate and ordinary IPC limits, and has no
local simulation fallback. The supplied caller and flags describe the scenario;
they do not authenticate a caller, read the grant ledger, or authorize an
operation. The actor argument remains unused by these two simulations.
Both verbs reject the retired `--hosted` flag. The targets table contains the
address, kind and status. Agent and target results omit `hosted` and `hostedBy`.

The host CLI keeps its existing success shapes and error formatting. The new
IPC methods use canonical `ENFORCEMENT_ERROR`, `ENFORCEMENT_SCOPE_INVALID`,
`VISIBILITY_ERROR`, and `VISIBILITY_SCOPE_INVALID` wire codes. The CLI maps
the scope errors to their previous lowercase codes and retains the prior
uncoded constructor-error display. Managed workers may use these methods via
their bound relay. The relay preserves the wire error code but replaces error
messages and data with its generic failure, so guest error details are not
identical to host diagnostics. The relay's frame limit includes its envelope.
`workflow inspect --node NODE --context` reads the graph snapshot from the
running daemon. The daemon's configured state directory, owner and node identity
are used for actor association. This command requires the daemon; the prior local
snapshot path could succeed while it was unavailable. Requests during daemon
restore receive the standard restoring error, and the restricted worker relay
does not expose this method. A guest's earlier local database may differ from
the daemon's graph. Malformed or unreadable store failures cross the IPC
boundary as `DAEMON_ERROR`.

## Business commands on a daemon without an account

A daemon running in the bootstrap phase (a home without an owner) refuses every
method the serving daemon answers with the one code `ACCOUNT_REQUIRED` and
`data {reason, phase, method}`, whether the method is a declaration or is still
served only by the router's own branches (`ps`, `agent grants`, `message ack`,
`workflow ...`, `routine add`, `outbox prune`, and the worker and session
methods). The CLI translates nothing. A method name no daemon answers stays
`METHOD_NOT_FOUND`. Before this change the router-only names answered
`METHOD_NOT_FOUND` in the bootstrap phase.

## `mobe gui --json` startup stream

`gui-startup-record.v1.json` is the machine contract for the stdout of
`mobe gui [dev] --json`: JSON Schemas for the startup record and the failure
object, the exit statuses, the consumer checks and a corpus of examples. It is
the stable surface a launcher (a native shell, a script) may rely on; keys outside
`startupRecord.required` are informational.

- Line 1 of stdout is the startup record (`ok: true`, `record_version: 1`) or a
  failure (`ok: false`, optional `code`, `error`, optional `data`). After a
  startup record at most one more line follows, a failure that says why the
  session ended (for example `GUI_ASSETS_EXITED`, or `GUI_BACKEND_EXITED` with the `contract-mock` driver). Progress and warnings go to
  stderr.
- `--port 0` asks the host to bind a free loopback port: `port` and `url` always
  name the port the host bound (never 0). In `dev` mode `url` is the host's
  origin, not the Vite server's.
- `--stdin-stop` makes EOF or a `shutdown` line on stdin stop the GUI like
  SIGTERM but with exit status 0 (POSIX only; refused with `INVALID_ARGUMENT`
  elsewhere). Without the flag stdin is not read. Children are reclaimed; a
  daemon the launcher started or borrowed is left running. A stop that arrives
  before the startup record is written exits 0 with NO stdout line: a consumer
  must treat "exit 0 and no line" as a clean stop, not as a protocol error. A
  stdin that is non-blocking is not EOF; only real EOF or a `shutdown` line
  stops the GUI. A stop that arrives while the command is already cleaning up
  after another outcome is ignored, so that first outcome's status and failure
  line stand.
- With `--no-open`, `handoff_path` names a private one-time file holding
  `<origin>/#grant=<grant>`. The path is absolute in the host platform's form:
  POSIX `/...`, or on Windows a drive-letter (`C:\...`, `C:/...`) or UNC
  (`\\server\share\...`) path; relative, drive-relative and rootless paths are
  refused. On POSIX the file is mode 0600; Windows has no mode bit, so its
  privacy rests on account-private directory access, not on 0600. The record,
  the failure and stderr never contain the grant or the upstream bearer.
- `backend_pid` is `null` and `backend_endpoint` is `""` for the daemon driver
  (2026-11-19, owner-approved): the host serves the request-http dispatch inside
  its own process, so the host (`frontend_pid`) is the only child besides the
  optional Vite server (`assets_pid`) and no backend process or address exists.
  A consumer must read a null `backend_pid` as "no separate backend process"
  and must not treat a missing pid as a failed start. The `contract-mock` driver
  keeps an integer `backend_pid` (the Node mock) and a loopback
  `backend_endpoint`. No key was added or removed and `record_version` stays 1,
  because `backend_pid` already allowed `null`.
- `backend_owned` is `false` for the daemon driver (2026-11-20, owner-approved;
  it was `true`): the launcher starts no backend child and does not own the
  daemon, which outlives the GUI and is never stopped by closing it. The
  `contract-mock` driver launches its own loopback child and keeps `true`. No
  key was added or removed and `record_version` stays 1.
- A failed start carries `data.stages_seconds` and, per child, `data.children.<name>`
  with `pid`, `exit_code` and a redacted `log_tail`.
- `business`, `note` and `handoff_note` are human-readable text and may be
  reworded without a version bump: one launch path, one Python session host, the
  daemon as the only real backend (`mobe gui` ensures it; `contract-mock`
  remains a source-only test driver). The former
  informational key `m1_source` was removed; `record_version` stays 1 because it
  was never required.
- `dev_tools` and `api_docs` are optional booleans (added 2026-11-17; a consumer
  must read an absent key as `false`). `dev_tools` is `true` when the launch asked
  for the developer tool layer (`--with-dev-tools`, or `dev`, which implies it).
  `api_docs` is `true` only when the session host confirmed that it serves the API
  docs page: tools on, the daemon driver, and the docs files present. Neither key
  is an address: the docs page is opened from the tool panel of the GUI.
- `live_source` is an optional boolean (added 2026-11-17; absent means `false`):
  the page is served from the GUI source through the Vite dev server behind the
  host (`--live-source`, or `dev`). `hot_reload` equals it. The Vite port is not in
  the record: `url` and `port` are the host's, the only public ones, and
  `assets_pid` identifies the dev server child. `mode` is `dev` exactly when both
  `live_source` and `dev_tools` are on; it is informational.

`tests/tooling/contracts/cli_startup/` validates the examples and the record the
real `startup_payload` builds. A change to a required field or its meaning bumps
`version` and `record_version` together. Widening the `handoff_path` pattern to
Windows absolute paths (2026-11-23, owner-approved) keeps version 1: no host
changes what it writes. A Windows host already wrote these paths and the pattern
now admits them; a POSIX host still writes `/...`. A consumer that validates
with the old pattern refuses only records it already refused.

## Installation upgrades

The macOS shell uses the user-level install receipt at
`${XDG_CONFIG_HOME:-~/.config}/mobe/install.json` as its sole installation
record. The optional `install.tool_dir` field in a schema-1 wheel receipt is
an absolute path to the uv tool root containing `mobe/`. The shell checks for
an executable `mobe/bin/python` under that root. Older receipts may omit the
field and use the documented legacy uv lookup.

The Python and native readers accept a UTF-8 JSON object up to 64 KiB with
integer `schema: 1` and an `install` object: `method` is `wheel`, `track` is
`stable`, `nightly` or `internal`, `installed_version` and `wheel_asset_name`
are 1–1,024 ASCII letters, digits or `.!+_-`, and `wheel_sha256` is 64 hex
digits. When present, `tool_dir` is a non-empty platform-absolute string of at
most 1,024 characters without NUL or `..` path components. Unknown fields are
not used by the native shell. [Shared fixtures](install-receipt-fixtures.json)
check receipt shape independently of executable resolution. See
[macOS interpreter resolution](../../packaging/clients/README.md#interpreter-resolution).

`mobe daemon upgrade` upgrades a script installation from the track recorded in
`install.json`. The active distribution must identify a local wheel with the
receipt's filename and installed version. A SHA-256 digest in the distribution's
archive metadata must also match the receipt. `mobe config set updateTrack`
changes the track for the installation at the next upgrade. An older release
requires explicit downgrade approval. This command also works before the
home is created. With an initialized home, both it and
`mobe config set autoUpgrade true|false` use `autoupdate.configure`.
Developer installs reject both settings with `INVALID_CONFIGURATION`.

`mobe config get [<key>]` reads back every key `mobe config set` writes
(`autoUpgrade`, also as `auto-upgrade`; `updateTrack`; `forwarding.mode`;
`org.fetchSource`; `dispatch.reminder`; `modelBinding.operationLimit`) through
the daemon's IPC-only `config.get`. With a key, `--json` prints
`{"ok":true,"key":...,"value":...}` and the human form prints the value alone.
Without a key it prints `{"ok":true,"settings":{...},"invalid":[...]}`, or one
`key = value` line per setting. A value that cannot be read is `null` in
`settings` and listed in `invalid`; asking for that key, or for an unknown key,
fails with `INVALID_CONFIGURATION`. A developer install reports
`updateTrack: null` and `autoUpgrade: false`. Before the home exists,
`mobe config get updateTrack` reads the installation receipt without a daemon,
as `config set updateTrack` writes it. A home without an account (the bootstrap
daemon) refuses `config.get` with `ACCOUNT_REQUIRED`, as it refuses
`autoupdate.configure`. `mobe --version` and `mobe -V` (as the first argument)
are `mobe version`, including `--json`.

A matching wheel digest or an exact full version match (including the local
build suffix) gives `availableDecision: current`. Scheduled and manual upgrades
skip installation in that case unless the operator explicitly passes `--force`.
Distinct local builds with the same public version and different digests remain
eligible. The downloaded wheel must match the manifest SHA-256. The installer
checks the staged executable's `version --json` before switching and restores
the previous tool if the active check or receipt publication fails.

For a developer installation the command exits successfully, including before
`mobe init`. The JSON result includes `ok: true`, `upgraded: false`,
`skipped: true`, `installKind` and a human-readable `skipReason`. For package
index installs the hint includes `uv tool upgrade mobe`.

`mobe daemon upgrade status --json` reports `installKind` (`script`,
`developer-index`, `developer-vcs` or `developer-local`), `track`,
`currentVersion`, `availableVersion`, `autoUpgradeEnabled`, `pendingRestart`
and `pendingRestartState`. Developer installs have null track and available
version. For a script install, a manifest lookup failure leaves `availableVersion`
null and supplies `availableError`. An available wheel adds `availableDecision`
(`current`, `upgrade` or `downgrade`). A pending restart has state `waiting`,
`applied` or `unverified`. The state compares the installed version on disk with
the running daemon, with or without a pending record: it is null when nothing is
listening, and also null without a record when the two match. A waiting or
unverified restart sets `restartRequired: true` and
`restartHint: "mobe daemon restart"`; otherwise these fields are false and null. A scheduled run that installed a wheel but
has not activated it records `lastRun.wheelInstalled: true` and
`lastRun.upgraded: false`. On startup, the daemon reconciles the pending record against its own serving generation and full package version (including the local build suffix). A match clears the marker and sets `upgraded: true, restartRequired: false` on the corresponding run. A new PID by itself or a matching CLI version does not confirm activation.
If the service manager cannot run, installation is not undone and no
unsupervised restart is attempted.

When the daemon recovers a scheduled upgrade that ended before reporting a
result, `lastRun` records `ok: false` and `code: "UPGRADE_INTERRUPTED"`.
With a running daemon, `scheduler.retryAt` reports the next queued retry as
an ISO 8601 timestamp, or null when no retry is queued. `scheduler.nextRunAt`
is the earlier of the retry and the regular slot. When automatic upgrades are
on and no retry is queued, `mobe doctor` shows the next regular run time from
`nextRunAt` alongside the previous failure. The top-level result retains the
last recorded outcome even when the daemon is offline.

## Daemon proxy

The local operator can configure the selected home before login. The
[operator guide](../../docs/guides/daemon-proxy.md) covers setup and troubleshooting. The
[daemon proxy contract](../daemon-request/daemon-proxy.md) defines selection,
saved exclusions, and revision handling. These commands use the same request
path as the settings editor.

| Command | Effect |
| --- | --- |
| `mobe daemon proxy show` | Read mode, saved address if Custom, exclusions, revision and source. |
| `mobe daemon proxy set auto` | Use the daemon’s launch environment and supported system settings. |
| `mobe daemon proxy set off` | Select direct transport for modules that use the setting. |
| `mobe daemon proxy set custom --stdin` | Read a single credential-free HTTP proxy URL with port from a pipe. |
| `mobe daemon proxy reset` | Save Auto with empty exclusions. |
| `mobe daemon proxy test` | Check the saved revision against the public Cloudflare trace endpoint. Provides a separate direct comparison when a proxy is selected. |

Use `--json` for a single machine-readable result. Repeat `--no-proxy` on
a set command for each host, suffix or address to save. Each write replaces
the full setting. Supply `--expected-revision` for a conditional write or
let the command read the current revision. The CLI removes one final LF or
CRLF from piped input. The daemon validates and normalizes the address and
exclusions. The CLI displays the returned settings when the revision advances
by one or stays unchanged for a no-op. A malformed result or any other
revision gives `SUBMIT_OUTCOME_UNKNOWN`. On conflict or an uncertain outcome,
run `mobe daemon proxy show` before deciding whether to submit another write.

Running `mobe daemon proxy test` explicitly requests the public check, including
the direct control. It sends no draft or caller-supplied destination.
`--expected-revision` pins the test to a specific saved revision. The result
names each attempted route and its status. A failed selected route exits
with status 1 and `ok=false` even when the control succeeds. A bypass is
reported separately. Observations are transient and may include public exit
addresses, so avoid sharing the output without reviewing it first.
