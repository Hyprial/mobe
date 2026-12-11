# E2E-034: org network membership and leave cutoff staging acceptance (N1a / N1b / N2)

## Preconditions

- [REAL ENV] Dispatched manually via `.github/workflows/staging-org-network-e2e.yml`
  (`workflow_dispatch`) from `refs/heads/dev` with `environment: staging`.
  `real_environment_required: true`.
- Built from the dispatched SHA on a single GitHub-hosted `ubuntu-latest` runner:
  - `MOBE_TAILCAT_BINARY` — real `mobe-tailcat` sidecar binary (`./cmd/mobe-tailcat`).
  - `MOBE_TAILCAT_LABRELAY` — real local DERP relay binary (`./cmd/mobe-tailcat-labrelay`).
- Staging identity configuration injected only on the runner step:
  - `MOBE_STAGING_ISSUER` and `MOBE_PROD_ISSUER` — canonical HTTPS origins that must
    differ, and `MOBE_STAGING_ISSUER` must not match the built-in production issuer.
  - `MOBE_STAGING_ACCOUNTS_JSON` — JSON object whose `origin` equals
    `MOBE_STAGING_ISSUER` (never `MOBE_PROD_ISSUER`) and whose `accounts` array has at
    least 3 verified staging accounts matching the `scripts/ci/staging-oidc-e2e.mjs`
    shape (`U1 = accounts[0]`, `U2 = accounts[1]`, `U3 = accounts[2]`).
- `MOBE_STAGING_IMAP_JSON` is not read by the runner and not injected by the workflow.
  If the staging identity service replies `EMAIL_NOT_VERIFIED` or `emailVerified` is not
  `true`, the affected segment reports `BLOCKED` (`accounts[<i>] email not verified`).
- Every daemon runs in a fresh isolated `MOBE_HOME` / `HARNESS_STATE_DIR` with
  `MOBE_PEER_DISCOVERY=0`, `MOBE_ZENOH_GOSSIP=0`, `MOBE_USAGE_DISABLE=1`, no manual
  `MOBE_ZENOH_CONNECT`, and `MOBE_TAILCAT_DERP` pinned to this run's local labrelay.
- Missing or invalid startup preconditions emit three `RESULT <segment> BLOCKED ...`
  lines naming only the missing item (never any credential content) and exit `3`.

## Timing windows and cited constants

- Authority leave-request sweep period: `30.0 s`, cited from
  `_ORG_LEAVE_INTERVAL_SECONDS = 30.0` in
  `src/mobe/core/app/application/netendpoints/forwarding.py` (called by
  `_process_org_leave_requests_throttled` → `process_leave_requests_for_app`).
- Authority sweep window (N2 steps 3 and 7): `60.0 s` (`30.0 s` sweep period plus one
  full second round of `30.0 s` margin, because the first sweep after authority restart
  can run before OrgFS finishes syncing the leave record from the online peer `B`).
- Reachability / held-connection closure probe window: `30.0 s`.
  - Member-to-member pre-probe window (`B->C` and `C->B` in N2 preconditions): `90.0 s`
    (`60.0 s` sidecar membership roster refresh period from
    `sidecar/mobe-tailcat/internal/membership/runtime.go` plus the `30.0 s` probe window,
    because an existing member learns of a newly joined member on its next roster
    refresh). All four authority-involving pre-probes (`A↔B`, `A↔C`) keep `30.0 s`.
  - Pre-join unreachability probes poll for a fixed `10.0 s` hold period and require every
    answer to be clean (no exception, unmatched, `receivedCount == 0`).
  - Post-leave unreachability probes require `3` consecutive clean answers within the
    `30.0 s` window; any exception or match resets the consecutive count, and an exception
    is never counted as evidence of unreachability.
  - Held TCP connection closure accepts only `echo_outcome == "closed"` (never timeout or
    error).
- `org.request` polling window: `90.0 s`.
- Overall runner deadline: `1200 s` (preserves already-completed segment verdicts and
  marks every unfinished segment `FAIL code=OVERALL_TIMEOUT`).

## Steps

Login-time environment (applies to every non-interactive `mobe login --no-open --json` call
in N1a, N1b, and N2): before starting the login subprocess, the runner sets
`MOBE_FORWARDING=off` and sets both `daemon.node_id` and `MOBE_NODE_ID` to a device-shaped
identifier (`d.<32 hex chars>`, length 34, satisfying the declared device-id schema of
8–200 characters matching `^[A-Za-z0-9][A-Za-z0-9._:-]*$`). Why: the daemon launched by
`mobe login` inherits the runner's isolated loopback TCP listener (where default `auto`
forwarding fails serving start with `FORWARDING_TARGET_INVALID`), and short runner labels
such as `n1a-a` / `n1a-b` fail device-id schema validation (`DAEMON_ERROR`). After login
succeeds, the login-time daemon is stopped and `configure_and_start_daemon` restarts it
with forwarding enabled and a private Unix listener.

### Segment N1a: same-account dual-device isolation before join and join attempt

1. Log in two fresh isolated homes (`A` and `B`) non-interactively with `accounts[0]`
   (`POST /api/auth/sign-in/email` → `GET /api/auth/get-session` →
   `GET /api/auth/device` → `POST /api/auth/device/approve`). Record only the derived
   comparisons `uidEqual=true` and `deviceIdDiffers=true`.
2. Start both daemons on the local labrelay. Verify on both: `org.list` is empty,
   unfiltered sidecar roster is empty, assigned slots = `0`, candidates = `0` (never
   judged by `ps.zenoh.connect` length, which includes 32 hold-mode sockets). Run
   bidirectional `org.fetch(requestMode="neighbors")` probes with fresh random
   `org-context` publisher nonces (`A→B`, `B→A`); both must fail.
3. `A` creates a root org, enables `org.request_policy.set --accept`, and reads
   `org.address`. `B` joins via normal `org.request` (no pre-seeded roster or manual
   seats). Record any rejection's public error code and step.
4. If `B` joins, run fresh bidirectional `A→B` and `B→A` probes with new random values.

### Segment N1b: two-account isolation before join, normal join, and reachability after join

1. Log in `A` (`accounts[0]`) and `B` (`accounts[1]`) into fresh isolated homes and
   verify distinct uids and device IDs.
2. Start both daemons and verify pre-join isolation on both: empty `org.list`, empty
   unfiltered roster, `0` assigned slots, `0` candidates, and failed `A→B` / `B→A`
   `org.fetch(requestMode="neighbors")` probes.
3. `A` creates a root org, enables `org.request_policy.set --accept`, and shares
   `org.address`. `B` joins via normal `org.request`.
4. Within the probe window, prove bidirectional reachability using fresh random
   challenges:
   - `org.fetch(requestMode="neighbors")` in both directions (`A→B` and `B→A`), proving
     the exact pre-join probe form succeeds after join;
   - brand-new per-challenge TCP streams via `network.expose` + `service.grant` +
     `service.connect` (`EchoBackend`) in both directions, never reusing an old socket.

### Segment N2: leave cutoff and authority revocation (offline leg first, then online leg)

Why the order matters: `org.leave` publishes the self-authored leave record once to the
peers connected at that moment and the leaving device immediately discards its local
OrgFS replicas before detaching. When the authority (`A`) is offline, another online
member (`B`) must still be in the org to receive and hold `C`'s leave record so `A` can
sync it upon restart; therefore `C`'s offline-authority leave must run before `B` leaves.
A leave executed with no other member online is KP-373 (accepted by design) and is
outside this scenario.

Preconditions (unmet ⇒ `BLOCKED`, never `PASS` or `FAIL`): N1b passed; `A` (`accounts[0]`)
is root org authority; `B` (`accounts[1]`) and `C` (`accounts[2]`) both joined the same
root org via `org.request`; bidirectional probes pass for `A↔B`, `A↔C`, and `B↔C`; none
of `A`, `B`, `C` has any other org referencing this tailnet; `A` is online.

Authority-offline catch-up leg (mandatory; N2 cannot be `PASS` without steps 1–3):

1. Stop `A` while keeping `B` online as the OrgFS peer holding the org space. `C` runs
   `org.leave` preview and confirms it. Require `phase=complete`,
   `tailnetUnchanged=false`, and a non-empty `operationId`.
2. While `A` is still stopped, restart `C`'s daemon. Require on `C`:
   `rosterPresent=false`, `memberReady=false`, and `registeredPeerAdmitted=false`.
3. Restart `A`. Once `A` is ready and bidirectional `A↔B` connectivity is re-established,
   start the `60.0 s` sweep window and require `C` to transition from `active` to
   `revoked` (`tombstone`) on `A` and `directory/leaves/<C>.json` to be deleted on `A`.

Authority-online leg:

4. With `A` online, re-verify bidirectional `A↔B` probes and open a verified held TCP
   connection between `A` and `B`. `B` runs `org.leave` preview and confirms it. Require
   `phase=complete`, `tailnetUnchanged=false`, and a non-empty `operationId`.
5. Within the probe window: require the held TCP connection to close, a fresh TCP probe
   to fail, and fresh `A→B` and `B→A` `org.fetch(requestMode="neighbors")` probes to fail.
6. Restart `B`'s daemon. Require on `B`: `rosterPresent=false`, `memberReady=false`,
   and `registeredPeerAdmitted=false`.
7. Within the `60.0 s` sweep window on `A`: require `B` to transition from `active` to
   `revoked` (`tombstone`) on `A` and `directory/leaves/<B>.json` to be deleted on `A`.

## Assertions

- Exactly one `RESULT <segment> PASS|FAIL|FAIL(KP-365)|BLOCKED ...` line is emitted for
  each of `N1a`, `N1b`, and `N2`.
- Verdict rules:
  - `N1a`: `PASS` when `uidEqual=true`, `deviceIdDiffers=true`, pre-join probes fail both
    ways, and post-join probes pass both ways. Failing at step 2 join with
    `MEMBER_CONFLICT` before personal tailnet P6 reports `FAIL(KP-365)` (expected, not a
    regression) with `exit-code=unaffected revisit=P6` on its `RESULT` line, meaning this
    verdict alone does not change the exit code (other segments still can); the rule is
    revisited at personal tailnet P6. Any other failure reports `FAIL` naming step, item,
    and public code.
  - `N1b`: `PASS` when pre-join isolation holds and post-join bidirectional probes pass;
    any failure reports `FAIL` naming step, item, and public code.
  - `N2`: `PASS` only when steps 1–7 all pass (including the mandatory offline leg). Any
    unmet precondition (including N1b not passing, `B`/`C` join failure, or `B↔C` probe
    failure before the legs) reports `BLOCKED`, never `PASS` and never skipped.
- Exit code: `1` if any segment reports unexpected `FAIL`; `3` if any segment reports
  `BLOCKED` (with no unexpected `FAIL`); `0` when all segments `PASS` (or `N1a` reports
  expected `FAIL(KP-365)` with `N1b` and `N2` both `PASS`). The `N1a` `FAIL(KP-365)`
  `RESULT` line carries `exit-code=unaffected revisit=P6` so log readers can see that this
  verdict alone does not alter the exit code (other segments still can) and that the rule
  is revisited at personal tailnet P6.
- Strict redaction: stdout, stderr, and the filtered evidence JSON contain only derived
  booleans, counts, states, public error codes, and durations — never usernames, emails
  (not even local parts), passwords, one-time codes, invite links, tokens, private keys,
  raw status output, or unfiltered logs. Every segment and `main()` catch foreign
  exceptions so raw subprocess output or tracebacks never reach logs.
  - Login failure diagnostics (`code=LOGIN_FAILED`) append space-separated `key=value`
    tokens in fixed order (each optional token emitted only when present):
    `reason=<CLI code>` `state=<data.state>` `stage=<data.stage>`
    `identity-committed=<true|false>` `failure=<data.failure.code>`
    `issuer-status=<data.errorData.status>` `issuer-error=<data.errorData.error>`
    `cli-exit=<exit status>` `output=<json|empty|not-json>`
    `challenge=<seen|absent>` `approval=<done|not-run>`.
    `code=LOGIN_TIMEOUT` appends `challenge=<seen|absent> approval=<done|not-run>`.
  - Approval failures (`STAGING_SIGN_IN_FAILED`, `STAGING_SESSION_MISMATCH`,
    `STAGING_DEVICE_NOT_FOUND`, `STAGING_DEVICE_APPROVE_FAILED`) append
    `http-status=<n> issuer-code=<code>` (`absent` when the response carries no `code`
    field). Responses carrying header `cf-mitigated: challenge` fail with
    `code=STAGING_EDGE_CHALLENGE` and `http-status=<n>`.
  - Allowlist rules for reason tokens: `reason`, `failure`, and `issuer-code` print only
    when full-matching `[A-Z][A-Z0-9_]{1,63}`; `state` and `stage` only when full-matching
    `[a-z][a-z-]{0,31}`; `issuer-status` and `http-status` only for integers in `100..599`;
    `issuer-error` only for the fixed RFC 6749 / RFC 8628 error-code allowlist
    (`authorization_pending`, `slow_down`, `access_denied`, `expired_token`,
    `invalid_grant`, `invalid_client`, `invalid_request`, `invalid_scope`,
    `unauthorized_client`, `unsupported_grant_type`, `server_error`,
    `temporarily_unavailable`). Any off-allowlist value prints `[redacted]`. Free-text
    fields (`error`, `description`, `message`, `nextSteps`) are never printed; empty or
    non-JSON stdout is reported via `output=empty` or `output=not-json` without raising.
  - Echo backend setup failures: `expose_and_connect_echo` creates
    `root/echo-<service>` (`0o700`) before starting `EchoBackend`. If directory creation
    or backend startup raises `OSError`, the segment fails with
    `item=<service>.echo-backend code=ECHO_BACKEND_UNAVAILABLE` and
    `stage=<directory|backend> errno=<NAME>` (`stage=directory` when `mkdir` raised,
    `stage=backend` when `EchoBackend(...)` raised; `errno` comes from `errno.errorcode`,
    prints `none` when `error.errno` is `None`, or `[redacted]` for any other unknown or
    invalid value). No filesystem path is ever printed in the error message, `RESULT`
    line, or evidence.
  - Unexpected exception diagnostics (`code=UNEXPECTED_<ClassName>` and any other
    exception caught by the N1a, N1b, N2, or top-level `main()` unexpected-error
    handlers): append single-line space-separated tokens (no spaces inside a token) to
    the `RESULT` line and store the identical string in that segment's (or top-level)
    evidence `detail` field, in fixed order `errno=<NAME> role=<role> where=<location>
    at=<location>` for `OSError` and `where=<location> at=<location>` for non-`OSError`
    (with `at=` omitted when it is the same traceback entry as `where=` or when no entry
    is in `contract/e2e/`). Filesystem paths are never printed, logged, or stored:
    - `errno=<NAME>` (`OSError` only): POSIX errno name from `errno.errorcode` (for
      example `ENOENT`), `none` when `error.errno` is `None` (for example `TimeoutError`,
      `URLError`, or `AF_UNIX path too long`), or `[redacted]` for any other unknown or
      invalid value.
    - `role=<role>` (`OSError` only): fixed public role token classified from
      `error.filename` (and `filename2`) against known run locations — `sidecar-binary`
      (`MOBE_TAILCAT_BINARY`), `labrelay-binary` (`MOBE_TAILCAT_LABRELAY`),
      `mobe-binary` (executable under test), `evidence-dir` (at or under
      `MOBE_E2E_ARTIFACTS`), and under the run's temporary root: `daemon-socket`
      (`<daemon>/state/daemon.sock`), `sidecar-address`
      (`<daemon>/home/state/tailcat/address`), `membership-store`
      (`<daemon>/home/tailnet/membership.json`), `node-id` (`<daemon>/home/node-id`),
      `echo-socket` (`echo-*/echo-bridge.sock`), `probe-context`
      (`<daemon>/probe-context-*.md`), `daemon-home` (other paths under
      `<daemon>/home`), `daemon-state` (other paths under `<daemon>/state`), `run-root`
      (other paths under the run temporary root); `none` when no filename is present;
      `other` outside all known locations.
    - `where=<module>.<function>:<line>` and `at=<module>.<function>:<line>`: extracted
      by walking traceback entries (`tb.tb_lineno`, never `frame.f_lineno`) and keeping
      entries whose code file is in `contract/e2e/`. `where=` uses the innermost kept
      entry; `at=` uses the outermost kept entry and is omitted when it is the same entry
      as `where=`. The name part (`<file stem>.<co_qualname>`) is allowlisted to
      `[A-Za-z0-9_.<>-]` up to 96 characters and `<line>` must be an integer in
      `1..999999` (decimal); if either check fails, the whole token value prints
      `[redacted]`. Exceptions with no `contract/e2e/` entry print
      `where=outside-runner` and omit `at=`.
- Probe limits and positive controls:
  - `rosterPresent`, `memberReady`, and `registeredPeerAdmitted` are derived from
    `daemon.status` and the isolated home's persisted roster (`tailnet/membership.json`),
    not from a live admission attempt. Live admission is covered by the step 5
    reachability probes (held TCP closure, fresh TCP probe, and `org.fetch` neighbor
    probes) and by the Go membership tests (`sidecar/mobe-tailcat/internal/membershiptest/`).
  - Positive controls verify that the same inspectors read true/active/present in the same
    run: after join in N1b (on `A` and `B`) and in N2 preconditions (on `C`),
    `inspect_local_membership_state` must return `tailnetCount == 1`, `rosterPresent`,
    `memberReady`, and `registeredPeerAdmitted` all `true` (otherwise `BLOCKED
    item=probe-control.<field>`). Forwarding slot assignment is checked per pair rather
    than per node because only the dialing side of a pair holds an assigned slot while
    the accepting side holds none: `assert_pair_slot_control` checks that at least one
    side of the pair lists the other node's device id in `forwarding.slots.assigned[].peer`
    (otherwise `BLOCKED item=probe-control.pairSlot`, returning only derived
    `pairSlotAssigned` and `dialingSides` with no device ids), recorded under evidence
    keys `probeControlPairAB` (N1b), `probeControlPairAC` (N2), and `probeControlPairBC`
    (N2). Before each leave, `read_authority_member_state` must read `active` on `A`
    (otherwise `BLOCKED item=probe-control.authority-member-state`); and after `C`'s
    offline-authority leave while `A` is still stopped, `orgfs.read` on online member `B`
    must observe `directory/leaves/<C>.json` within the probe window (otherwise `FAIL
    code=LEAVE_RECORD_NOT_PUBLISHED`).
- Teardown and residual state on the staging identity service:
  - Teardown stops only processes started by the runner, deletes the disposable local
    homes and Tailcat device keys on every exit path (including timeout and unexpected
    errors), closes each created org's request policy
    (`org.request_policy.set --closed`), and deletes the created root orgs.
  - No daemon log is preserved on a failed run, because `state/daemon-launch.log` is
    unredacted and the shared preservation helper prints skipped file paths; a failed run
    is diagnosed from the `RESULT` lines and the filtered `e2e-034-evidence-*.json`
    artifact.
  - Each `mobe login` completes OIDC device authorization against the staging identity
    service (`/api/auth/device/code` → `/api/auth/sign-in/email` →
    `/api/auth/device/approve` → `/api/auth/oauth2/token` with `offline_access`, plus
    user-key certificate registration when enabled), which leaves staging device login
    sessions / refresh tokens (and closed org-request mailbox records) on the staging
    identity service. Matching existing staging consumers (`scripts/ci/staging-oidc-e2e.mjs`,
    E2E-025, E2E-033), the runner does not revoke remote staging device login sessions at
    teardown.

## Not covered

- KP-373 (leaving an org when zero other peers are online so no peer receives the leave
  broadcast): accepted by design and out of scope for N2.
- Sub-org or shared-tailnet leave (`tailnetUnchanged=true`) and operator `org.remove`:
  covered by unit/integration tests, not repeated in this staging scenario.
- Email verification / IMAP OTP delivery: out of scope; staging accounts must already be
  email-verified.
- Cross-host public DERP / multi-machine WAN routing: all daemons share one runner and
  one local labrelay DERP.
- Re-joining an org after leaving (`B` and `C` leave once each; neither rejoins).
