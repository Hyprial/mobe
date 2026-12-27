# E2E-034: org network membership, registry, v2 locator, removal, and agent-run GUI staging acceptance (S1–S10)

## Preconditions

- [REAL ENV] Dispatched manually via `.github/workflows/staging-org-network-e2e.yml`
  (`workflow_dispatch`) from `refs/heads/dev` with `environment: staging`.
  `real_environment_required: true`.
- Real staging execution remains `BLOCKED` until all prerequisite lanes (B2, D4, E1/E2)
  merge to `dev` and an authorized exact-head run records filtered evidence.
- Agent-run CI policy (owner decision):
  - All automated staging acceptance (including the shared-GUI browser legs `S8` and `S9`)
    runs inside the single existing `.github/workflows/staging-org-network-e2e.yml` workflow
    with its existing step-level `MOBE_STAGING_ACCOUNTS_JSON` secret scope, no new
    workflow dispatch inputs, and no separate authenticated registry read.
  - Workstation login is out of scope. If a required multi-host leg cannot be executed on
    the single CI runner, report the gap as `BLOCKED` before any machine launch or
    alternate login.
  - Public docs, logs, and artifacts never contain internal hostnames, credentials, URLs,
    ports, grant fragments, UUIDs, locators, browser traces, or screenshots.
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
    shape (`U1 = accounts[0]`, `U2 = accounts[1]`, `U3 = accounts[2]`). After validation,
    the runner removes `MOBE_STAGING_ACCOUNTS_JSON` from the process environment before
    launching `labrelay`, `IsolatedDaemon`, `mobe gui`, or `node` child processes so
    approved credentials remain scoped to validated Python config only.
- `MOBE_STAGING_IMAP_JSON` is not read by the runner and not injected by the workflow.
  If the staging identity service replies `EMAIL_NOT_VERIFIED` or `emailVerified` is not
  `true`, the affected segment reports `BLOCKED` (`accounts[<i>] email not verified`).
- Each device has one isolated `MOBE_HOME` and `HARNESS_STATE_DIR` for the run, with
  `MOBE_PEER_DISCOVERY=0`, `MOBE_ZENOH_GOSSIP=0`, `MOBE_USAGE_DISABLE=1`, and
  `MOBE_TAILCAT_DERP` pinned to the run's local labrelay. S1 and S2 use disjoint fresh
  homes. S3–S9 restart previously authenticated homes and verify the committed issuer,
  account, device, and absence of active organization state before reuse.
- Missing or invalid startup preconditions emit ten `RESULT <segment> BLOCKED ...`
  lines (`S1`–`S10`) naming only the missing item (never any credential content) and exit `3`.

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
- BetterAuth 1.7.28 allows five authenticated `GET /api/auth/device` requests per 600 s
  without an idle reset. This request claims the device code for the signed-in account.
  The harness spaces authorization starts by at least one second and waits 601 s after
  a full batch finishes before starting another. Device approval HTTP calls honor
  `Retry-After` and `X-Retry-After` on 429 within a 60 s retry budget.
- The run uses up to ten device authorizations. Three mint cached registry tokens for
  the approved accounts, two provision the S2 homes, four provision the S1 homes, and
  one provisions the third-account device before S4. Two 600 s windows plus 50% yield
  an 1800 s runner deadline. The 45-minute protected job also allows build, setup and
  evidence upload. On timeout the runner keeps completed verdicts and marks unfinished
  segments `FAIL code=OVERALL_TIMEOUT`.

## Steps

Segment execution order and stop-on-first-registry-error:
- Segments execute in the order
  **`S2 -> S1 -> S3 -> S4 -> S5 -> S6 -> S7 -> S8 -> S9 -> S10`** (recorded in
  `executionOrder`) so `S2` observes `U1`'s pre-run default-organization state before any
  later segment logs in `U1`, and the agent-run multi-home / shared-GUI / legacy-pending
  legs (`S7`–`S10`) run only if `S1`–`S6` did not trip a stop-run latch; public stdout
  still emits ten deterministic `RESULT` lines in canonical `S1`–`S10` order.
- The first observed registry HTTP `5xx`, missing-table response, or E2 login returning
  the sanitized `ORG_REGISTRY_UNAVAILABLE` code stops further segments immediately: the
  failing segment records a filtered `FAIL` verdict, owned teardown cleans up runner-owned
  daemons/GUI hosts/temp homes/labrelay, and unrun later segments (including `S7`–`S10`)
  report `BLOCKED code=REGISTRY_UNAVAILABLE stopped-after=<segment>` without exposing
  upstream text, bodies, tokens, or IDs. Unrelated login/auth failures keep their existing
  handling.

Login-time environment and default cleanup apply to the approved test accounts in the
protected staging workflow. The startup check runs before `labrelay`, temporary homes,
or any scenario daemon starts:
- Before any login that can create or attach a network, the runner pins `MOBE_TAILCAT_DERP`
  to this run's private `labrelay`, configures `MOBE_FORWARDING=on` with a private Unix
  inbound listener/target under `<home>/net/zenoh.sock` (`0700`), assigns a device-shaped
  `MOBE_NODE_ID` (`d.<32 hex chars>`), and starts the isolated ownerless bootstrap daemon
  (`mobe daemon run --json`) before invoking ordinary `mobe login --no-open --json` so
  in-process promotion carries the pinned `labrelay` into E2 default-org claim/join.
- For each approved account, `RunDefaultTracker` reads `GET /orgs/default`. If a row
  exists, the tracker verifies its canonical UUID4, personal type, and creator against
  issuer userinfo for the account's independently minted `mobe` access token. At this
  startup boundary there are no current-run authorities. The tracker deletes that exact
  UUID via the creator-account route, checks the exact deletion receipt, and verifies
  absence before any scenario login. A later prelogin read requires absence and stops
  the run on an unexpected default.
- Before stopping a scenario's daemons, the tracker verifies the default creator and
  the exact run-owned local authority, then completes confirmed `org.delete` on that
  authority. A follow-up read verifies absence if the daemon already removed the row.
  If the same verified row remains, the tracker uses the creator-account delete route
  and verifies absence. A changed UUID or unknown teardown outcome stops further
  registry work. The runner verifies absence for all accounts again after the final leg.

Per-home baseline network sets: after each isolated daemon starts, the runner captures a
private baseline snapshot of its `org.list` space IDs, `tailnet/membership.json` active
Tailnet IDs, and `daemon.status` forwarding peers. Unrelated login-created default
organizations are excluded from test-group pre-join absence and post-join delta assertions,
and raw baseline UUIDs are never emitted to logs or evidence.

### Segment S1: two-device same-UID join into root and inherited child with unchanged seat

1. Log in `U1 = accounts[0]` into `A1`, `A2` (`uidEqual=true`, `deviceIdDiffers=true`)
   and non-owner control `U2 = accounts[1]` into `B1`, `B2` (`uidEqual=true`,
   `deviceIdDiffers=true`, `uidsDistinctFromU1=true`). Wait for each account's exact
   registry-backed personal default to appear on both devices before capturing their
   baseline network sets. Verify the target test group has no seat, Tailnet attachment, slot, or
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

### Segment S2: fresh default claim with one canonical root (executed first)

1. Query `GET /api/auth/mobe/org-registry/orgs/default` for `U1` via an independent
   opaque `mobe` access token (never touching any daemon home's `secrets/login.json`).
   Require a `404` after startup and record `claimMode=fresh-claim`.
2. Synchronize two fresh isolated homes (`D1`, `D2`) for `U1` at a start barrier for
   ordinary `mobe login` with forwarding enabled and this run's `labrelay` pinned before
   login; verify `uidEqual=true` and `deviceIdDiffers=true`, keep the promoted daemons
   running so the winning authority serves the second device's default-org join, and
   record whether login execution windows overlapped. Login completion need not wait for
   its ordinary background join, so registry and local convergence use bounded polls.
3. Verify BetterAuth holds `defaultCount == 1` with canonical UUID4 `winningUuid` owned by
   the verified account, both `D1` and `D2` converge on `winningUuid` (`orgIdEqual=true`)
   with active Tailnet matching `winningUuid`, verify which of `D1`/`D2` actually owns
   local authority (`authorityVerified=true`, `winningAuthoritySlot`), then wait up to
   30 s for the authority's OrgFS to show exactly one account seat with both known
   device documents. `authoritySeatInitial` and `authoritySeat` report the first and last
   seat counts, device counts per seat, and run-relative device IDs such as `d1` and `d2`.
   Run bidirectional `D1↔D2` neighbor probes. Record each observed default-registry HTTP
   status and checkpoint in the filtered artifact. While the default is live, verify
   that `U2`'s discovery and `U3`'s default lookup exclude its UUID. Finish with confirmed
   teardown of the winning authority and verify registry absence before S1. Keep the
   verified cleanup receipt even if the seat check fails.

### Segment S3: discovery for created and joined human organizations

1. `A1` (`U1`) creates root group `G_disc` and child `C_disc` and publishes their
   `mobe-org:v2` locators; `B1` (`U2`) joins `G_disc`.
2. With `U1`'s cached registry token, confirm `GET /api/auth/mobe/org-registry/orgs`
   returns `G_disc` and `C_disc` with matching `joinAddress` locators and `creator == uid`.
3. With `U2`'s cached registry token, confirm discovery includes `G_disc` with `creator`
   redacted to `null`. Reuse S2's live personal-default isolation result and join `B2` to
   `G_disc` using the discovered `mobe-org:v2` locator.
4. Create and publish a local agent on `A1` (`agent.create` + `org.publish`) and confirm
   no agent record enters BetterAuth discovery. Detach `B2` while `B1` retains `U2`'s seat
   and confirm `G_disc` remains in `U2`'s discovery. Remove `U2` from `G_disc` on `A1`
   and verify the registry no longer returns `G_disc` for `U2`.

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
   `REQUEST_PENDING` outgoing record and capture `B2`'s local `requestId` (kept private
   and protected), then stop `B2`. Restart `A1` and wait boundedly (`30.0 s`, no blind
   fixed delay) on `A1`'s runner-owned home for the matching committed issuance record
   (`issuances/*.json`: exact `spaceId == root_space_id`, `tailnetId`, `requestId`, bound
   `sub`/`preferredUsername`/`seatVersion`, `inviteStored=true`, non-empty
   `storedInviteId`) and matching approved reply (`requests/*.json`: matching `operationId`,
   `decision=approve`, `state=replied`, non-empty `replyCiphertext`). Execute `org.remove`
   preview and confirmation for `U2` (allowing one bounded retry on
   `MEMBERSHIP_SIDECAR_TIMEOUT`) and require the exact matched issuance record to record
   `seatWithdrawal=complete`. Restart `B2`, confirm redemption fails closed (rejecting
   `REQUEST_PENDING`/`REQUEST_TIMEOUT` as `S5A_PENDING_NOT_WITHDRAWN`), verify `B2`'s
   local outgoing mailbox record consumed the previously approved reply ciphertext without
   joining, confirm `B2` stays detached, `B1` is revoked on `A1`, and `A1↔B1` / `A1↔B2`
   probes fail cleanly.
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
2. **Cross-account registry authorization controls (`U3` vs `U1`/`U2`).** Reuse S2's
   verified live-default lookup result for `U3`. Verify the registry rejects `U3`'s
   foreign join-address write and member removal (`403`/`404`) and preserves `U1`'s
   locator and `U2`'s membership row.
3. **Preserved N2 control (`U1` authority, `U2` online peer, `U3` offline-leg leaver):**
   Verify `A↔B`, `A↔C` (`30 s`) and `B↔C` (`90 s`) pre-probes, single org referencing the
   target Tailnet on each node (ignoring unrelated baseline orgs), and positive controls.
   Run the mandatory authority-offline catch-up leg first (`A` stopped, `C` leaves, `B`
   observes `directory/leaves/<C>.json`, restarted `C` detached, restarted `A` revokes
   `C` and deletes leave record within `60.0 s`), then the authority-online leg (`B`
   leaves with held TCP open, held TCP `echo_outcome == "closed"`, fresh TCP refused, `3`
   consecutive clean unreachable probes both ways, restarted `B` detached, `A` revokes `B`
   and deletes leave record within `60.0 s`).

### Segment S7: five-home / three-account isolated device verification

1. Restart the four devices from S1 and the third-account device provisioned before S4.
   The five homes belong to the two `U1` devices, the two `U2` devices, and the `U3` device.
2. Verify derived invariants without printing identities: each pair shares its expected
   account UID with distinct device IDs, the fifth home belongs to a third distinct account
   and distinct device (`distinctAccountCount == 3`, `distinctDeviceCount == 5`).
3. Use `RunDefaultTracker` to tear down each account's run-created default and verify
   registry absence, then stop all five owned daemons.

### Segment S8: built shared GUI acceptance (`mode=build`)

1. Restart the run-owned authority home (`A1`) and joiner home (`B1`), capture
   per-home baselines (`org.list` space IDs and active Tailnets), create an accepting
   ordinary root group with canonical UUID4 `spaceId` and strict `mobe-org:v2` address.
2. Python starts both real GUI session hosts (`mobe gui --no-open --json --port 0 --stdin-stop`)
   with a scrubbed environment (no `MOBE_OWNER` or staging credentials, stderr discarded),
   validates each startup record (`ok: true`, `record_version == 1`,
   `backend_driver == "daemon"`, HTTP loopback URL/port with no userinfo, explicit boolean
   `live_source` matching mode, `0600` regular non-symlink `launch.url` inside the owned
   home matching `http://<loopback>:<port>/#grant=<token>`), and verifies distinct origins.
3. Python invokes `node gui/tests/acceptance/org/staging-org-request.mjs` in an explicitly
   allowlisted environment (excluding unrelated credentials, `MOBE_*`/`HARNESS_*` secrets,
   proxies, and Node/loader injection hooks while preserving `MOBE_BROWSER_EXECUTABLE` and
   `PLAYWRIGHT_BROWSERS_PATH`) with one private JSON object on stdin containing exactly
   six keys: `mode` (`"build"`), `authorityLaunchUrl`, `joinerLaunchUrl`, `orgName`,
   `orgId`, and `orgAddress`.
4. The Node probe owns Chromium and isolated browser contexts, checks authority address
   display/copy, verifies `mobe-org:v1` refusal before the mutating `v2` request, submits
   the `v2` join request via the shared request dialog, waits for the committed membership
   response, exits `0`, and writes exactly one sanitized JSON line on stdout with no blank
   lines, no duplicate keys, and no explicit `null` optional fields (`status`, agreed
   `code` when non-`PASS`: `BRIDGE_INPUT_INVALID` or `BROWSER_UNAVAILABLE` for
   pre-interaction `BLOCKED`, `GUI_ACCEPTANCE_FAILED` for definite non-registry `FAIL`,
   `ORG_REGISTRY_UNAVAILABLE` for `registry_unavailable`, `REGISTRY_OUTCOME_UNKNOWN` for
   `registry_outcome_unknown`; booleans `addressMatches`, `v1Rejected`,
   `joinedExpectedOrg`; optional `stopReason` in `registry_unavailable` /
   `registry_outcome_unknown`). Raw stderr is discarded (`DEVNULL`).
5. Definitive pre-interaction Node/script absence maps to `BLOCKED`
   (`BROWSER_RUNNER_UNAVAILABLE`); non-zero child exit, invalid/multi-line/duplicate-key
   stdout, a claimed `PASS` with any false boolean, or timeout after launch triggers
   birth-identity-fenced owned process-group/descendant shutdown and
   `FAIL code=REGISTRY_OUTCOME_UNKNOWN` with `stopRun=true` (skipping registry cleanup
   reentry). Python remains the sole exit-code authority even when Node exits `0` on
   `FAIL` or `BLOCKED`.
6. After a browser `PASS`, Python shuts down both GUI hosts cleanly, independently verifies
   durable membership (`org.list` live row on joiner, `orgfs.members` on authority) and
   unchanged pre-existing orgs and Tailnets on both homes, runs confirmed `org.delete`,
   verifies authority `org.list` and active Tailnets returned to their pre-segment
   baseline, then tears down the run-created defaults before stopping daemons.

### Segment S9: live-source shared GUI acceptance (`mode=live-source`)

1. Run the same isolated shared-GUI journey as `S8` using `A1` and `B1` with a fresh
   ordinary group, starting both GUI
   hosts with `mobe gui --no-open --json --port 0 --stdin-stop --live-source` and passing
   `mode: "live-source"` on private stdin.
2. Enforces the same strict 1-line stdout validation, process-group timeout teardown,
   independent Python durable-membership and baseline-preservation checks, stop-run latch
   wiring, and confirmed cleanup.

### Segment S10: legacy-pending replacement

1. Checks whether an approved pre-registry fixture is available for legacy-pending
   replacement verification.
2. When no approved pre-registry fixture is present (and no prior stop-run latch fired),
   emits `RESULT S10 BLOCKED step=precondition item=pre-registry-fixture code=PRE_REGISTRY_FIXTURE_MISSING`.
   Because `S10` is a required leg, overall exit code is `3` unless another leg `FAIL`s
   (`1`).

## Assertions

- Exactly one `RESULT <segment> PASS|FAIL|BLOCKED ...` line is emitted for each of
  `S1` through `S10` (ten lines total, in canonical order).
- Exit code: `0` only when **every** segment (`S1`–`S10`) reports `PASS` (the temporary
  N1a `FAIL(KP-365)` / `revisit=P6` exit-code exemption is removed); `1` if any segment
  reports `FAIL` (including `MEMBER_CONFLICT` on `S1`); `3` if any required segment
  reports `BLOCKED` with no `FAIL` (including `S10` `PRE_REGISTRY_FIXTURE_MISSING`).
- Strict redaction: stdout, stderr, and the filtered `e2e-034-evidence-*.json` contain
  only derived booleans, counts, states, public error codes, and durations — never
  usernames, emails (not even local parts), passwords, one-time codes, invite links,
  `mobe-org:v1`/`v2` locators, UUIDs, tokens, private keys, GUI launch/grant URLs,
  loopback ports, browser stdin/logs/traces/screenshots, raw status output, or unfiltered
  logs. Every segment and `main()` catch foreign exceptions so raw subprocess output or
  tracebacks never reach logs.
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
  - On the first fatal registry error (HTTP 5xx, missing-table response, or sanitized
    `ORG_REGISTRY_UNAVAILABLE` from E2 login or `org.delete`), the runner halts all
    further registry-touching teardown (ordinary-group `org.delete` and default reads) and all
    subsequent segments (`BLOCKED code=REGISTRY_UNAVAILABLE`), retains a filtered
    `cleanupIncomplete=true` evidence verdict, and still stops all owned local daemons,
    backends, and `labrelay`.
  - If an issued confirmed `org.delete` on an owned org raises an otherwise unclassified
    error or fails to return a confirmed completion result, or if any registry-touching
    org RPC (`org.create`, `org.request_policy.set`, `org.request`, `org.leave`,
    `org.remove`, `org.delete`) returns the dispatcher's exact folded `DAEMON_ERROR`
    (`<method> handler raised an undeclared error code`, no `data`), or if `org.create`
    returns `unavailable` with `data.leg == "org-registry-claim"`, the runner treats the
    registry outcome as unknown and halts further registry work and subsequent segments
    (`TEARDOWN_OUTCOME_UNKNOWN` in teardown, `REGISTRY_OUTCOME_UNKNOWN` outside teardown)
    with `cleanupIncomplete=true` (without claiming a confirmed 5xx) while still stopping
    all owned local processes; `org.delete` preview errors that are neither fatal nor
    folded remain a distinct path because the confirmed delete has not executed.
  - For `org.create` the runner first removes the `--space-id` retry hint of the CLI. If
    creation stopped after the save (`SUBMIT_OUTCOME_UNKNOWN` with the cause in the message),
    the cause decides: the exact registry server error is fatal; any other `DAEMON_ERROR`, or
    `IDENTITY_CONFLICT`, `IDENTITY_UNBOUND` or `SUBMIT_OUTCOME_UNKNOWN`, is an unknown registry
    outcome; every other cause fails only the scenario (`ORG_CREATE_FAILED`).
  - No daemon log is preserved on a failed run (`state/daemon-launch.log` is unredacted);
    a failed run is diagnosed solely from the `RESULT` lines and the filtered
    `e2e-034-evidence-*.json` artifact.
  - Matching existing staging consumers (`scripts/ci/staging-oidc-e2e.mjs`, E2E-025,
    E2E-033), OAuth device logins against the staging identity service do not revoke
    remote staging device login sessions at teardown.

## Not covered

- Workstation login (out of scope under the agent-run CI policy).
- Cross-host public DERP / multi-machine WAN routing: all daemons share one CI runner and
  one local labrelay DERP; if a required multi-host leg is requested, report it as
  `BLOCKED` before launching separate machines or alternate logins.
- Public ordinary-org rename / display-name update (CLI and GUI; deferred post-release).
- KP-373 (leaving an org when zero other peers are online so no peer receives the leave
  broadcast): accepted by design and out of scope for S6.
- Email verification / IMAP OTP delivery: out of scope; staging accounts must already be
  email-verified.
