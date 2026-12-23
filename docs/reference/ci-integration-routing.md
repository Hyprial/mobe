# CI integration routes and staged execution

`scripts/ci/ci-plan.mjs` is the common workflow planner. It reads the dev-first
policy of `.github/git-flow.json` and verifies the comparison before dependency
installation (it refuses no source branch), then delegates Python subset eligibility
to the existing audited classifier/consumer map. A missing PR comparison is a
failure, never permission to skip checks. There are no PR-number exceptions.

## Public CI only runs for pull requests based on dev or main

The `pull_request` triggers of `gate.yml` and `contributing-rules.yml` fire only for a
base of `dev` or `main`. A pull request opened against `intg/*` or any feature
branch runs neither `gate` nor `contributing-rules`, produces no architecture review and gets no
generated-artifact reproduction. The required check `gate` is demanded only by
the rulesets of `dev` and `main`.

Work therefore merges line by line into `intg/<line>` after local gates (every
test file that calls the changed code, plus the static gates), and a line opens
`intg/<line>` → `dev` only at a milestone, a dependency from another line or a
release cut. That node pull request carries the full CI, the architecture
review and the generated-artifact check. The flow is in
`.agents/skills/intg-workflow/SKILL.md`.

The branch table below lists only events that reach a workflow on `dev`. A pull
request into `intg/*`, `release/*` or another non-`dev`/`main` base is not
checked by `gate` or `contributing-rules` at all; its evidence is the line's local gates.

## Branch flow

Git flow is dev-first (`.github/git-flow.json`): `dev` is the integration
branch and a pull request into it may come from any source branch
(`pullRequestSources: "any"`). `release/*` branches are preparation-only and
target `dev`; `main` is historical and publishes nothing on push. Releases start
from the `release-tag.yml` dispatch on a full commit SHA from dev history.

| Event | Public workflows that run | What is checked |
|---|---|---|
| PR into `dev` from any source branch (feature, fix, docs, `intg/<line>` node PR, `release/*`, `hotfix/*`) | `gate`, `contributing-rules`; `windows-smoke` and `magpie-accounts` when their paths change | `gate`: static gates, Ruff, the generated-artifact check against the PR base, and pytest over four shards with files chosen by `scripts/ci/pytest_impact.py` (a non-code PR runs no pytest). `contributing-rules` checks identity, architecture and [design and issue references](../../CONTRIBUTING.md#设计先行), including on title and body edits. A finished `gate` run of a PR starts the architecture review. |
| PR into `main` | Same as a PR into `dev` | Identity and architecture checks still run. Design and issue references are dev-only. `pytest_impact.py` runs the full suite for a `main` target |
| PR into `intg/*`, `release/*` or any other base | No `gate`, no `contributing-rules`, no `windows-smoke`; only `magpie-accounts` when its paths change (it has no base filter) | Nothing else in public CI. The line's local gates are the evidence; the node PR `intg/<line>` → `dev` carries the full CI |
| Push to `dev` | `gate`; then `internal-track` after a successful push run | Full pytest suite. A push never cancels a running dev gate; the newest pending dev head runs next |
| Push to `main` | `gate` | Full pytest suite |
| Push to `intg/*` (including `intg/gui*`, `intg/sidecar*`, `intg/pac-v2-full-impl`) or any other branch | None | — |
| Any tag push, including `tsnet-v*` | None; no workflow has a tag trigger | — |
| Schedule or manual dispatch | `nightly-auto`, `windows-suite`, `track-release` | For new dev commits, `nightly-auto` dispatches `nightly-full` and both E2Es, checks the dev push gate and dispatches `release-nightly-promote` after all four pass. Standalone full runs remain available. |

The 2026-11-02 (Allen) rule that `dev` accepts only `release/*` and `hotfix/*`
PRs is superseded by the 2026-11-08 dev-first flow
([dev-first PR targeting](../guides/dev-source-branch-rule.md),
`.github/git-flow.json`). Since #442 the `pull_request` triggers of `gate.yml`
and `contributing-rules.yml` name only `dev` and `main` as bases, which ends both
checks for pull requests into `intg/*` and `release/*`.

No workflow on `dev` calls `scripts/ci/ci-plan.mjs`. The GUI, sidecar and native
suites it selects belonged to internal workflows (`gate-python.yml`,
`gate-gui.yml`) that the public repository does not carry, so the lanes below
describe the planner's code, not a check that runs today. Its only `CI_ROUTE`
refusals are missing event metadata, a checkout mismatch, an unverifiable
comparison and an invalid `.github/git-flow.json`; it has no source-branch rule.

The PAC migration lane is an exact branch name, `intg/pac-v2-full-impl`,
covering the user-approved daemon/CLI plus GUI replacement. It is not a
PR-number or arbitrary `intg/pac*` exception.

The integration prefixes are literal starts-with rules: `intg/gui-next` and
`intg/gui/topic` select the GUI suites; `feature/intg/gui-next` and legacy
`intg/<member>-gui` do not. Since 2026-11-03 (Allen) the component-source
restriction is removed: GUI and sidecar product changes no longer have to come
from `intg/*` sources; the integration branch names only add component suites.

For a push to `intg/gui*`, `intg/sidecar*` or the PAC branch, the planner uses
the complete branch difference against an independent dev merge base, rather
than the push's before/after interval. Merging dev back
into a sidecar branch can legitimately import GUI fixes already accepted on dev
(run #6565); those imported changes are not new GUI work on the sidecar branch.
Foreign-component edits in the merge resolution, earlier branch-only commits,
and renamed/deleted files still appear in the comparison diff that selects suites.

The planner logs `comparisonBase`, `comparisonHead` and `comparisonKind`.
In GitHub Actions it fetches dev in bounded depth steps. In a local checkout it
uses the available comparison first and fetches once without a depth limit if
needed. A local fetch can only create or fast-forward `origin/dev`.
If a historical push is checked after its head has landed, the planner searches up
to 128 commits on dev's first-parent history for an independent comparison point.
Missing history or a fast-forward history without that point refuses the integration push;
it never emits an unverified empty plan. Ordinary dev landing and main/tag/manual
policies are unchanged.

Ownership includes `src/gui/`, `src/mobe/gui*.py`, Python GUI tests and the
GUI release builder; sidecar ownership includes `sidecar/`, `tsnet*.py`,
sidecar/tsnet/forwarding-sidecar tests, `tests/test_ci_go_modules.py` and their
named fake-sidecar fixture.
Known prose files are exempt. Exact rules live in `component()`.

CI governance is shared infrastructure, not GUI/sidecar product ownership:
`.github/`, `scripts/ci-*`, `scripts/pytest*`, `tests/test_ci_*` (except the
sidecar-only `test_ci_go_modules.py`),
`tests/test_pytest_*`, `tests/test_gui_ci_migration.py`, and GUI `scripts/ci-*`.
Changing these inputs runs all relevant suites. Adding product changes beside
them no longer requires a specific source branch (2026-11-03). Dependencies/build inputs
and unknown paths are conservative full checks, not new implicit exemptions.

## Order and evidence

Each workflow computes the common plan once, in its existing first job:

- Python: `cli-help-inventory` publishes the plan; `unit` checks upstream
  success and boolean output completeness, then runs static checks and pytest.
  `unit` runs on failed prerequisites to report an explicit failure rather than
  allowing a skipped required check to look successful. Internal publication
  remains in unit, fenced to a successful full Python run on refs/heads/dev.
- GUI: `gui-unit` publishes the plan and runs generated-client/Node/migration
  checks at explicit file concurrency 2. Browser, Codex and package jobs need
  that success and their selected output.
- Sidecar: `test` publishes the plan before any Go installation. Build and live
  E2E jobs require both test success and the selected sidecar output. A rejected
  route fails the first job rather than starting expensive downstream jobs.

Python pull requests use `scripts/ci/pytest_impact.py` to select tracked test files from the verified merge
commit diff. A selected plan includes reverse dependencies and the six cross-repository Python guard tests.
Unreferenced documentation maps to `tests/tooling/`; source, support, fixture, dependency and uncertain inputs
fail closed to the complete suite. Pushes to `dev` and `main`, release targets and scheduled runs always use
all tracked test files. Four shards own whole files and collection errors remain visible.

New pushes supersede older Python runs of the same integration branch, just
as new PR revisions supersede their older checks. Dev/main publication runs
keep unique concurrency groups and are never automatically cancelled here.
Push and PR are still distinct validation contexts; no unaudited same-SHA
cross-workflow result reuse is introduced.

The Python consumer map is not blindly re-dated. If new consumers have appeared
since its audit, it still falls back to full. Tests whose names contain "unit"
can run real processes/databases; this ordering does not claim the remainder is
exclusively integration tests. Every release/full run still covers the full set.

## Deployment boundaries

Cold Python bootstrap has its own bounded stages: uv installation 6 minutes,
Python/locked dependencies 12, CLI inventory 2, with checkout/planning/tail
headroom inside a 25-minute preflight job. Task 22414 spent 227 seconds installing
uv and at least 353 downloading Python before the old 10-minute job cap; no tests
ran. Unit's 45-minute ceiling and test deadlines are unchanged. Setup failures
still fail the required unit prerequisite check.

A same-run Python environment artifact was tested locally, including a network-
disabled consumer, but was withdrawn before merge: the 124 MiB transfer hit
repeated HTTP 502s in task 22450 and acknowledged only 16 MiB before its 2-minute
upload limit. It is not a required or optional path in this workflow. Runner
cache was also reported unavailable by task 22418. Preinstalled, version-pinned
CI images or an operator-configured cache remain follow-up infrastructure work;
this change does not mutate global runner configuration or hide download errors.

PR checks report a route violation; enforcing merge refusal requires the repo's
required status-check policy. The observed dev protection has status checks
disabled. This change does not mutate server policy or prevent an administrator
from overriding CI. Any source branch may open a PR into dev, so no source
branch is enforced; the intended enforcement boundary is the PR plus
protected-branch permissions.

Skipping repeated component suites on dev is the agreed branch workflow, not
cryptographic reuse of prior test evidence. Conflicts or bypassed checks can
invalidate that assumption. Main/full validation remains the backstop. Internal
track publication still requires full Python; stable-pointer's existing rule
(follow main independently of CI) is unchanged.

Internal publication additionally re-reads the remote dev and internal refs and
fetches ancestry (unshallowing the CI checkout). The tested commit must belong
to current dev history. Already-published/newer internal results cause no write;
an older internal can advance to the tested commit even if dev has newer,
unvalidated work. This prevents a busy dev branch starving publication. Unrelated
history fails closed. The push uses an explicit lease on the observed tag,
including the absent-tag case: a concurrent publisher invalidates the stale
push rather than being overwritten. The mover timestamp remains after successful
push. Dev is not atomically frozen by this snapshot, and no unconditional force
retry or manual tag promotion is added.

Current #693 product fixture/download fixes are split into `intg/gui-ci-portability`
and `intg/sidecar-ci-portability`. #693 itself carries CI policy/test infrastructure
and a routine-test race fix. No bootstrap exemption or branch alias is added.

Measure queued time, first failure feedback, green critical path and summed job
seconds separately. Dependency ordering can increase a green run's wall time
while avoiding expensive work after an early failure. No runner quota increase,
global concurrency change, cache deployment or cross-workflow API polling is
part of this change.
