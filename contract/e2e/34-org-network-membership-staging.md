# E2E-034: org network membership, registry, v2 locator, and removal staging acceptance (S1–S6)

## Preconditions

- [REAL ENV] Dispatched manually via `.github/workflows/staging-org-network-e2e.yml`
  (`workflow_dispatch`) from `refs/heads/dev` with `environment: staging`.
  `real_environment_required: true`.
- Real staging and attended operator executions remain `BLOCKED` until all prerequisite
  lanes (B2, D4, E1/E2) merge to `dev` and an authorized exact-head run records filtered
  evidence.
- Built from the dispatched SHA on a single GitHub-hosted `ubuntu-latest` runner:
  - Native Rust actor engine (`mobe._core.actors.ENGINE_ABI_VERSION`).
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
- Missing or invalid startup preconditions emit six `RESULT <segment> BLOCKED ...`
  lines (`S1`–`S6`) naming only the missing item (never any credential content) and exit `3`.

## Timing windows and cited constants

- Authority leave-request sweep period: `30.0 s`, cited from
  `_ORG_LEAVE_INTERVAL_SECONDS = 30.0` in
  `src/mobe/core/app/application/netendpoints/forwarding.py` (called by
  `_process_org_leave_requests_throttled` → `process_leave_requests_for_app`).
- Authority sweep window (S6 steps 3 and 7): `60.0 s` (`30.0 s` sweep period plus one
  full second round of `30.0 s` margin, because the first sweep after authority restart
  can run before OrgFS finishes syncing the leave record from the online peer `B`).
- Reachability / held-connection closure probe window: `30.0 s`.
  - Member-to-member pre-probe window (`B->C` and `C->B` in S6 leave preconditions): `90.0 s`
    (`60.0 s` sidecar membership roster refresh period from
    `sidecar/mobe-tailcat/internal/membership/runtime.go` plus the `30.0 s` probe window).
    All authority-involving pre-probes (`A↔B`, `A↔C`) keep `30.0 s`.
  - Pre-join unreachability probes poll for a fixed `10.0 s` hold period and require every
    answer to be clean (no exception, unmatched, `receivedCount == 0`).
  - Post-leave / post-removal unreachability probes require `3` consecutive clean answers
    within the `30.0 s` window; any exception or match resets the consecutive count, and
    an exception is never counted as evidence of unreachability.
  - Held TCP connection closure accepts only `echo_outcome == "closed"` (never timeout or
    error).
- `org.request` polling window: `90.0 s`.
- Overall runner deadline: `1200 s` (preserves already-completed segment verdicts and
  marks every unfinished segment `FAIL code=OVERALL_TIMEOUT`).

## Steps

Login-time environment (applies to every non-interactive `mobe login --no-open --json` call
across `S1`–`S6`): before starting the login subprocess, the runner sets
`MOBE_FORWARDING=off` and assigns a device-shaped `MOBE_NODE_ID` (`d.<32 hex chars>`,
matching `^[A-Za-z0-9][A-Za-z0-9._:-]*$`) synced to `daemon.node_id`. After login
succeeds, the login-time daemon is stopped and `configure_and_start_daemon` restarts it
with forwarding enabled and a private Unix listener.

Per-home baseline network sets: after each isolated daemon starts, the runner captures a
private baseline snapshot of its `org.list` space IDs, `tailnet/membership.json` active
Tailnet IDs, and `daemon.status` forwarding peers. Unrelated login-created default
organizations are excluded from test-group pre-join absence and post-join delta assertions,
and raw baseline UUIDs are never emitted to logs or evidence.

### Segment S1: two-device same-UID join into root and inherited child with unchanged seat

1. Log in `U1 = accounts[0]` into `A1`, `A2` (`uidEqual=true`, `deviceIdDiffers=true`)
   and non-owner control `U2 = accounts[1]` into `B1`, `B2` (`uidEqual=true`,
   `deviceIdDiffers=true`, `uidsDistinctFromU1=true`). Capture per-home baseline network
   sets and verify the target test group has no seat, Tailnet attachment, slot, or
   candidate before join; run the 10-second `org.fetch(requestMode="neighbors")`
   unreachability hold across disjoint pairs (`A1↔B1`, and `A1↔A2` when baseline Tailnet
   sets are disjoint).
2. `A1` creates root group `G_root` with canonical lowercase UUID4 directory `spaceId`,
   enables `org.request_policy.set --accept`, and publishes a strict `mobe-org:v2` address
   whose decoded `orgId` equals `spaceId` and `issuer` equals `MOBE_STAGING_ISSUER`.
   Record `U1`'s initial root seat (`role`, `added_at`). `A2` joins via ordinary
   `org.request`. `MEMBER_CONFLICT` is a hard `FAIL` (no KP-365 exit-code exemption).
   Verify `A2`'s active network delta is `{rootUuid}`, bidirectional `org.fetch` neighbors
   and fresh per-challenge TCP echo pass, positive probe controls pass, and `U1` retains
   one root seat with unchanged `role` and `added_at` plus two active device rows.
3. `A1` creates child org `G_child` under `G_root` (`childUuid != rootUuid`, inherited
   root Tailnet `tailnetId == rootUuid`), enables request policy, and publishes a strict
   `mobe-org:v2` address with `orgId == childUuid`. `A2` joins `G_child` via `org.request`.
   Verify `A2`'s active network set is identical to its post-root state, `U1` retains
   unchanged `role` and `added_at` on `G_child`, and `A2` reads replicated child OrgFS
   membership.
4. `B1` joins `G_root` and `G_child`; record `U2`'s non-owner `role` and `added_at` on
   both. `B2` joins `G_root` and `G_child` via `org.request`. Verify `B2` adds exactly
   `rootUuid` on root join, keeps the same network set on child join, preserves `U2`'s
   `role` and `added_at` on both orgs, and passes bidirectional `A1↔B2` and `B1↔B2` probes.

### Segment S2: concurrent default claims yielding one canonical root

1. Query `GET /api/auth/mobe/org-registry/orgs/default` for `U1` via an independent
   opaque `mobe` access token (never touching any daemon home's `secrets/login.json`). If
   an active default org already exists (`200`), report `BLOCKED code=DEFAULT_ORG_PREEXISTING`
   without mutating it.
2. Synchronize two fresh isolated homes (`D1`, `D2`) for `U1` at a start barrier for
   ordinary `mobe login`, verify `uidEqual=true` and `deviceIdDiffers=true`, and record
   whether login execution windows overlapped.
3. Verify BetterAuth holds `defaultCount == 1` with canonical UUID4 `winningUuid`, both
   `D1` and `D2` converge on `winningUuid` (`orgIdEqual=true`) with active Tailnet
   matching `winningUuid` and one preserved account seat, and bidirectional `D1↔D2`
   neighbor probes pass.

### Segment S3: discovery for created and joined human organizations

1. `A1` (`U1`) creates root group `G_disc` and child `C_disc` and publishes their
   `mobe-org:v2` locators; `B1` (`U2`) joins `G_disc`.
2. Fresh isolated login `A3` (`U1`) confirms `GET /api/auth/mobe/org-registry/orgs`
   returns `G_disc` and `C_disc` with matching `joinAddress` locators and `creator == uid`.
3. Fresh isolated login `B2` (`U2`) confirms `GET /api/auth/mobe/org-registry/orgs`
   includes `G_disc`, excludes `U1`'s personal default org, redacts `creator` as `null`,
   and allows `B2` to join `G_disc` using the discovered `mobe-org:v2` locator.
4. Create and publish a local agent on `A1` (`agent.create` + `org.publish`) and confirm
   no agent record enters BetterAuth discovery. Detach `B2` while `B1` retains `U2`'s seat
   and confirm `G_disc` remains in `U2`'s discovery. Remove `U2` from `G_disc` on `A1`,
   run fresh login `B3` (`U2`), and confirm `G_disc` is absent from `U2`'s discovery.

### Segment S4: UUID group locator and `mobe-org:v1` boundary control

1. `A1` (`U1`) creates a root group, enables request policy, and publishes its strict
   `mobe-org:v2` address. Confirm decoded `orgId == spaceId` and
   `GET /api/auth/mobe/org-registry/orgs/:orgId/join-address` returns the exact same bytes.
2. `C1` (`U3`) joins via ordinary `org.request`, confirming exact equality between
   returned `spaceId` and address UUID plus bidirectional neighbor and fresh TCP echo
   probes.
3. Construct a synthetic `mobe-org:v1:...` token and submit it to `C1`'s local
   `org.request`; confirm version-boundary refusal (`v1Rejected=true`) without admitting
   a device. Public ordinary-org rename/display-name update remains out of scope.

### Segment S5: removal before and during redemption

1. **Leg S5a (removal before redemption):** `A1` creates `G_fence` and child `C_fence`;
   `B1` (`U2`) joins `G_fence`. Stop `A1`, submit `B2`'s `org.request` so it persists a
   `REQUEST_PENDING` outgoing record, then stop `B2`. Restart `A1` to issue the bound
   invitation, execute `org.remove` preview and confirmation for `U2` (allowing one
   bounded retry on `MEMBERSHIP_SIDECAR_TIMEOUT`), then restart `B2` and confirm
   redemption fails closed, `B2` stays detached, `B1` is revoked on `A1`, and `A1↔B1` /
   `A1↔B2` probes fail cleanly.
2. **Leg S5b (concurrent removal during redemption):** Re-join `B1` to `G_fence` and
   `C_fence`. Run `B2`'s `org.request` concurrently with `A1`'s `org.remove` of `U2` on
   `C_fence` behind a start barrier and confirm `U2`'s child seat is removed while `U2`'s
   root membership and `A1` root state stay active. Repeat concurrently on `G_fence`,
   recording derived `redemptionWonBeforeWithdraw`, and confirm neither `B1` nor `B2`
   remains active on `A1`, `U2`'s root seat is absent, and `A1↔B1` / `A1↔B2` probes fail
   cleanly.

### Segment S6: independent distinct-account controls (preserved N1b + N2 + registry controls)

1. **Preserved N1b control (`U1` vs `U2`):** Verify baseline-aware pre-join absence and
   10-second bidirectional unreachable probes, join via ordinary `org.request` with a
   strict `mobe-org:v2` address, verify bidirectional `org.fetch` neighbors and fresh
   per-challenge TCP streams, and pass positive probe controls (`probeControlA`,
   `probeControlB`, `probeControlPairAB`).
2. **Cross-account registry authorization controls (`U3` vs `U1`/`U2`):** Verify `U3`
   calling `GET /orgs/default` never receives `U1`'s default org, `U3` calling
   `POST /orgs/:orgId/join-address` on `U1`'s group or `POST /orgs/:orgId/members/remove`
   for `U2` is rejected (`403`/`404`), and `U1`'s locator plus `U2`'s membership row stay
   intact.
3. **Preserved N2 control (`U1` authority, `U2` online peer, `U3` offline-leg leaver):**
   Verify `A↔B`, `A↔C` (`30 s`) and `B↔C` (`90 s`) pre-probes, single org referencing the
   target Tailnet on each node (ignoring unrelated baseline orgs), and positive controls.
   Run the mandatory authority-offline catch-up leg first (`A` stopped, `C` leaves, `B`
   observes `directory/leaves/<C>.json`, restarted `C` detached, restarted `A` revokes
   `C` and deletes leave record within `60.0 s`), then the authority-online leg (`B`
   leaves with held TCP open, held TCP `echo_outcome == "closed"`, fresh TCP refused, `3`
   consecutive clean unreachable probes both ways, restarted `B` detached, `A` revokes `B`
   and deletes leave record within `60.0 s`).

## Assertions

- Exactly one `RESULT <segment> PASS|FAIL|BLOCKED ...` line is emitted for each of
  `S1`, `S2`, `S3`, `S4`, `S5`, and `S6`.
- Exit code: `0` only when **every** segment reports `PASS` (the temporary N1a
  `FAIL(KP-365)` / `revisit=P6` exit-code exemption is removed); `1` if any segment
  reports `FAIL` (including `MEMBER_CONFLICT` on `S1`); `3` if any segment reports
  `BLOCKED` with no `FAIL`.
- Strict redaction: stdout, stderr, and the filtered `e2e-034-evidence-*.json` contain
  only derived booleans, counts, states, public error codes, and durations — never
  usernames, emails (not even local parts), passwords, one-time codes, invite links,
  `mobe-org:v1`/`v2` locators, UUIDs, tokens, private keys, raw status output, or
  unfiltered logs. Every segment and `main()` catch foreign exceptions so raw subprocess
  output or tracebacks never reach logs.
  - Login failure diagnostics (`code=LOGIN_FAILED`), `code=LOGIN_TIMEOUT`, approval
    failures (`STAGING_SIGN_IN_FAILED`, `STAGING_SESSION_MISMATCH`,
    `STAGING_DEVICE_NOT_FOUND`, `STAGING_DEVICE_APPROVE_FAILED`), edge challenges
    (`STAGING_EDGE_CHALLENGE`), echo backend failures (`ECHO_BACKEND_UNAVAILABLE`),
    registry API failures (`REGISTRY_API_FAILED`), and unexpected exceptions
    (`UNEXPECTED_<ClassName>`) emit strictly allowlisted single-line tokens (`errno=`,
    `role=`, `where=`, `at=`, `http-status=`, `issuer-code=`, RFC 6749/8628 allowlist)
    with zero filesystem paths or raw server error text.
- Probe limits and positive controls:
  - `rosterPresent`, `memberReady`, and `registeredPeerAdmitted` are derived from
    `daemon.status` and the isolated home's persisted roster (`tailnet/membership.json`),
    not from a live admission attempt. Live admission is covered by the reachability
    probes and the Go membership tests (`sidecar/mobe-tailcat/internal/membershiptest/`).
  - Positive controls verify joined state (baseline-aware `addedTailnetCount == 1` when a
    baseline is present), per-pair forwarding slot assignment (`probeControlPairA1A2`,
    `probeControlPairAB`, `probeControlPairAC`, `probeControlPairBC`), authority member
    `active` state before leave, and `directory/leaves/<owner>.json` visibility on online
    peer `B` while `A` is stopped.
- Teardown and residual state on the staging identity service:
  - Teardown stops only runner-owned processes, deletes all disposable local homes and
    Tailcat device keys on every exit path (including timeout and unexpected errors),
    closes each created org's request policy, and deletes created child orgs before root
    orgs.
  - No daemon log is preserved on a failed run (`state/daemon-launch.log` is unredacted);
    a failed run is diagnosed solely from the `RESULT` lines and the filtered
    `e2e-034-evidence-*.json` artifact.
  - Matching existing staging consumers (`scripts/ci/staging-oidc-e2e.mjs`, E2E-025,
    E2E-033), OAuth device logins against the staging identity service do not revoke
    remote staging device login sessions at teardown.

## Not covered

- Attended operator browser/CLI verification (separate manual leg, explicitly `BLOCKED`
  until operator attendance).
- Public ordinary-org rename / display-name update (CLI and GUI; deferred post-release).
- KP-373 (leaving an org when zero other peers are online so no peer receives the leave
  broadcast): accepted by design and out of scope for S6.
- Email verification / IMAP OTP delivery: out of scope; staging accounts must already be
  email-verified.
- Cross-host public DERP / multi-machine WAN routing: all daemons share one runner and
  one local labrelay DERP.
