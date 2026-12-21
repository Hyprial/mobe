# GUI Browser Acceptance Suite

End-to-end browser acceptance tests driving the real `mobe gui` / `mobe gui dev` CLI, the Python session host, Contract Mock, isolated real `mobe daemon run`, and headless Chromium.

## Layout

```text
gui/tests/acceptance/
  support/
    home.mjs        Isolated temp roots (`withRoot`), `cleanEnvironment`, `prepareDaemonHome`, `withSourceWorktree`, driver filter (`MOBE_ACCEPTANCE_DRIVERS`)
    ipc-proxy.mjs   Minimal network helper: `freePort` and `startIpcDropProxy` (fault-injection proxy on daemon AF_UNIX socket)
    cli.mjs         `mobe gui` / `mobe gui dev` launcher, startup JSON / private `launch.url` handoff checks, process-group cleanup (`terminateGuiAndCheck`, `stopChild`)
    daemon.mjs      Isolated `mobe daemon run` startup, `ipcCall`, readiness polling
    browser.mjs     Playwright Chromium launcher, HTTP `probe`, chat layout capture, ordinary App & dev-tools browser flows, and the shell navigation helpers (`openFromPlus`, `openContacts`, `openOrganisation`, `openChatPage`)
    assertions.mjs  Built dev-tools path enumeration and Settings read-only catalog assertions
  shell/
    lifecycle.acceptance.mjs   Ordinary App driver parity, `gui dev` handoff consumption, launch expiry, SIGTERM reclamation
    settings.acceptance.mjs    Settings wired & read-only checks for both drivers
    dev-tools.acceptance.mjs   `--with-dev-tools` matrix (`N`, `N-daemon`, `M`, `D`) and `/docs` Try-it-out checks
    live-source.acceptance.mjs Live-source HMR/reload (`L`, `L-plain`) and `gui dev` over real daemon (`L-daemon`)
  org/
    org-create.acceptance.mjs   Org creation on both drivers (Contract Mock `success`, real daemon: nullable publication, owner row, duplicate creation), and sub-org creation and two-step deletion
    org-unknown.acceptance.mjs  Dropped `org.create` and follow-up `org.list` responses, no write replay, and manual read recovery
    org-surfaces.acceptance.mjs Organisation tabs, read-only files, member removal preview, and invalid-link join refusal
    org-page.mjs               Shared organisation app start (daemon or Contract Mock), navigation and redacted request observations
  agents/
    agent-create-loss.acceptance.mjs  G6 `agent.create` lost response without retry
    lark-unbind.acceptance.mjs        Lark adapter conditional unbind across 5 non-replaying IPC-drop scenarios
  chat/
    chat-mock.acceptance.mjs    Contract Mock chat workspace reads (`conversations.history`), send, and recovery state
    chat-daemon.acceptance.mjs  Real-daemon 1:1 chat happy path, reply, messageId parity, idle and foreground reads, IPC-drop recovery, legacy id, and daemon SIGTERM restart recovery
    group-daemon-flow.acceptance.mjs  Real-daemon group chat list, subscription isolation, messages, reply, departed member names (`G1–G5`, `G10`, `G12`), create-dialog keyboard accessibility at the desktop width (`G11`), and the 390px phone home screen (sidebar is the home, no conversation can be opened before the recent list)
    group-daemon-admin.acceptance.mjs Real-daemon group chat dropped `conversations.post` recovery (`G6`), UI create + members add/remove + real `AGENT_NOT_FOUND` rejection (`G7`, `G8`), and dropped `conversations.create` retry (`G9`, `G12`)
  feed/
    feed-mock.acceptance.mjs    Contract Mock feed (`feed.blocks.*`) at 1440 and 390: search-paste resolution by original reference in the current `feed.blocks.recover` read, tag filter and its exit, comment continuation (`conversations.post` once), 与我有关 row focusing its post, 我赞过的 emptied by unliking, share copying the `mobe://feed/...` reference and refused-clipboard leg, bell → 全部 → notifications page and bell → row → device page, and zero legacy `feed.*`/`conversations.recap(s).*` calls
    feed-unavailable.acceptance.mjs Real-daemon acceptance verifying 13 live `feed.blocks.*`/`conversations.block.edit`/`conversations.members.publish.set` methods are served, the 14 retired `feed.*`/`conversations.recap(s).*` names are absent from catalog/OpenAPI/session, the bell reads the operator inbox through IPC and HTTP, and the unpaired view explains the local scope with no cards, plus end-to-end live group human recap creation, author edit, publish, whitelist toggle, chat/search `mobe://feed/...` resolution, feed interactions (like, save, tag filter, reply), and unpublish
```

Every `.acceptance.mjs` file allocates an isolated temp root (`withRoot`), ephemeral loopback port (`freePort()`), isolated `MOBE_HOME` / `HARNESS_STATE_DIR`, and its own Playwright browser instance so individual acceptance files can still be invoked standalone without shared state.

## Running

The daemon needs the native actor engine; build it first as described in [CONTRIBUTING.md](../../../CONTRIBUTING.md#开发环境). Then build the GUI (`npm --prefix gui run build`) and run with proxy variables unset so loopback HTTP/WebSocket traffic never routes through an external proxy:

```bash
env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
  npm --prefix gui run test:acceptance
```

- Concurrency: `test:acceptance` runs `node --test --test-concurrency=1 'tests/acceptance/**/*.acceptance.mjs'` (quoted so `/bin/sh` passes the recursive glob to Node's test runner). File-level execution is serialized (`--test-concurrency=1`) because source-mode `mobe gui` runs `npm run build` (`vite` with `emptyOutDir: true`) into the shared `gui/dist/` directory on every non-live launch, so running multiple acceptance files concurrently races on `gui/dist/assets`. Per-file isolated roots, ports, and homes are preserved so individual acceptance files can still be invoked standalone.
- Driver filtering: set `MOBE_ACCEPTANCE_DRIVERS=contract-mock` or `MOBE_ACCEPTANCE_DRIVERS=daemon` to run one driver side; skipped legs/tests emit `NOT_RUN <name> <reason>`.

The direct reply, group reply and latency scenarios send incoming Agent messages over local IPC without launching a harness. Only their isolated daemon processes set `MOBE_SENDER_AUTH_MODE=observe`, matching the polling control. These scenarios check message identity, delivery and rendering. The daemon sender tests cover session enforcement separately.

## Reproduce group latency (#1284, #1286)

Run one checkout at a time with its own editable installation, GUI dependencies and Chromium. The opt-in runner uses the normal CLI build, an isolated daemon, one human and two local Agents. It does not match the CI acceptance glob. From the checkout root run

```bash
env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
  node gui/tests/acceptance/latency/run.mjs > /tmp/subscription-results.json
```

For a polling control copy only `gui/tests/acceptance/latency/` into the same location in a separate checkout of `036f262084`, then run that checkout's command with `--polling` and a different output file. Use `--smoke` for a short wiring check. `--replay` runs the two original rounds and the idle check. The default adds 100 consecutive sends and 100 passive receives (C) to the original rounds.

- A excludes one warm-up post and measures 14 browser sends and 14 incoming messages. B measures 14 pairs of posts about 1.2 seconds apart and another 14 incoming messages. The control anchors pairs to a completed history read. Incoming offsets vary across the old two-second interval. The recorded `previousReadToSend` gives the actual offset in the control.
- `samples` contains individual durations in milliseconds. `groups` reports the median, nearest-rank p95 and actual count for each metric. `refetch` requires an observed `_fetch` inside that request's `refresh`. A timing hook loads only from the temporary fixture directory in isolated Python processes. Host matching allows 5 ms of clock skew at each browser boundary and preserves signed differences. Missing, ambiguous or reused host spans fail the measurement. To check attribution independently run `npm --prefix gui run test:unit -- tests/acceptance/latency/report.test.mjs`. A missing Resource Timing entry has no body duration and increments `missingBody`.
- `total` ends at DOM insertion of the real receipt ID. The starting point is the captured click for posts and the IPC send for inbound messages. `clickToPending` tracks the provisional row separately. `receiptToEvent` can be negative because the independent stream may win the race. The browser observes the reader resolving and matches the useful history response by ID. Wall-clock alignment across processes has millisecond uncertainty. DOM insertion does not measure screen paint. The 60-second visible idle check requires zero history requests on the subscription build and positive reads on the control.

## Actor Backend (`MOBE_ACCEPTANCE_ACTOR_BACKEND`)

- `native` (default): the engine the daemon ships with. Without a compiled `mobe._core.actors` the daemon refuses to start.
- `reference-abi`: only for telling a native defect from an existing failure, by repeating the failed file on both backends. It is removed together with that backend (#1679).

No workflow runs this suite; run it by hand before a change to the daemon or the GUI that needs it.
