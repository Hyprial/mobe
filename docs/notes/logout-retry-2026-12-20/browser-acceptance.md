# Account login recovery in the original window

Issue #611, PR #1382, target `dev`. This follow-up completes the browser checks
left open in [the initial note](README.md). Times below are UTC on 2026-12-20.

The shared account settings page uses
`gui/src/features/account/impl/connected-account-actions.ts`. A receipt with
`state=unknown` allows a manual retry only when the matching login operation
also has `completion.stage=stopped` and a failure record. On reload, the port and
the status projection must both follow a pending login before any older unknown
receipt. The operation list can arrive in either order.

## Live device authorization on macOS ARM

**PASS** with an isolated, previously bound home, real Chrome, the source GUI
and the serving daemon. The full logout and reauthorization used `ce50e35ab`.
The browser stayed on the same GUI origin. Authorization was confirmed in a
separate browser window. The CLI only launched the host and observed process
status. No CLI login, daemon restart or manual state repair was needed.

| UTC | Browser action and result |
| --- | --- |
| 02:01:23 | Opened an existing conversation. Recorded one rendered message and compared its ID and text in memory. |
| 02:01:39 | Confirmed local logout. `auth.logout` returned HTTP 200, completed. The same daemon PID moved from serving to bootstrap with a new epoch. The old rows disappeared. The account page offered login. |
| 02:01:55 | Started a device request with `auth.login.begin`. `auth.operation.get` showed pending. Left the request unapproved for its entire 10-minute window. |
| 02:11:57 | Refreshed account status. `onboarding.status` listed the same request as `cancelled` after its deadline. No extra begin occurred. |
| 02:12:09 | Clicked login once. The GUI issued one new `auth.login.begin` with a different operation ID. |
| 02:13:52–02:14:18 | After same-account approval, `auth.operation.get` returned authenticated. `onboarding.status` reported serving, authenticated and device ready. The daemon PID was unchanged with another new epoch. `conversations.list` and `conversations.history` returned the original conversation and message. The DOM contained one matching row with identical ID and text. |
| 02:18:39 | Reloaded the signed-in GUI with the additional pending-first change at `ed7824374`. Confirmed the new bundle, same origin, same serving account and exactly one matching original message again. The Python tree was unchanged. |

There were transient HTTP 503 responses during identity changes and one local
HTTP 429 `HTTP_BUSY` during initial sign-in. The window recovered. The original
nightly's socket loss and the staging issuer's rate limit remain unreproduced.
The live expiry ended in `cancelled`, so the precise stopped receipt required
the separate fault run below.

## Stopped operation and reload in Chrome

Used the real built GUI, Python session host and daemon in a fresh test home.
The lifecycle fixture in `tests/integration/daemon_lifecycle/child_entry.py`
supplied controlled identity and device workers. For one login, polling and
cancellation both raised `IdentityWorkerError` with
`IDENTITY_SOURCE_UNAVAILABLE`. The daemon generated the public receipt. The
browser used the regular request path throughout.

- **FAIL** on `9e14f491b`. After the stopped unknown receipt, refreshing and
  clicking login only read the old operation. The begin count stayed at one.
- **FAIL** on `ce50e35ab` for reload. Manual retry worked, but reloading while
  the replacement waited for approval could select the old unknown operation
  when it appeared first.
- **PASS** on `ed7824374`. Signed in, logged out and returned to bootstrap,
  observed the stopped unknown receipt with failure, refreshed and verified no
  automatic retry. One manual retry started one distinct pending request.
  Reload followed that request and exposed its cancel action. Releasing the
  controlled worker returned the same account to serving with the same daemon
  and GUI host processes. Separate reload runs covered both operation orders.
  No automatic cancellation or additional begin occurred.

## Local checks

- Two stopped-receipt tests failed on the baseline. The old-first order
  case failed on `ce50e35ab`. On `ed7824374`, both focused suites passed
  (94 tests), and `npx vitest run --maxWorkers=2 tests/features/account` passed
  (208 tests including those suites).
- GUI module boundaries, TypeScript, Vite build, production copy, structural
  limits and Python module boundaries passed.
- The two GUI daemon logout reattachment suites passed (3 tests). The broader
  onboarding and lifecycle run had 103 passes and 3 failures in
  `test_first_login_wait.py`. Its shared test helper reads `/proc/self/fd`,
  which is missing on macOS. See KP-018. This run remains a failure.
- Preview, native packaging and recreation of the original staging outage are
  UNKNOWN. The change affects the connected account port, with no new preview
  implementation or public request fields.
