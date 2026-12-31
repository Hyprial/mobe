# E2E-032: switching the viewed organization in `mobe gui`

Runner: `run-org-switch-browser.py` (isolated; run it locally, no CI
workflow runs it, see "CI" below).
Scenario package: `_org_switch/` (`phases.py` for the Python run and
assertions, `browser.mjs` for the browser steps). Shared browser-scenario
pieces: `_gui_browser/` (`session.py` for the processes, `page.mjs` for the
browser launch, the handoff and the request recorder).

This scenario covers the sidebar organisation switcher, the roster of the
selected organisation and the automatic refresh when the user opens the
机器 tab. It follows acceptance row 4 (F3) of the
[GUI launch plan](../../docs/design/gui-single-launch-plans-2026-11-15/1e-4-stage-f-acceptance.md).

The sidebar selection belongs to the current window. Selecting a different
row leaves the user on the current page. Opening that row's roster reads
the selected directory. The 机器 tab now appears in the organisation's
top-level tab list. Entering it refreshes the list and directory together.
The scenario creates two root organisations locally and joins none.

## Preconditions

- Use Linux or macOS for the shared runner's daemon socket and process
  group checks. Build the native actor engine with Rust 1.93.1 and
  `MOBE_BUILD_NATIVE=1 uv sync --extra test`. Install Node, npm and the
  dependencies in `gui/node_modules`. From a source checkout `mobe gui`
  runs `npm run build` before serving `gui/dist`.
- A browser found by `gui/tests/support/browser.mjs`:
  `MOBE_BROWSER_EXECUTABLE`, an installed Google Chrome, or the Chromium of
  the `playwright-core` version locked in `gui/package.json`. It runs
  headless. The repository has no Python browser driver; the runner calls a
  Node script for the browser part.
- The runner checks Node, npm, Playwright and the browser before starting
  the daemon. A missing tool or a failed browser probe produces BLOCKED
  (exit 2) with the reason.
- `real_environment_required: false`: one throwaway root under the short temp
  root (`/private/tmp` on macOS, `MOBE_TEST_TMP_ROOT` when set) holding
  `HOME`, `MOBE_HOME` and `HARNESS_STATE_DIR` for daemon/GUI children, and
  isolated `HOME`, XDG config/cache/data/state, `TMPDIR`/`TMP`/`TEMP` and
  `npm_config_cache` (0700) for the Node/browser process (keeping
  `PLAYWRIGHT_BROWSERS_PATH` or an existing host default Playwright browser
  cache when unset). The runner refuses a root under the account HOME. No
  credential, no identity issuer, no `mobe init`, no `mobe login`.
- The runner invokes `tests.support.gui_home prepare --home
  <root>/home --state-dir <root>/state --owner e2e-org-switch --json`, which
  commits the owner and a synthetic device record so the connected GUI treats
  the home as device-ready. It writes no first-run record. The daemon uses
  the disposable registry fixture for both local creations.
- The daemon is `mobe daemon run`, a plain child of the runner in its own
  process group, with `MOBE_NETWORK_ISOLATED=1`, empty Zenoh endpoints,
  `MOBE_PEER_DISCOVERY=0`, `MOBE_SERVICE_AUTOINSTALL=0` and
  `MOBE_DAEMON_AUTOSTART=0`, and without proxy variables. It must report
  itself isolated (`IsolatedDaemon.require_network_isolated`). `mobe gui`
  rejects `MOBE_OWNER` (`GUI_OWNER_OVERRIDE`), so neither child carries it;
  the owner comes from the prepared settings.
- `mobe gui --no-open --json --port 0 --stdin-stop` is the second child,
  with the same environment, the daemon driver and the default session TTL.
  Its startup record's `handoff_path` must be a 0600 regular non-symlink
  `launch.url` owned by the current user inside the throwaway root, and `url`
  must be a loopback `http` URL matching `port`.
- Budgets: daemon socket 60 s; GUI startup record 300 s (it includes the
  production build); browser script 180 s; every browser wait 30 s; leftover
  check 15 s.

The membership check requires a verifiable target. When an isolated daemon
reports an authority with `syncState=unknown`, selection stops after the list
read. Record the failure and sync states. Keep the isolation and membership
checks in place. A simulated successful trace does not certify this run.

## Steps

1. Prepare the isolated home and start the daemon. Create two organisations
   with `mobe org create e2e032-a-<nonce> --json` and
   `mobe org create e2e032-b-<nonce> --json`. Read `org.list` over IPC.
2. Start `mobe gui`. Open the private handoff in a 1440 × 900 browser
   window. Verify the loopback origin, connected shell, removal of
   `launch.url` and absence of a URL fragment.
3. In the `open` phase, open 当前组织，点击切换. Read both `data-org` values
   and the row whose button has `aria-current="true"`. Wait for the initial
   organisation's `org.network` reply.
4. In `switch`, select the other row. Wait for the menu to close and for
   the membership check to finish. Reopen the menu and check the current
   organisation and work page before opening the roster.
5. In `roster`, click 组织名册 on that row. Wait for fresh network and
   member replies and check the 成员 panel, the owner's row and title.
6. In `refresh`, click 机器 in 组织页签. Wait for the panel and new list,
   network and member replies. Reopen the switcher to check the selection,
   close it and capture the page.

The recorder observes browser requests and responses without intercepting
traffic or providing answers. It keeps the phase, method, organisation ID,
HTTP status, envelope status, dispatch and error codes. Network replies
contribute shape information, list replies contribute authority sync states,
and membership replies contribute only the
distinct directory IDs. The request boundary is recorded as three booleans.

- Teardown, always: browser script, browser, `mobe gui` (one `shutdown`
  line on its stdin), daemon (`mobe daemon stop`, then the daemon lock);
  each started process group (`daemon`, `gui`, `browserScript`, and the
  detached Chromium browser group whose PID is written atomically to
  `browser.pid` before `chromium.connect` and observed live via a watcher)
  and child-reported PID (`host`, `browser`) records `process_birth_identity`
  at launch or observation time. Any `SIGTERM`/`SIGKILL` is strictly fail-closed:
  signalling a group requires both live members and a live leader matching its
  recorded `process_birth_identity` (`observed == birth`). Reused PIDs/PGIDs
  (`observed != birth`) are marked dead without signalling, and any group or
  child-reported PID whose birth identity is missing (`observed is None`,
  including when the leader exited while descendants remain), whose PGID/PPID
  provenance fails (even if already dead), or whose PID is unparseable or out
  of range (`<= 0` or `> 2147483647`) is recorded as unverified, never
  signalled, and fails OS-07. Read the daemon's own logs (`<state>/logs/*.jsonl`
  and the child's stdout) for counts, then remove the root.

## Assertions

- **OS-00** requires the prepared owner and two distinct local organisations.
  Each listed row must match its creation name and directory ID.
- **OS-01** requires the consumed handoff, both IDs in the switcher, the
  original organisation's label and a different target.
- **OS-02** checks the initial network read against the initial organisation.
  Every network request must use a listed ID. Selection, roster and machines
  each require one successful `org.network` for the target and one successful
  `orgfs.members` with only its directory ID. A reply in an earlier phase
  cannot satisfy the next phase.
- **OS-03** requires the same work page after selection. The membership check
  calls `org.list` successfully once, then `org.network`, then `orgfs.members`.
- **OS-04** verifies the roster's independent reads without another `org.list`.
  The selected row and members page title must match the fixture and the
  signed-in owner must appear as 所有者 · 我.
- **OS-05** requires one enabled 机器 tab, its selected state and visible
  panel, one successful `org.list` and the target reads above. The title
  and selected ID must still match after the refresh.
- **OS-06** rejects `org.fetch`, `org.use`, cross-origin HTTP requests,
  authorization headers and grant values in request URLs.
- **OS-07**: after teardown none of the process groups the runner started and
  none of the pids its children reported (the GUI host, the browser) is
  alive (any survivors are force-killed before removing the root, and any
  survivors after `stop()` or force-kill still fail OS-07), the throwaway root
  is gone, and on macOS `launchctl list` succeeds and the number of launchd
  jobs labelled `com.mobe` is the same integer before and after.

Deliberately not asserted:

- The contents of the machine list. A local organisation can have an
  empty directory, and the report does not retain machine names.
- The daemon's `orgfs.update.rejected` warnings with reason
  `supplier-not-member`. On the prepared home, which never went through a
  real login, they start after the first `org create` and every one names
  the node itself as the supplier (measured 2026-11-21: 48 of 166 daemon log
  lines per run). Every page read still answers `200` with `ok: true`. The
  counts are recorded in `result.json`, not asserted.
- Which organisation appears first. The browser reads the active row.
- The order of the independent detail reads.
- Ordering or late answers (acceptance row 5, F3.1) and failed reads (row 3,
  F2.1): the isolated daemon cannot produce them on demand.

## Evidence

The runner prints `RESULT <status> E2E-032 <step>` per assertion, one
`EVIDENCE OS-REQUESTS` line with the recorded requests (phase, method, `org`,
status, error code), and a final `RESULT <verdict> E2E-032 org-switch-browser`
line, and writes `result.json` plus the screenshot to
`<artifacts>/E2E-032/` (`MOBE_E2E_ARTIFACTS`, else `$MOBE_E2E_ROOT/artifacts`,
else `./e2e-artifacts`). `result.json` also holds the fixture's org rows, the
page facts, the daemon log counts (`supplier-not-member`,
`orgfs.update.rejected`, error lines, with the line total as positive
control), child exit codes, the started process groups and reported pids,
and the launchd counts. No token, cookie, session id or handoff URL is
recorded; quoted child output passes through a scrubber that removes grant
fragments and long opaque tokens.

## CI

No workflow in `.github/workflows/` runs `E2E-032` directly. The
`gui-acceptance` job that ran it belonged to `gate-gui.yml`, which the public
repository does not carry. `tests/tooling/ci/runner/test_ci_e2e_baseline.py`
still checks that the scenario stays in the release inventory.

Run it standalone:

```sh
npm --prefix gui ci --ignore-scripts --no-audit --no-fund
export MOBE_BIN="$PWD/.venv/bin/mobe"
uv run python contract/e2e/run-org-switch-browser.py
```
