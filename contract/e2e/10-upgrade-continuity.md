# E2E-010: upgrade a running deployment without losing continuity

Status: executable; fully automated in a disposable local environment.

This scenario closes the acceptance dimension that E2E-005 and E2E-002/003 do
not: **upgrading a deployment that is actually running.** E2E-005 exercises the
`uv` install/upgrade/uninstall mechanism and version resolution but never boots
a daemon; E2E-002/003 restart the *same* version. Neither crosses a version
boundary while a daemon, its connectors, a registered interactive session, and
in-flight messages are live. This runner does, and asserts the deployment comes
back on a *different* version with no lost work.

The version boundary is genuine. The **old** version is `v0.5.5.5`, the first
formal release after the rename to `mobe` and the current stable; it still
carries the upgrade-safe channel logging fix of `acc00a82d`. It is installed
whole and unmodified except for its synthetic version stamp. The **new**
version is the candidate under test. `v0.5.1` is the pre-rename package (old
script name and environment prefix) and is not a supported upgrade start: by owner principle there is no
old-name migration or compatibility (t1rd ruling, 2026-12-07).
`MOBE_E2E_UPGRADE_FROM` remains an explicit diagnostic override. The runner
probes the old executable's help to select `daemon upgrade` or legacy
top-level `upgrade`; its synthetic version stamp must not determine the
command surface. An already-loaded channel older than the logging fix
cannot be retroactively repaired by installing a newer package, so keeping the
old `nightly` baseline made this continuity assertion permanently red.

The main case is explicitly **upgrade-continuity-same-interpreter**. It sets
`UV_PYTHON` to the initial interpreter and checks that the installed interpreter
minor version remains unchanged. This isolates package continuity from a Python
migration; it does not claim that an unpinned old CLI's default upgrade is safe.

The unsupported historical path is retained separately:
`python contract/e2e/run-upgrade-pre051-limitation.py` pins the pre-fix tree
`bbe80d4402394916a87f54ca2a605d0bdc71e0e1` and requires the exact `rich.table`
import failure after a successful old-channel startup. Its named
`KNOWN-LIMITATION` result is not a supported-upgrade gate pass. A different
failure or unexpected success fails that limitation check and requires review.

`python contract/e2e/run-upgrade-cross-minor-limitation.py` separately starts
v0.5.2 on Python 3.12, asks uv to use 3.14, and requires the old CLI's
`identity_transaction` import failure (product card `3066f189`). Neither known
limitation is a skip or supported-upgrade pass.

Lifecycle trigger: once the interpreter-pin fix ships (target v0.5.4), add a
forward case whose baseline contains the fix, whose `UV_PYTHON` is unset, and
whose uv default is 3.14; it must succeed while retaining the initial interpreter.
When the oldest supported baseline contains the fix, retire the cross-minor
known limitation and promote that forward case to the main continuity gate.

It reuses E2E-005's isolation: a temporary
`UV_TOOL_DIR`/`UV_TOOL_BIN_DIR`/`UV_CACHE_DIR`/`HOME`/`XDG_CONFIG_HOME`, a test-owned
`GIT_CONFIG_GLOBAL`, `UV_PYTHON_DOWNLOADS=never`, `MOBE_PEER_DISCOVERY=0` (the
macos-host runner is a production host; the throwaway daemon must not join its
mesh), and no inherited `PYTHONPATH`, `MOBE_DL_BASE`, or `MOBE_TRACK` (it would
let the installed old daemon import the candidate's source or contact an ambient
channel). Legacy Git source redirection (`mobe.git` -> disposable bare remote)
is retained ONLY for the pre-cutover `v0.5.5.5` install and its cutover upgrade
to the candidate. Post-cutover candidate track checks run against a disposable
loopback `MOBE_DL_BASE` wheel channel (`_runner_shared/wheel_channel.py`) and
`install.sh`. The real Forgejo repository
is **read once** — a `git fetch` of the old tag, with the host's own
credentials — and never written; ambient uv tools, caches, Python installs, and
home/Harness state are neither read nor changed. Every `MOBE_HOME`,
`HARNESS_STATE_DIR`, socket, and worker process is disposable and test-owned;
the runner terminates only daemons and workers it spawned.

Connectors are exercised through the same fake-worker seam as E2E-007 (a worker
that signals readiness on the inherited `MOBE_LARK_READY_FD` and idles), so no
Lark credential or network is used and the scenario is not gated on external
accounts.

## py upgrade semantics

The legacy `v0.5.5.5` release's `mobe upgrade` resolves the highest PEP 440
version tag and runs `uv tool install --force --compile-bytecode git+<url>@<tag>`.
When the resolved tag changes and a daemon is running, the command then
gracefully stops that PID and launches the upgraded daemon through the same
file-backed, new-session `daemon run` path as `mobe init`. The result reports
the PID and package version before and after the restart. `--no-restart` is the
explicit escape hatch; with no running daemon the restart is skipped and
explained. A restart failure exits nonzero while retaining
`upgradeCompleted: true` plus the resolved tag and commit.

On the post-cutover candidate, script installs (`install.sh` / `install.ps1`)
consume `<MOBE_DL_BASE>/wheel/<track>/SHA256SUMS` and record the active track,
wheel asset name, SHA-256 digest, and tool directory in
`$XDG_CONFIG_HOME/mobe/install.json`. `mobe daemon upgrade status`,
`mobe daemon upgrade`, and `mobe config set updateTrack` operate on that wheel
track and receipt rather than Git tags or `settings.json`.

## Preconditions

- `uv`, `git`, and `curl` are available and dependency downloads are allowed
  when the disposable uv cache is empty.
- The checkout is installable via the production-form Git SSH requirement and
  carries an `mobe` console script; its current version may be development or
  stable because the disposable clone constructs the test version boundary.
- No production credential, socket, daemon, or `~/.mobe` state is needed; the
  runner owns every daemon PID and worker it starts.
- Every explicit `init` probes the installed CLI and uses `--no-service` when
  supported. Legacy releases without that option retain their direct-launch
  interface; a failed help probe stops the scenario rather than assuming it is safe.

## Steps

1. Clone the current checkout, rewrite only the disposable clone to an old
   development version, and publish its version tag into a disposable bare Git remote.
2. Install the old package through the current canonical source and verify
   that `mobe version` reports the expected old package version.
3. `mobe init` to boot the running deployment; record the daemon PID.
4. Start the configured Lark adapters and confirm they report online, are
   recorded in desired state, and record their worker PIDs.
5. Start a real old-package stdio Channel child through an MCP client, and
   confirm `mobe daemon status` reports its build/protocol and owner-fence telemetry.
6. Register an additional interactive session over daemon IPC and confirm it
   via `identity.whoami` and `mobe daemon status`. It stays registered and
   unfinished across the upgrade, as a user's would; the runner no longer ends
   it with the old release's `session.unregister` before upgrading (KP-238).
7. Send two in-flight messages and capture their stable `messageId`s plus the
   first message's pre-upgrade `deliveryId`. Capture the public `Agent.agent_id`
   of the Channel, interactive session, and driver from the installed old
   package's registry reader. The reader opens only a disposable SQLite backup
   obtained through a read-only source connection; its normal schema opening
   never writes the running fixture registry or exposes `entityToken`.
8. Publish version tag `v0.4.0` to the disposable remote and run `mobe upgrade`
   under the live daemon; confirm the result reports the exact tag and commit,
   old/new PID and package version, and a completed automatic restart. The same
   held-open old MCP client must survive the upgrade with the same stdio child.
   Read the Channel, session agent and driver records through the installed
   new public registry, require their original agent ids to remain unchanged,
   and pin their current canonical entity URIs. A recreated incarnation or a
   different entity address remains a failure.
   The registry's static `covers` paths select impact checks; they do not
   establish a passing execution of this scenario.
9. The upgraded daemon explicitly refuses the held-open old Channel (t1rd
   ruling 3, 2026-12-08): it has no `session.register` and keeps no shim for
   it. The old child stays up and logs `METHOD_NOT_FOUND` for its own retired
   session calls on its stderr, its `harness_whoami` is answered with
   `sessionRegistered: false` under the new daemon epoch, it makes no
   current-generation tool call under the new epoch (its calls to the old
   daemon before the upgrade do not count), and `mobe daemon status` lists no interactive
   session for it. Members come back through `agent.start`.
10. Before the session agent starts again, the desired state and
    `mobe daemon status` list no interactive row, and
    `mobe agent config rebind <session agent> --source <private copy of its config> --dry-run`
    passes the same quiescence proof a real rebind takes (KP-238). The copy has
    directories 700 and files 600, which rebind requires of every staging entry. Then
    `mobe agent start --json` starts it under a fresh session
    with the same id address. There is no real program in its terminal, so this
    proves the registration and nothing about a program.
11. Look at both messages in FIFO order with `message.query`, restart and look
    again: each still waits once. The new daemon runs with its default sender
    check (`MOBE_SENDER_AUTH_MODE=enforce`), where the driver has no session,
    so nothing is fetched or acknowledged and any unauthenticated external
    write claiming an agent URI is refused with `SENDER_NOT_AUTHENTICATED`.
    Then the owner sends a third message, which waits last. An Agent the old
    version registered with `mobe agent attach` keeps its id, address and
    message, receives another, and stays not running through both restarts.
    Because pre-removal `attach` never stored an external PID or session
    handle, the local operator is responsible for stopping any legacy external
    process before invoking the first explicit `mobe agent start` (live
    session takeover belongs to `#2984`). That first start flips
    `custody: external -> daemon` via CAS before launch; if that lifecycle
    launch fails before a harness is established, `custody=daemon` stays
    persisted (not rolled back) while no running harness or desired-state row
    is recorded, its cell is repaired, and a later `mobe agent start` retries
    idempotently. Under explicit non-default
    `MOBE_SENDER_AUTH_MODE=observe` (`#3010`), unauthenticated external writes
    log `send.sender_unauthenticated` instead of blocking, so operators using
    `observe` must stop any legacy external process beforehand. After restart,
    full-state reads wait at most 30 seconds on light `ping.restorePending`;
    a restore timeout or IPC failure remains a failure, never an invented
    empty inbox.

Removed checks, with the reason and where the replacement lives:

- The check of the CLI foreground `mobe agent start claude` launcher's
  generated config: S7 (`a749be6544`) replaced that launcher with the
  daemon-managed member terminal and S9 deletes it, so the object no longer
  exists. S10 acceptance item 9 covers the replacement (the daemon-managed
  Claude member terminal starts after the upgrade).
- `new-channel-daemon-restart` and `new-channel-replay-restart` (t1rd ruling
  (a), 2026-12-09): both held a new-package stdio Channel open as a
  self-registering interactive session across daemon restarts. After S9 the
  Channel runs only as a launch-owned member, so the object under test no
  longer exists. S10 acceptance items 3 (an ordered daemon stop and start takes
  over live member terminals) and 9 take them over; until S10 lands nothing
  covers them, and this scenario must not be read as covering them.

## Assertions

- The isolated `uv` install boots a live daemon on the old package version from
  the canonical source.
- Starting the configured adapters brings them online and records them in
  desired state.
- On the old daemon the interactive session registers and is visible to
  `identity.whoami` and `mobe daemon status`, and it is still registered when
  the upgrade starts.
- `mobe upgrade` moves the running deployment to the `v0.4.0` tagged commit,
  reports `resolvedTag` + `resolvedCommit`, and records exact before/after
  `{pid, epoch, version}` facts. Both PID and epoch change, the after-version
  equals the installed version, and `restartRequired` is false. A legacy old
  CLI can omit both epoch fields: in that case old init/ping and an independent
  serving replacement ping must prove the epoch change and match the reported
  PID/version. Partial, null or wrong reported epochs fail; CLI success alone
  is never generation proof.
- Under an isolated `HOME` the old CLI's supervisor restart is refused by
  contract (`contract/daemon-lifecycle/service-supervision.md`, operating homes
  must be the account home; KP-237). Only the exact refusal after a completed
  upgrade (`UPGRADE_RESTART_FAILED`, `upgradeCompleted` and `upgraded` true,
  `supervisionReason: service-account-home-mismatch`, `before` equal to the old
  daemon's `{pid, epoch, version}`, no `after`) records `upgrade-auto-restart`
  as BLOCKED. The runner then stops the old daemon with
  `mobe daemon stop --expected-epoch <old epoch>`, starts the new one detached
  with `mobe daemon start`, requires a fresh serving daemon on the new version
  (new PID and epoch), and continues every other assertion. The overall verdict
  is then BLOCKED, never PASS; any other upgrade failure is a FAIL. The
  automatic restart itself is verified on a real account home at release
  acceptance.
- On the upgraded deployment, building the candidate wheel from the clean seed,
  publishing it on track `stable` via a local loopback `MOBE_DL_BASE`, and
  installing it through `install.sh` writes a schema-1
  `$XDG_CONFIG_HOME/mobe/install.json` receipt whose `wheel_asset_name`,
  `wheel_sha256`, `wheel_sha256_index`, `digest_verification`, and `tool_dir`
  match the published wheel without restarting the running daemon.
  `mobe daemon upgrade status --json` reports `installKind: script`,
  `track: stable`, the local wheel-track `source`, and `availableDecision: current`;
  `mobe daemon upgrade --json` resolves as a daemon-quiet no-op (`upgraded: false`,
  matching `resolvedSha256`, `restartRequired: false`, epoch unchanged).
  Switching via `mobe config set updateTrack nightly --json` updates only the
  receipt's track, `mobe daemon upgrade status --json` reports the HTTP 404
  missing-track error, and `mobe daemon upgrade --json` fails
  `UPGRADE_CHECK_FAILED` without falling back or disturbing the daemon, before
  `mobe config set updateTrack stable --json` restores the receipt.
- All connectors recover online with fresh worker PIDs after the upgrade
  restart.
- No interactive row survives the upgrade: the desired-state document and
  `mobe daemon status` list `interactiveSessions: []`, and
  `mobe agent config rebind --dry-run` on the session agent is not refused with
  `AGENT_CONFIG_REBIND_NOT_QUIESCENT` (KP-238).
- The session agent registered on the old daemon starts again on the upgraded
  daemon in a terminal under a fresh session: the same id address, a new session generation, listed among the daemon's agents.
  Nothing on the upgraded daemon registers a session by hand; the retired
  `session.register` is not a replacement surface.
- The held-open old Channel is explicitly refused rather than carried over: the
  same stdio child survives the upgrade, its retired session calls come back
  `METHOD_NOT_FOUND`, its `harness_whoami` reports `sessionRegistered: false`
  under the new epoch, it never makes a current-generation call, and no
  interactive row appears for it.
- Pre-upgrade role names remain historical inputs. Current post-upgrade session
  and driver reads/sends use the independently pinned entity URIs;
  supported bare CLI ACK aliases still exercise their normal public resolver.
  Neither legacy send-address acceptance nor a weaker lease is introduced.
- `mobe doctor`/`ps` generation data is additive and does not claim that durable
  registration is a live process-health signal.
- Both pre-upgrade in-flight messages survive the automatic restart with stable
  `messageId`s and fresh `deliveryId`s, preserve FIFO order, and wait once each
  after a second restart. Fetching and acknowledging are covered by unit tests.
- The rows the old version wrote stay readable on the new version (C48):
  `message.query` shows the original body, `kind` is `message`, and a row written
  with `--on-behalf-of` keeps its origin. That view carries no `summary`;
  `tests/daemon/application/transport/channel/summary/test_pending_shape.py` and
  `tests/daemon/delivery/origin/test_inbound_origin.py` cover a row without one.
  The old send-help probe chooses the applicable summary form; it does not
  infer schema behavior from the fixture's synthetic version stamp.
  The same probe selects grouped `message send` or the pre-grouping top-level
  `send` command. Only an explicit missing `message` group permits that legacy
  probe; an import error or other failed help command remains a failed gate.
- The source checkout, real Forgejo `dev`, ambient uv directories, and
  production Harness state remain unchanged.
