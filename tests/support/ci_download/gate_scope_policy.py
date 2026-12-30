"""Rules 10–17 for required checks, selector wiring, and nightly full runs.

This module imports common workflow readers from github_gate_policy.py in one
direction.  Keeping these rules together prevents required-check ownership,
selector behavior, and the scheduled backstop from drifting apart.

The publish job of pypi-publish.yml may hold id-token: write to exchange an
OpenID Connect token with PyPI in the approval-gated environment pypi
(owner 2026-12-03, D2 in docs/design/pypi-release-stable-2026-12-03.md).
The evaluate job of architecture-review.yml may hold statuses: write to
publish commit statuses (owner approval for #222). Since #1997 it compares
trusted gate inputs and has no grant to read Actions runs.
The actor-turn-audit job of gate.yml may read statuses and actions to check,
on a dev push, that the merged PR head carries the no-new-blocking-waits status
published by an architecture-review.yml run (KP-213 CI hard gate, owner
2026-12-07; ruling via the org-cell coordinator).  Only that job, only read.

Why actions: write is granted only to a manual dispatch (release_grant_allowed):
a human starts the publication chain. A pull request, an automatic event or an
automatic job whose dependencies were tampered with must not be able to trigger
a publication, so the registered job grants of the release workflows require a
workflow that only workflow_dispatch can start (020d635ac1 and 54f01b15fa,
2026-12-05; extended 2026-12-09 per owner ruling for package-clients.yml's
release job, which publishes candidate/signed prereleases with contents: write
only on refs/heads/dev after admit and manifest succeed). The id-token and
statuses grants above are registered separately.

S4a macOS formal signing (owner option B, 2026-12-15): only
package-clients.yml::desktop-macos-signed may use the approval-gated
`release-signing` environment. It must use hosted macOS arm64, and its
workflow must stay workflow_dispatch-only with no `self-hosted` runner
label on any job. The old signing runner label is retired.

TestFlight (owner approved 2026-12-20): testflight.yml::upload is the second
and only other job that may use `release-signing`. It is held to the same
hosted runner, dispatch-only and no-self-hosted rules, with the guard
`workflow_dispatch` on refs/heads/dev.

Automatic tracks (owner 2026-12-20, P1 of
docs/design/internal-five-platform-release-2026-12-20.md): the same two jobs
sign internal and nightly releases in the non-gated, dev-only
`macos-auto-signing` and `ios-auto-upload` environments. Each job names its
environment only as its admit job's signing_environment output, which admit
maps from the track (tests pin both maps); no other job may name any of the
three signing environments or that output.

The nightly-auto.yml orchestrator (owner 2026-12-15) may dispatch the
full suite, both dev-only E2Es and the nightly promoter. It shares the
scheduled job constraints below. Only the promoter holds the release App.

Two publication dispatchers hold actions: write (owner 2026-12-21, #1605):
the build and commit jobs of track-release.yml, which release internal on all
five platforms once a day from a schedule and nightly when the promoter
dispatches it, and the publish job of internal-publish.yml, which is manual
only since that schedule moved. They dispatch, wait for and rerun workflows.
Each is a whole-shape exception rather than a row in the grants table because
the danger is not the permission itself but what could reach it: the file, the
job, the exact triggers, the exact guard, contents: read at the top level and
the absence of any secret are each required. The secret context is matched as
a whole word wherever a string of the file carries it: `secrets.NAME` is only
one spelling, and `secrets['NAME']`, `secrets[format(...)]` and
`toJSON(secrets)` read the same values. R2, the Releases and the signing
secrets stay with the dispatched workflows and their gates.

contributing-rules.yml is held to the same whole-word match (KP-256 step 2
review): it must reference no secret in any spelling, because the check
runs with the run token only. An earlier check looked for the substring
`secrets.` and let the bracket, format and toJSON spellings through.

Decision (owner 2026-12-09, one integration branch per line): gate.yml and
contributing-rules.yml run for a pull request only when its base is dev or main
(PR_BASE_BRANCHES). A pull request into any other base (intg/*, a stacked
feature branch) starts no public CI. Inside a line, layers merge on the line
owner's local focused tests and static gates, and the node pull request from
intg/<line> into dev is the one that runs CI for the line.

The rule this replaces was written by f581fac754 (2026-12-06, PR #314,
"budget handwritten diffs against the actual PR base"). Until then gate.yml
carried `branches: [dev, main]` on pull_request (since f38a014ac0, #78),
and it was widened to `intg/mobe-0.5.5.5` on 2026-12-05 so that the release
candidate's integration pull requests got read-only checks (9921b735f5),
then narrowed again on 2026-12-06 when the candidate was finalized
(90f87a3539). f581fac754 removed the filter from both files, made this
module report any `branches` on gate.yml as "must cover all PR bases",
taught scripts/ci/architecture_review.py to review a pull request whose base
is not dev (budget against the actual base, tests with base feat/stack-1),
and added the stacked-pull-request rule to AGENTS.md. Its commit message
records no reason for the trigger change; that it served stacked pull
requests is inferred from these changes being made together.

What a gate run gives a pull request into another base, read from the
workflows: (a) the architecture review starts by itself only on a
workflow_run of a requested gate whose event is pull_request; (b) the
generated-output reproduction check (architecture_review.py
--check-generated) is a step of gate's static job, run only for
pull_request; (c) the old-name residual gate and the module boundary gate
compare the pull request with its own base.

The new flow covers those without a run on every base. The review budget is
computed on the node pull request intg -> dev, whose base is dev, and that
pull request's gate run carries the complete handwritten diff of the line,
the reproduction check, the residual gate and the boundary gate. The test
selection is unchanged: by target, pytest_impact.py forces the complete set
only for main and release/*, so the node pull request is selected like any
pull request into dev, and every push event runs the complete suite.

Both workflows run on dev and main. The dev ruleset additionally requires
contributing-rules and the no-new-blocking-waits status. See the rollout in
docs/guides/github-branch-rules.md.

Residual risk, accepted by t1rd (2026-12-08): a stacked pull request opened
straight into a feature branch, outside the intg/<line> flow, no longer
gets a gate run, so no architecture review starts for it. The accept comment
does not open a way around that: it needs a failed review that is waiting
for an explanation, and no review ran. A review started by hand with
workflow_dispatch still runs, and it ends as incomplete when the pull
request touches actor code or changes an output that a required gate would reproduce. AGENTS.md and the intg-workflow and
mobe-workflow skills are aligned with this flow by a separate documentation
change.

`branches` is compared as a whole set on purpose. A negated pattern
(`!intg/**`) and a wildcard (`*`) are rejected like any other wrong set: a
negation admits every base but the one named, which is the rule of
f581fac754 under another spelling, and a wildcard is no filter at all.
contributing-rules.yml keeps the production bases of gate.yml and admits the
exact pilot base through four pinned, read-only policy steps.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from hashlib import sha256
from typing import Any

from tests.support.ci_download.github_gate_policy import (
    Finding,
    GATE_FILE,
    CONTRIBUTING_RULES_FILE,
    REQUIRED_CHECK_OWNERS,
    STRICT_FILES,
    as_list,
    gate_path,
    is_instrumentation,
    jobs_of,
    load,
    trigger_names,
    triggers,
    workflow_files,
)

GATE_PR_TYPES = frozenset({"opened", "synchronize", "reopened"})
CONTRIBUTING_RULES_PR_TYPES = GATE_PR_TYPES | {"edited"}
PILOT_BRANCH = "mq-pilot-r2"
PILOT_GATE = "mq-pilot-r2-gate.yml"
PILOT_WAITS = "mq-pilot-r2-waits.yml"
PILOT_GROUP_TRIGGER = {"types": ["checks_requested"], "branches": [PILOT_BRANCH]}
PILOT_TRIGGERS = {
    "pull_request": {"types": ["opened", "synchronize", "reopened"], "branches": [PILOT_BRANCH]},
    "merge_group": PILOT_GROUP_TRIGGER,
}
PILOT_IF = "github.event_name == 'merge_group' || github.event.pull_request.base.ref == 'mq-pilot-r2'"
PRODUCTION_HYGIENE_IF = "github.event_name == 'pull_request' && github.event.pull_request.base.ref != 'mq-pilot-r2'"
PILOT_HYGIENE_STEPS_SHA256 = "3e2500caf4863a846e2641b1ac506f88dd31293523c5bbed90ab30ee5f375d8a"
PILOT_PUBLISH_SHA256 = "8b21ebfdb2ca909e508b0efd1993110af22a0bc63c40e121b1578f20ef73f6fd"
PILOT_VERIFY_SHA256 = "60302bdcd98166320206c6bafac2bca3ca8cd082c0f666ae6be4dc9013b6e62a"
HYGIENE_IF = PILOT_IF + " || github.event.action != 'edited' || github.event.changes.title != null || github.event.changes.body != null"
HYGIENE_NAME = "${{ (" + HYGIENE_IF + ") && 'contributing-rules' || 'ignored PR edit' }}"
BACKSTOP_BRANCHES = frozenset({"dev", "main"})
PR_BASE_BRANCHES = frozenset({"dev", "main"})
TRIGGER_FILTERS = ("paths", "paths-ignore", "branches-ignore")
NIGHTLY_TRIGGER_FILTERS = ("paths", "paths-ignore", "branches", "branches-ignore", "tags", "tags-ignore")
GATE_CANCEL_IN_PROGRESS = "${{ github.event_name == 'pull_request' }}"
REQUIRED_CONCURRENCY_GROUPS = {
    GATE_FILE: "gate-${{ github.event.pull_request.number || github.ref }}",
    CONTRIBUTING_RULES_FILE: "contributing-rules-${{ github.event.pull_request.number || github.sha }}",
}
JOB_TOKEN_SCOPES = frozenset({"contents", "pull-requests"})
OIDC_PUBLISH_JOBS = {("pypi-publish.yml", "publish"): "pypi"}
SIGNING_RUNNER_JOB = ("package-clients.yml", "desktop-macos-signed")
SIGNING_ENVIRONMENT = "release-signing"
SIGNING_ENVIRONMENTS = frozenset({SIGNING_ENVIRONMENT, "macos-auto-signing", "ios-auto-upload"})
SIGNING_ENVIRONMENT_EXPRESSION = "${{ needs.admit.outputs.signing_environment }}"
SIGNING_GUARD = (
    "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev' && "
    "needs.admit.outputs.run_macos_signed == 'true' && needs.admit.outputs.signing == 'formal'"
)
APP_STORE_UPLOAD_JOB = ("testflight.yml", "upload")
APP_STORE_UPLOAD_GUARD = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
SIGNING_RUNNER_GUARDS = {SIGNING_RUNNER_JOB: SIGNING_GUARD, APP_STORE_UPLOAD_JOB: APP_STORE_UPLOAD_GUARD}
SIGNING_RUNNER_LABELS = {SIGNING_RUNNER_JOB: "macos-15", APP_STORE_UPLOAD_JOB: "xcode-27"}
E2E_RUNNER_JOB = ("e2e-macos-isolated.yml", "isolated-macos")
E2E_RUNNER_LABEL = "macos-e2e"
STRICT_PREAMBLE = "set -euo pipefail"
RUN_TOKEN = "${{ github.token }}"
LIVE_PULL_REQUEST_API = "repos/${GITHUB_REPOSITORY}/pulls/"


def check_key(text: Any) -> str:
    """Return a required-check id or display name in canonical form."""

    return str(text or "").strip().casefold()


def reserved_names_of(job_name: str, job: dict[str, Any]) -> set[str]:
    """Return required check names claimed by a job id or display name."""

    claimed = {check_key(job_name), check_key(job.get("name"))}
    return {check for check in REQUIRED_CHECK_OWNERS if check in claimed}


def shape_digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def pilot_gate_allowed(document: dict[str, Any], name: str, job_name: str, check: str) -> bool:
    if (name, job_name, check) != (PILOT_GATE, "gate", "gate"):
        return False
    jobs = jobs_of(document)
    production = jobs_of(load(gate_path().read_text(encoding="utf-8")))
    return (document.get("name") == "mq-pilot-r2-gate" and triggers(document) == PILOT_TRIGGERS
            and document.get("permissions") == {"contents": "read"}
            and set(jobs) == set(production) and jobs["gate"] == production["gate"])


def pilot_waits_allowed(document: dict[str, Any]) -> bool:
    jobs = jobs_of(document)
    return (set(document) <= {True, "on", "name", "permissions", "concurrency", "jobs"}
            and not (True in document and "on" in document)
            and document.get("name") == "mq-pilot-r2-waits" and triggers(document) == PILOT_TRIGGERS
            and document.get("permissions") == {} and set(jobs) == {"verify", "publish"}
            and document.get("concurrency") == {
                "group": "mq-pilot-r2-waits-${{ github.event_name }}-${{ github.event.pull_request.number || github.sha }}",
                "cancel-in-progress": GATE_CANCEL_IN_PROGRESS,
            }
            and shape_digest(jobs["verify"]) == PILOT_VERIFY_SHA256
            and shape_digest(jobs["publish"]) == PILOT_PUBLISH_SHA256)


def foreign_required_check_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    """Report a required check claimed outside its owning workflow."""

    found: list[Finding] = []
    for job_name, job in jobs_of(document).items():
        for check in sorted(reserved_names_of(job_name, job)):
            owner = REQUIRED_CHECK_OWNERS[check]
            if name != owner and not pilot_gate_allowed(document, name, job_name, check):
                found.append(Finding(name, 0, f"job {job_name!r} uses the reserved check name {check!r}: only {owner} may define that required job"))
    return found


def _condition(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _shell_overrides(job: dict[str, Any], document: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for where, block in (("workflow", document), ("job", job)):
        run_defaults = ((block.get("defaults") or {}).get("run") or {})
        if "shell" in run_defaults:
            found.append(f"{where} defaults.run.shell")
    return found


def owned_job_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    """Report the shape of a required job in its owning workflow."""

    found: list[Finding] = []
    jobs = jobs_of(document)
    if name == CONTRIBUTING_RULES_FILE and len(jobs) != 1:
        found.append(Finding(name, 0, f"defines {len(jobs)} jobs {sorted(jobs)}, not exactly one job"))
    for check, owner in REQUIRED_CHECK_OWNERS.items():
        if name != owner:
            continue
        matching = [job_name for job_name in jobs if check_key(job_name) == check]
        if len(matching) != 1:
            found.append(Finding(name, 0, f"defines {len(matching)} jobs with id {check!r}, not exactly one"))
            continue
        job_name = matching[0]
        job = jobs[job_name]
        valid_name = "name" not in job if check == "gate" else job.get("name") == HYGIENE_NAME
        if not valid_name:
            found.append(Finding(name, 0, f"job {job_name} overrides its check name with name: {job.get('name')!r}"))
        if "strategy" in job:
            found.append(Finding(name, 0, f"job {job_name} has a strategy: a matrix renames the required check"))
        expected_if = "always()" if check == "gate" else HYGIENE_IF
        if _condition(job.get("if")) != expected_if:
            found.append(Finding(name, 0, f"job {job_name} if is {job.get('if')!r}, must be {expected_if!r}"))
        if check != "gate" and "needs" in job:
            found.append(Finding(name, 0, f"job {job_name} has needs: {job['needs']!r}; a skipped dependency skips it"))
        if "environment" in job:
            found.append(Finding(name, 0, f"job {job_name} has environment: {job['environment']!r}"))
        if check == "gate" and "concurrency" in job:
            found.append(Finding(name, 0, f"job {job_name} has job-level concurrency"))
        for override in _shell_overrides(job, document):
            found.append(Finding(name, 0, f"job {job_name} runs under a {override} override"))
        steps = [step for step in job.get("steps") or [] if isinstance(step, dict)]
        if check == "gate" and len(steps) != 1:
            found.append(Finding(name, 0, f"job {job_name} has {len(steps)} steps, not exactly one"))
        if not any("run" in step for step in steps):
            found.append(Finding(name, 0, f"job {job_name} has no run step that decides its result"))
        pilot_steps = [step for step in steps if step.get("if") == PILOT_IF] if check == "contributing-rules" else []
        if check == "contributing-rules" and shape_digest(pilot_steps) != PILOT_HYGIENE_STEPS_SHA256:
            found.append(Finding(name, 0, "pilot contribution steps differ from the pinned read-only policy"))
        for index, step in enumerate(steps):
            permitted_if = {PILOT_IF, PRODUCTION_HYGIENE_IF} if check == "contributing-rules" else {None}
            if step.get("if") not in permitted_if:
                found.append(Finding(name, 0, f"job {job_name} step[{index}] has a step-level if: {step['if']!r}"))
            if "run" not in step:
                continue
            if "shell" in step:
                found.append(Finding(name, 0, f"job {job_name} step[{index}] overrides the shell"))
            if not str(step["run"]).lstrip().startswith(STRICT_PREAMBLE):
                found.append(Finding(name, 0, f"job {job_name} step[{index}] does not start with {STRICT_PREAMBLE!r}"))
    return found


def trigger_config(document: dict[str, Any], trigger: str) -> dict[str, Any] | None:
    block = triggers(document)
    if not isinstance(block, dict):
        return None
    config = block.get(trigger)
    return config if isinstance(config, dict) else None


def trigger_values(document: dict[str, Any], trigger: str, key: str) -> set[str] | None:
    config = trigger_config(document, trigger)
    if config is None:
        return None
    return {str(item) for item in as_list(config.get(key))}


def trigger_filter_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    block = triggers(document)
    found: list[Finding] = []
    if not isinstance(block, dict):
        return [Finding(name, 0, f"top-level 'on' must be a mapping, got {block!r}")]
    for trigger, config in block.items():
        if not isinstance(config, dict):
            continue
        for key in TRIGGER_FILTERS:
            if key in config:
                found.append(Finding(name, 0, f"on.{trigger} defines {key!r}, which can leave a required check pending"))
    return found


def required_trigger_offenders(documents: dict[str, dict[str, Any]]) -> list[Finding]:
    found: list[Finding] = []
    gate = documents.get(GATE_FILE)
    hygiene = documents.get(CONTRIBUTING_RULES_FILE)
    for file_name, document in ((GATE_FILE, gate), (CONTRIBUTING_RULES_FILE, hygiene)):
        if document is None:
            found.append(Finding(file_name, 0, "the owning file of a required check is missing"))
        else:
            found.extend(trigger_filter_offenders(document, file_name))
    if gate is None or hygiene is None:
        return found
    gate_types = trigger_values(gate, "pull_request", "types")
    if gate_types != GATE_PR_TYPES:
        found.append(Finding(GATE_FILE, 0, f"on.pull_request.types is {sorted(gate_types or [])}, must be exactly {sorted(GATE_PR_TYPES)}"))
    push_branches = trigger_values(gate, "push", "branches") or set()
    if push_branches != BACKSTOP_BRANCHES:
        found.append(Finding(GATE_FILE, 0, f"on.push.branches is {sorted(push_branches)}, must be exactly {sorted(BACKSTOP_BRANCHES)}"))
    gate_branches = trigger_values(gate, "pull_request", "branches")
    if gate_branches != PR_BASE_BRANCHES:
        found.append(Finding(GATE_FILE, 0, f"on.pull_request.branches is {sorted(gate_branches or [])}, must be exactly {sorted(PR_BASE_BRANCHES)}"))
    if trigger_names(hygiene) != {"pull_request", "merge_group"} or trigger_config(hygiene, "merge_group") != PILOT_GROUP_TRIGGER:
        found.append(Finding(CONTRIBUTING_RULES_FILE, 0, "triggers must be only pull_request and the exact pilot merge_group"))
    hygiene_types = trigger_values(hygiene, "pull_request", "types")
    if hygiene_types != CONTRIBUTING_RULES_PR_TYPES:
        found.append(Finding(CONTRIBUTING_RULES_FILE, 0, f"on.pull_request.types is {sorted(hygiene_types or [])}, must be exactly {sorted(CONTRIBUTING_RULES_PR_TYPES)}"))
    hygiene_branches = trigger_values(hygiene, "pull_request", "branches") or set()
    if PILOT_BRANCH not in hygiene_branches:
        found.append(Finding(CONTRIBUTING_RULES_FILE, 0, "missing exact pilot pull request branch"))
    hygiene_branches -= {PILOT_BRANCH}
    if hygiene_branches != gate_branches:
        found.append(Finding(CONTRIBUTING_RULES_FILE, 0, f"on.pull_request.branches {sorted(hygiene_branches or [])} differ from {GATE_FILE}'s {sorted(gate_branches or [])}"))
    return found


def concurrency_group(block: Any) -> str:
    return str(block.get("group") or "") if isinstance(block, dict) else str(block or "")


def concurrency_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    found: list[Finding] = []
    block = document.get("concurrency")
    job_blocks = {key: job["concurrency"] for key, job in jobs_of(document).items() if "concurrency" in job}
    if name == CONTRIBUTING_RULES_FILE:
        if "concurrency" in document:
            found.append(Finding(name, 0, "workflow-level concurrency can cancel validation on an ignored edit"))
        block = job_blocks.pop("contributing-rules", None)
        if not isinstance(block, dict) or block.get("cancel-in-progress") != GATE_CANCEL_IN_PROGRESS:
            found.append(Finding(name, 0, "contributing-rules job requires pull-request-only cancel-in-progress"))
    group = concurrency_group(block)
    expected = REQUIRED_CONCURRENCY_GROUPS.get(name)
    if expected is not None and group != expected:
        found.append(Finding(name, 0, f"concurrency group is {group!r}, must be exactly {expected!r}"))
    prefixes = {owner: f"{check}-" for check, owner in REQUIRED_CHECK_OWNERS.items()}
    groups = [(f"job {key}", concurrency_group(value).casefold()) for key, value in job_blocks.items()]
    if expected is None:
        groups.append(("workflow", group.casefold()))
    for where, value in groups:
        for owner, prefix in prefixes.items():
            if value.startswith(prefix):
                found.append(Finding(name, 0, f"{where} concurrency group {value!r} uses {owner}'s prefix {prefix!r}"))
    return found


def cancel_policy_offenders(documents: dict[str, dict[str, Any]]) -> list[Finding]:
    gate = documents.get(GATE_FILE) or {}
    block = gate.get("concurrency")
    cancel = block.get("cancel-in-progress") if isinstance(block, dict) else None
    found = []
    if cancel != GATE_CANCEL_IN_PROGRESS:
        found.append(Finding(GATE_FILE, 0, f"concurrency.cancel-in-progress is {cancel!r}, must be {GATE_CANCEL_IN_PROGRESS!r}"))
    if isinstance(block, dict) and block.get("queue", "single") != "single":
        found.append(Finding(GATE_FILE, 0, "concurrency.queue must keep only one pending push"))
    return found


def environment_name(job: dict[str, Any]) -> str | None:
    """Return the name of the environment a job runs in, if it declares one."""

    declared = job.get("environment")
    if isinstance(declared, dict):
        declared = declared.get("name")
    return declared if isinstance(declared, str) else None


def oidc_grant_allowed(name: str, job_name: str, job: dict[str, Any], scope: str, level: Any) -> bool:
    """Return whether an id-token grant is the registered PyPI publishing exception."""

    expected = OIDC_PUBLISH_JOBS.get((name, job_name))
    return scope == "id-token" and level == "write" and expected is not None and environment_name(job) == expected


def architecture_review_grant_allowed(name: str, job_name: str, scope: str, level: Any) -> bool:
    """Permit publishing review verdicts only in the trusted evaluator."""

    return (name, job_name, scope, level) == ("architecture-review.yml", "evaluate", "statuses", "write")


def actor_turn_audit_grant_allowed(name: str, job_name: str, scope: str, level: Any) -> bool:
    """Permit reading the review status and its run only in the dev-push ledger audit."""

    return (name, job_name) == (GATE_FILE, "actor-turn-audit") and (scope, level) in (
        ("statuses", "read"), ("actions", "read")
    )


def release_grant_allowed(document: dict[str, Any], name: str, job_name: str, job: dict[str, Any], scope: str, level: Any) -> bool:
    grants = {
        ("release-tag.yml", "tags"): {("actions", "read")},
        ("release-tag.yml", "releases"): {("contents", "write")},
        ("release-tag.yml", "dispatch"): {("actions", "write")},
        ("wheel-release.yml", "admit"): {("actions", "read")},
        ("pypi-publish.yml", "candidate"): {("actions", "read")},
        ("wheel-release.yml", "publish"): {("actions", "read"), ("contents", "write")},
        ("package-clients.yml", "release"): {("contents", "write")},
        ("package-clients.yml", "admit"): {("contents", "read"), ("actions", "read")},
        ("testflight.yml", "admit"): {("contents", "read"), ("actions", "read")},
        ("release-nightly-promote.yml", "admit"): {("actions", "read")},
        ("release-nightly-promote.yml", "publish"): {("actions", "write")},
        ("release-desktop.yml", "admit"): {("contents", "read"), ("actions", "read")},
        ("release-desktop.yml", "dispatch"): {("contents", "read"), ("actions", "write")},
        ("release-desktop.yml", "publish"): {("contents", "write"), ("actions", "read")},
    }
    if (scope, level) not in grants.get((name, job_name), set()):
        return False
    guard = "github.ref == 'refs/heads/dev'"
    if (name, job_name) == ("pypi-publish.yml", "candidate"):
        guard += " && inputs.target == 'candidate'"
    if (name, job_name) == ("package-clients.yml", "release"):
        guard = (
            "always() && needs.admit.result == 'success' && "
            f"needs.manifest.result == 'success' && {guard}"
        )
    if job_name in {"tags", "releases", "dispatch", "publish"}:
        guard += " && !inputs.dry_run"
    return trigger_names(document) == {"workflow_dispatch"} and job.get("if") == guard


SCHEDULED_PUBLICATION_JOBS = {
    ("nightly-auto.yml", "orchestrate"),
}
SCHEDULED_PUBLICATION_GRANTS = frozenset({("actions", "write"), ("actions", "read")})
SCHEDULED_PUBLICATION_GUARD = "github.ref == 'refs/heads/dev'"
SECRET_CONTEXT = re.compile(r"\bsecrets\b")


def scheduled_publication_grant_allowed(document: dict[str, Any], name: str, job_name: str, job: dict[str, Any], scope: str, level: Any) -> bool:
    """Return whether an actions grant is one of the registered scheduled dispatchers."""

    if (name, job_name) not in SCHEDULED_PUBLICATION_JOBS or (scope, level) not in SCHEDULED_PUBLICATION_GRANTS:
        return False
    return (
        trigger_names(document) == {"schedule", "workflow_dispatch"}
        and job.get("if") == SCHEDULED_PUBLICATION_GUARD
        and document.get("permissions") == {"contents": "read"}
        and not any(SECRET_CONTEXT.search(text) for text in strings_of(document))
    )


DISPATCHER_SHAPES = {
    ("track-release.yml", "build"): ({"schedule", "workflow_dispatch"}, "github.ref == 'refs/heads/dev'"),
    ("track-release.yml", "commit"): (
        {"schedule", "workflow_dispatch"},
        "github.ref == 'refs/heads/dev' && !inputs.dry_run && needs.build.outputs.status == 'complete'",
    ),
    ("internal-publish.yml", "publish"): ({"workflow_dispatch"}, "github.ref == 'refs/heads/dev'"),
}


def dispatcher_grant_allowed(document: dict[str, Any], name: str, job_name: str, job: dict[str, Any], scope: str, level: Any) -> bool:
    """Return whether actions: write belongs to a registered publication dispatcher in its exact shape."""

    triggers_required, guard = DISPATCHER_SHAPES.get((name, job_name), (None, None))
    if guard is None or (scope, level) != ("actions", "write"):
        return False
    return (
        trigger_names(document) == triggers_required
        and job.get("if") == guard
        and document.get("permissions") == {"contents": "read"}
        and not any(SECRET_CONTEXT.search(text) for text in strings_of(document))
    )


def signing_runner_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    """Restrict the signing environments to the registered dispatch-only hosted macOS jobs."""

    found: list[Finding] = []
    jobs = jobs_of(document)
    signing_workflows = {workflow for workflow, _ in SIGNING_RUNNER_GUARDS}
    for workflow, job_name in SIGNING_RUNNER_GUARDS:
        if name == workflow and job_name not in jobs:
            found.append(Finding(name, 0, f"missing signing job {job_name}"))
    for job_name, job in jobs.items():
        raw_runs_on = job.get("runs-on")
        labels = as_list(raw_runs_on)
        env_name = environment_name(job)
        if "macos-signing" in labels:
            found.append(Finding(name, 0, f"job {job_name} uses the retired macos-signing runner label"))
        if name in signing_workflows and "self-hosted" in labels:
            found.append(Finding(name, 0, f"job {job_name} uses forbidden 'self-hosted' label"))
        if (name, job_name) not in SIGNING_RUNNER_GUARDS:
            if env_name in SIGNING_ENVIRONMENTS or "signing_environment" in str(job.get("environment") or ""):
                found.append(Finding(name, 0, f"job {job_name} may not use a signing environment ({env_name!r})"))
            continue
        if trigger_names(document) != {"workflow_dispatch"}:
            found.append(Finding(name, 0, f"signing workflow triggers {sorted(trigger_names(document))}, must be only workflow_dispatch"))
        expected_label = SIGNING_RUNNER_LABELS[(name, job_name)]
        if raw_runs_on != expected_label:
            found.append(Finding(name, 0, f"job {job_name} runs-on is {raw_runs_on!r}, must be {expected_label!r}"))
        if env_name != SIGNING_ENVIRONMENT_EXPRESSION:
            found.append(Finding(name, 0, f"job {job_name} environment is {env_name!r}, must be {SIGNING_ENVIRONMENT_EXPRESSION!r}"))
        if _condition(job.get("if")) != SIGNING_RUNNER_GUARDS[(name, job_name)]:
            found.append(Finding(name, 0, f"job {job_name} must keep its registered dispatch and dev guards"))
    return found


def e2e_runner_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    """Restrict the macos-e2e runner label to the one dispatch-only isolated E2E job.

    Symmetric with signing_runner_offenders (Gap 2, 2026-12-11): the label may
    appear only on e2e-macos-isolated.yml::isolated-macos, the workflow must be
    dispatch-only, runs-on must be exactly the singleton list [macos-e2e] with
    no self-hosted label, and the job must keep its dev guard.
    """

    found: list[Finding] = []
    for job_name, job in jobs_of(document).items():
        raw_runs_on = job.get("runs-on")
        labels = [str(item) for item in as_list(raw_runs_on)]
        if E2E_RUNNER_LABEL not in labels:
            continue
        if (name, job_name) != E2E_RUNNER_JOB:
            found.append(
                Finding(
                    name,
                    0,
                    f"job {job_name} uses {E2E_RUNNER_LABEL}; only {E2E_RUNNER_JOB[0]}::{E2E_RUNNER_JOB[1]} may use it",
                )
            )
            continue
        if trigger_names(document) != {"workflow_dispatch"}:
            found.append(Finding(name, 0, f"macOS E2E workflow triggers {sorted(trigger_names(document))}, must be only workflow_dispatch"))
        if raw_runs_on != [E2E_RUNNER_LABEL]:
            found.append(Finding(name, 0, f"job {job_name} runs-on is {raw_runs_on!r}, must be [{E2E_RUNNER_LABEL!r}]"))
        if "self-hosted" in labels:
            found.append(Finding(name, 0, f"job {job_name} must not add the 'self-hosted' label"))
        cond = _condition(job.get("if"))
        if "github.ref == 'refs/heads/dev'" not in cond:
            found.append(Finding(name, 0, f"job {job_name} if must include the dev guard"))
    return found


def issue_rollup_grant_allowed(document, name, job_name, job, scope, level) -> bool:
    """Only trusted default-branch code may update issues, never the PR listener."""
    return (
        (name, job_name, scope, level) == ("sub-issue-rollup.yml", "rollup", "issues", "write")
        and triggers(document) == {
            "workflow_run": {"workflows": ["Sub-issue merge"], "types": ["completed"]},
            "issues": {"types": ["closed", "reopened"]},
        }
        and job.get("runs-on") == "ubuntu-latest"
        and job.get("if") == (
            "github.ref == 'refs/heads/dev' && (github.event_name == 'issues' || "
            "(github.event.workflow_run.event == 'pull_request' && github.event.workflow_run.conclusion == 'success'))"
        )
        and job.get("permissions") == {"contents": "read", "pull-requests": "read", "issues": "write"}
    )


STALE_ISSUE_TRIGGERS = {
    "schedule": [{"cron": "0 2 * * *"}],
    "workflow_dispatch": {"inputs": {"dry-run": {
        "description": "只预览，不修改 Issue", "type": "boolean", "default": True,
    }}},
}
STALE_ISSUE_INPUTS = {
    "debug-only": "${{ github.event_name == 'workflow_dispatch' && inputs.dry-run }}",
    "days-before-issue-stale": 5,
    "days-before-issue-close": 2,
    "days-before-pr-stale": -1,
    "days-before-pr-close": -1,
    "stale-issue-label": "stale",
    "exempt-issue-labels": "pinned,keep-open",
    "remove-stale-when-updated": True,
    "remove-pr-stale-when-updated": False,
    "close-issue-reason": "not_planned",
    "operations-per-run": 100,
    "sort-by": "updated",
    "ascending": True,
}
STALE_ISSUE_MESSAGES = {"stale-issue-message", "close-issue-message"}


def stale_issue_grant_allowed(
    document: dict[str, Any], name: str, job_name: str, job: dict[str, Any], scope: str, level: Any,
) -> bool:
    """Permit the issue-only stale action on the canonical dev branch and nowhere else."""
    if (name, job_name, scope, level) != ("stale-issues.yml", "stale-issues", "issues", "write"):
        return False
    events = triggers(document)
    if (
        set(document) - {True, "on", "name", "permissions", "concurrency", "jobs"}
        or (True in document and "on" in document)
        or events != STALE_ISSUE_TRIGGERS
        or events["workflow_dispatch"]["inputs"]["dry-run"]["default"] is not True
        or document.get("permissions") != {"contents": "read"}
        or set(document["jobs"]) != {job_name}
        or set(job) != {"if", "runs-on", "permissions", "steps"}
        or job["if"] != "github.repository == 'Hyprial/mobe' && github.ref == 'refs/heads/dev'"
        or job["runs-on"] != "ubuntu-latest"
        or job["permissions"] != {"contents": "read", "issues": "write"}
    ):
        return False
    steps = job["steps"]
    if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], dict):
        return False
    step = steps[0]
    if (
        set(step) != {"uses", "with"}
        or step["uses"] != "actions/stale@4391f3da665fdf50b6810c1a66712fb9ba21aa93"
        or not isinstance(step["with"], dict)
    ):
        return False
    inputs = step["with"]
    return (
        set(inputs) == STALE_ISSUE_INPUTS.keys() | STALE_ISSUE_MESSAGES
        and all(type(inputs[key]) is type(value) and inputs[key] == value for key, value in STALE_ISSUE_INPUTS.items())
        and all(
            isinstance(inputs[key], str) and bool(inputs[key].strip()) and "${{" not in inputs[key]
            for key in STALE_ISSUE_MESSAGES
        )
    )


def job_permission_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    found: list[Finding] = []
    for job_name, job in jobs_of(document).items():
        if "permissions" not in job:
            continue
        declared = job["permissions"]
        if not isinstance(declared, dict):
            found.append(Finding(name, 0, f"job {job_name} permissions {declared!r} is not a scope mapping"))
            continue
        for scope, level in declared.items():
            if (name, job_name, scope, level) == (PILOT_WAITS, "publish", "statuses", "write") and pilot_waits_allowed(document):
                continue
            if release_grant_allowed(document, name, job_name, job, scope, level):
                continue
            if scheduled_publication_grant_allowed(document, name, job_name, job, scope, level):
                continue
            if dispatcher_grant_allowed(document, name, job_name, job, scope, level):
                continue
            if issue_rollup_grant_allowed(document, name, job_name, job, scope, level):
                continue
            if stale_issue_grant_allowed(document, name, job_name, job, scope, level):
                continue
            if (name, job_name, scope, level) == (CONTRIBUTING_RULES_FILE, "contributing-rules", "issues", "read"):
                continue
            if oidc_grant_allowed(name, job_name, job, scope, level) or architecture_review_grant_allowed(
                name, job_name, scope, level
            ) or actor_turn_audit_grant_allowed(name, job_name, scope, level):
                continue
            if scope not in JOB_TOKEN_SCOPES or level != "read":
                found.append(Finding(name, 0, f"job {job_name} permissions grants {scope}: {level}; only contents and pull-requests may be read"))
    return found


_EVENT_KEY = r"(?:\bevent|\[\s*['\"]event['\"]\s*\])"
_EVENT_BODY = re.compile(_EVENT_KEY + r"\s*(?:\.\s*pull_request|\[\s*['\"]pull_request['\"]\s*\])\s*(?:\.\s*body\b|\[\s*['\"]body['\"]\s*\])|toJSON\(\s*github\s*(?:\.\s*event|\[\s*['\"]event['\"]\s*\])?\s*(?:\.\s*pull_request|\[\s*['\"]pull_request['\"]\s*\])?\s*\)", re.IGNORECASE)
_ALLOWED_EVENT_READ = re.compile(r"github\s*\.\s*event\s*\.\s*pull_request\s*\.\s*number\b", re.IGNORECASE)
_HYGIENE_EVENT_READS = (re.compile(r"github\s*\.\s*event(?:_path)?\b", re.IGNORECASE), re.compile(r"\bgithub\s*\[", re.IGNORECASE), re.compile(r"toJSON\(\s*github", re.IGNORECASE), re.compile(r"GITHUB_EVENT_PATH", re.IGNORECASE))


def strings_of(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                yield key
            yield from strings_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings_of(item)
    elif isinstance(value, str):
        yield value


def event_body_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    return [Finding(name, 0, f"reads the pull request body from the event payload: {match.group(0)!r}") for text in strings_of(document) for match in _EVENT_BODY.finditer(text)]


def hygiene_event_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    """Allow the exact edit expressions only in the job's condition and display name."""

    jobs = dict(document.get("jobs") or {})
    job = dict(jobs_of(document).get("contributing-rules") or {})
    for key, expected in (("if", HYGIENE_IF), ("name", HYGIENE_NAME)):
        if job.get(key) == expected:
            del job[key]
    steps = job.get("steps", [])
    pilot = [step for step in steps if step.get("if") == PILOT_IF]
    if shape_digest(pilot) == PILOT_HYGIENE_STEPS_SHA256:
        steps = [step for step in steps if step.get("if") != PILOT_IF]
    job["steps"] = [{key: value for key, value in step.items()
                     if key != "if" or value != PRODUCTION_HYGIENE_IF} for step in steps]
    jobs["contributing-rules"] = job
    remaining = {**document, "jobs": jobs}
    return [
        Finding(name, 0, f"reaches the event outside github.event.pull_request.number: {match.group(0)!r} in {text!r}")
        for text in strings_of(remaining)
        for pattern in _HYGIENE_EVENT_READS
        for match in pattern.finditer(_ALLOWED_EVENT_READ.sub("", text))
    ]


def live_body_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    found: list[Finding] = []
    if any(SECRET_CONTEXT.search(text) for text in strings_of(document)):
        found.append(Finding(name, 0, "references a secret; the hygiene check uses only the run token"))
    job = jobs_of(document).get("contributing-rules") or {}
    if job.get("permissions") != {"contents": "read", "pull-requests": "read", "issues": "read"}:
        found.append(Finding(name, 0, f"job contributing-rules permissions are {job.get('permissions')!r}, must read contents and pull-requests plus issues"))
    readers = [step for step in job.get("steps") or [] if isinstance(step, dict) and (step.get("env") or {}).get("GH_TOKEN") == RUN_TOKEN and "gh api" in str(step.get("run") or "") and LIVE_PULL_REQUEST_API in str(step.get("run") or "") and "check_pr_hygiene.py" in str(step.get("run") or "") and "submitted-by" in str(step.get("run") or "")]
    if len(readers) != 1:
        found.append(Finding(name, 0, f"{len(readers)} steps read the live pull request with GH_TOKEN={RUN_TOKEN} and check it, not exactly one"))
    return found


ALLOWED_PYTEST_SETUP_CONDITIONS: dict[str, str] = {
    "Fetch the fixed selector replay history": "steps.select_tests.outputs.run_shard == 'true'",
    "Install the locked environment": "steps.select_tests.outputs.run_shard == 'true'",
    "Install the pinned Pi SDK": "steps.select_tests.outputs.needs_native == 'true'",
    "Build and stage the native engine": "steps.select_tests.outputs.needs_native == 'true'",
}
SETUP_NODE_CONDITION = "steps.select_tests.outputs.needs_native == 'true'"


def is_allowed_pytest_setup_condition(
    step: dict[str, Any], index: int, select_index: int | None, run_index: int | None
) -> bool:
    if select_index is None or run_index is None or not (select_index < index < run_index):
        return False
    condition = _condition(step.get("if"))
    name = str(step.get("name") or "")
    if name in ALLOWED_PYTEST_SETUP_CONDITIONS:
        return condition == ALLOWED_PYTEST_SETUP_CONDITIONS[name]
    if str(step.get("uses") or "").startswith("actions/setup-node@"):
        return condition == SETUP_NODE_CONDITION
    return False


def selector_wiring_offenders(document: dict[str, Any], name: str) -> list[Finding]:
    """Validate selector invocation, bounded setup-only conditions, and S4 checks."""

    found: list[Finding] = []
    pytest_job = jobs_of(document).get("pytest") or {}
    if "if" in pytest_job:
        found.append(Finding(name, 0, "pytest job must not have a job-level if"))
    steps = [step for step in pytest_job.get("steps") or [] if isinstance(step, dict)]
    select_indices = [idx for idx, step in enumerate(steps) if step.get("name") == "Select this shard's test files"]
    run_indices = [idx for idx, step in enumerate(steps) if step.get("name") == "Run the shard"]
    select_index = select_indices[0] if len(select_indices) == 1 else None
    run_index = run_indices[0] if len(run_indices) == 1 else None
    for index, step in enumerate(steps):
        if "if" in step and not is_instrumentation(step) and not is_allowed_pytest_setup_condition(step, index, select_index, run_index):
            found.append(Finding(name, 0, f"pytest step[{index}] has a non-instrumentation if"))
    checkout = [step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")]
    if not checkout or any((step.get("with") or {}).get("fetch-depth") != 2 for step in checkout):
        found.append(Finding(name, 0, "pytest checkout must set fetch-depth: 2"))
    select = [step for step in steps if step.get("name") == "Select this shard's test files"]
    if len(select) != 1:
        found.append(Finding(name, 0, "pytest must have exactly one selector step"))
    else:
        if select[0].get("id") != "select_tests":
            found.append(Finding(name, 0, "selector step must set id: select_tests"))
        script = str(select[0].get("run", ""))
        for marker in ("scripts/ci/pytest_impact.py", "--emit-shard", "${{ matrix.shard }}/4", "--out", "--meta", "grep -Eqv"):
            if marker not in script:
                found.append(Finding(name, 0, f"selector step is missing {marker!r}"))
    run = [step for step in steps if step.get("name") == "Run the shard"]
    if len(run) != 1:
        found.append(Finding(name, 0, "pytest must have exactly one shard runner step"))
    else:
        script = str(run[0].get("run", ""))
        if any(marker in script for marker in ("-k", "--ignore", "--deselect", "PYTEST_ADDOPTS")):
            found.append(Finding(name, 0, "shard runner weakens the pytest selection contract"))
        if script.count('-m "not gui_acceptance"') != 1:
            found.append(Finding(name, 0, "shard runner must use exactly one not gui_acceptance marker"))
        for marker in ("PLAN_MODE", "PLAN_TOTAL", "SHARD_INDEX", "PYTEST_SHARD_EMPTY", "PYTEST_SKIPPED", "expected_total=", "git ls-files -z"):
            if marker not in script:
                found.append(Finding(name, 0, f"shard runner is missing {marker!r}"))
    return found


def nightly_workflow_offenders(documents: dict[str, dict[str, Any]]) -> list[Finding]:
    """Validate the full suite and its single scheduled dispatcher."""

    name = "nightly-full.yml"
    document = documents.get(name)
    if document is None:
        return [Finding(name, 0, "nightly-full.yml is missing")]
    found: list[Finding] = []
    trigger = triggers(document)
    if trigger_names(document) != {"workflow_dispatch"}:
        found.append(Finding(name, 0, "full suite must only accept workflow_dispatch"))
    timer = "nightly-auto.yml"
    automatic = documents.get(timer, {})
    if trigger_names(automatic) != {"workflow_dispatch", "schedule"}:
        found.append(Finding(timer, 0, "nightly needs the daily schedule and manual dispatch"))
    if not isinstance(triggers(automatic), dict) or triggers(automatic).get("schedule") != [{"cron": "37 16 * * *"}]:
        found.append(Finding(timer, 0, "nightly schedule must run daily at 16:37 UTC"))
    if isinstance(trigger, dict) and any(
        isinstance(config, dict) and any(key in config for key in NIGHTLY_TRIGGER_FILTERS)
        for config in trigger.values()
    ):
        found.append(Finding(name, 0, "nightly workflow must not use trigger filters"))
    if concurrency_group(document.get("concurrency")) != "nightly-full-${{ github.ref }}":
        found.append(Finding(name, 0, "nightly concurrency group is not nightly-full-${{ github.ref }}"))
    concurrency = document.get("concurrency") or {}
    if not isinstance(concurrency, dict) or concurrency.get("cancel-in-progress") is not False:
        found.append(Finding(name, 0, "nightly concurrency must not cancel in-progress runs"))
    jobs = jobs_of(document)
    for job_name, job in jobs.items():
        if job_name.casefold() in {"gate", "contributing-rules"} or str(job.get("name", "")).strip().casefold() in {"gate", "contributing-rules"}:
            found.append(Finding(name, 0, f"nightly defines reserved job {job_name!r}"))
        if job_name in {"nightly-static", "nightly-pytest", "nightly-conformance", "nightly-summary"} and job.get("runs-on") != "ubuntu-latest":
            found.append(Finding(name, 0, f"job {job_name} must use the GitHub-hosted ubuntu-latest runner"))
        for index, step in enumerate(job.get("steps") or []):
            if isinstance(step, dict) and step.get("continue-on-error") not in {None, False, "false", "False", "FALSE"}:
                found.append(Finding(name, 0, f"job {job_name} step[{index}] declares continue-on-error"))
        if job.get("continue-on-error") not in {None, False, "false", "False", "FALSE"}:
            found.append(Finding(name, 0, f"job {job_name} declares continue-on-error"))
    pytest_job = jobs.get("nightly-pytest") or {}
    if "if" in pytest_job:
        found.append(Finding(name, 0, "nightly-pytest must not have a job-level if"))
    strategy = pytest_job.get("strategy") or {}
    if strategy.get("fail-fast") is not False or (strategy.get("matrix") or {}).get("shard") != [1, 2, 3, 4]:
        found.append(Finding(name, 0, "nightly-pytest must use four non-fail-fast shards"))
    steps = [step for step in pytest_job.get("steps") or [] if isinstance(step, dict)]
    for index, step in enumerate(steps):
        if "if" in step and not (step.get("if") == "always()" and "upload-artifact" in str(step.get("uses", ""))):
            found.append(Finding(name, 0, f"nightly-pytest step[{index}] has an unexpected if"))
    setup_node = [step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node@")]
    if len(setup_node) != 1 or (setup_node[0].get("with") or {}).get("node-version") != "24":
        found.append(Finding(name, 0, "nightly-pytest must install Node 24 exactly once"))
    pi_setup = [step for step in steps if step.get("name") == "Install the pinned Pi SDK"]
    pi_script = str(pi_setup[0].get("run", "")) if len(pi_setup) == 1 else ""
    pi_required = (
        "--ignore-scripts --no-audit --no-fund @earendil-works/pi-coding-agent@1.11.0",
        '$(pi --version)" = "1.11.0"',
        "--ignore-scripts --no-audit --no-fund @earendil-works/pi-coding-agent@0.99.0",
        'pi-minimum/bin/pi" --version)" = "0.99.0"',
        "MOBE_TEST_PI_MINIMUM_PREFIX=",
        "MOBE_REQUIRE_PI_SDK=1",
    )
    if len(pi_setup) != 1 or any(part not in pi_script for part in pi_required):
        found.append(Finding(name, 0, "nightly-pytest must install and require Pi SDK 1.11.0 and the 0.99.0 minimum"))
    upload = [step for step in steps if "upload-artifact" in str(step.get("uses", ""))]
    if len(upload) != 1 or upload[0].get("timeout-minutes") != 5:
        found.append(Finding(name, 0, "nightly JUnit upload must have a five-minute timeout"))
    select = [step for step in steps if step.get("name") == "Select this shard's test files"]
    select_script = str(select[0].get("run", "")) if len(select) == 1 else ""
    if len(select) != 1 or "scripts/ci/pytest_impact.py" not in select_script or '--emit-shard "${{ matrix.shard }}/4"' not in select_script:
        found.append(Finding(name, 0, "nightly-pytest must use the shared selector with four shards"))
    run = [step for step in steps if step.get("name") == "Run the shard"]
    run_script = str(run[0].get("run", "")) if len(run) == 1 else ""
    if len(run) != 1:
        found.append(Finding(name, 0, "nightly-pytest must have exactly one shard runner"))
    else:
        forbidden = ("-k", "--keyword", "--ignore", "--deselect")
        if any(marker in run_script for marker in forbidden) or "PYTEST_ADDOPTS" in (run[0].get("env") or {}):
            found.append(Finding(name, 0, "nightly shard runner weakens the full-suite pytest contract"))
        required = (
            'test "${PLAN_MODE}" = full',
            "PLAN_TOTAL",
            "SHARD_INDEX",
            'if test "${SHARD_COUNT}" -eq 0; then',
            "git ls-files -z -- 'tests/**/test_*.py' 'tests/test_*.py' 'tests/**/*_test.py' 'tests/*_test.py'",
            "tr -dc '\\0' | wc -c",
            "expected_shard_count=$(( (expected_total + 4 - SHARD_INDEX) / 4 ))",
        )
        for marker in required:
            if marker not in run_script:
                found.append(Finding(name, 0, f"nightly shard runner is missing {marker!r}"))
        if run_script.count('-m "not gui_acceptance"') != 1:
            found.append(Finding(name, 0, "nightly shard runner must use exactly one not gui_acceptance marker"))
    summary = jobs.get("nightly-summary") or {}
    if summary.get("if") != "always()" or set(as_list(summary.get("needs"))) != {"nightly-static", "nightly-pytest", "nightly-conformance"}:
        found.append(Finding(name, 0, "nightly-summary must always require static, pytest and conformance"))
    summary_run = str((summary.get("steps") or [{}])[0].get("run", ""))
    if any(marker not in summary_run for marker in ("STATIC=success", "PYTEST=success", "CONFORMANCE=success")):
        found.append(Finding(name, 0, "nightly-summary must require success from every job"))
    return found


def tree_documents() -> dict[str, dict[str, Any]]:
    return {path.name: load(path.read_text(encoding="utf-8")) for path in workflow_files()}


def gate_scope_offenders(documents: dict[str, dict[str, Any]]) -> list[Finding]:
    """Run rules 10–17 across all discovered workflows."""

    strict_files = STRICT_FILES
    found: list[Finding] = []
    for file_name, document in documents.items():
        found.extend(foreign_required_check_offenders(document, file_name))
        found.extend(owned_job_offenders(document, file_name))
        found.extend(concurrency_offenders(document, file_name))
        found.extend(job_permission_offenders(document, file_name))
        found.extend(signing_runner_offenders(document, file_name))
        found.extend(e2e_runner_offenders(document, file_name))
        found.extend(event_body_offenders(document, file_name))
    if PILOT_WAITS in documents and not pilot_waits_allowed(documents[PILOT_WAITS]):
        found.append(Finding(PILOT_WAITS, 0, "pilot wait publisher or verifier differs from the pinned workflow"))
    found.extend(required_trigger_offenders(documents))
    found.extend(cancel_policy_offenders(documents))
    if CONTRIBUTING_RULES_FILE in documents and CONTRIBUTING_RULES_FILE in strict_files:
        found.extend(live_body_offenders(documents[CONTRIBUTING_RULES_FILE], CONTRIBUTING_RULES_FILE))
        found.extend(hygiene_event_offenders(documents[CONTRIBUTING_RULES_FILE], CONTRIBUTING_RULES_FILE))
    if GATE_FILE in documents and GATE_FILE in strict_files:
        found.extend(selector_wiring_offenders(documents[GATE_FILE], GATE_FILE))
    found.extend(nightly_workflow_offenders(documents))
    return found
