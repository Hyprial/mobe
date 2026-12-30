"""Who may report a required check, and how ``contributing-rules`` reads the body it judges.

A-S3 (gate-scope critic, plan A): ``contributing-rules`` reads the pull request body
and ``created_at`` from the API when it runs. Read from the event payload, a
re-run of an old run would judge an old, compliant body and post a newer green
check over a body that has since been broken. The step script is executed here
with stand-ins for ``gh`` and ``uv`` to show that it reads the live object,
ignores an event file whose body differs, treats a null body as empty, and
fails closed when the API call or the check itself fails. Statically, the
hygiene steps reach the event only as ``github.event.pull_request.number``.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

import tests.support.ci_download.gate_scope_policy as scope
import tests.support.ci_download.github_gate_policy as policy

TREE = scope.tree_documents()
HYGIENE = policy.CONTRIBUTING_RULES_FILE
HYGIENE_TEXT = policy.contributing_rules_path().read_text(encoding="utf-8")
CHECK_STEP = "Require the Submitted-by identity line"
CREATED_AT = "2026-11-27T01:02:03Z"


def hygiene_tree(mutate) -> dict:
    tree = copy.deepcopy(TREE)
    mutate(tree[HYGIENE]["jobs"]["contributing-rules"], tree)
    assert tree != TREE, "the mutation did not apply"
    return tree


def check_step(job: dict) -> dict:
    return next(step for step in job["steps"] if step.get("name") == CHECK_STEP)


def test_the_owning_file_of_each_required_check_is_fixed():
    assert policy.REQUIRED_CHECK_OWNERS == {"gate": "gate.yml", "contributing-rules": "contributing-rules.yml"}
    assert policy.STRICT_FILES == {"gate.yml", "contributing-rules.yml"}
    assert policy.contributing_rules_path().is_file() and policy.gate_path().is_file()


def test_contributing_rules_is_the_workflow_and_check_required_by_dev():
    assert TREE[HYGIENE]["name"] == "contributing-rules"
    ruleset = policy.WORKFLOW_DIR.parent / "rulesets/dev.json"
    (checks,) = [
        rule["parameters"]["required_status_checks"]
        for rule in json.loads(ruleset.read_text())["rules"]
        if rule["type"] == "required_status_checks"
    ]
    assert checks == [
        {"context": "gate"},
        {"context": "no-new-blocking-waits", "integration_id": 15368},
        {"context": "contributing-rules"},
    ]


def test_only_production_and_the_exact_pilot_define_a_gate_job():
    for path in scope.workflow_files():
        document = scope.load(path.read_text(encoding="utf-8"))
        assert scope.foreign_required_check_offenders(document, path.name) == []


def test_a_second_workflow_defining_a_gate_job_is_reported():
    document = {"jobs": {"gate": {"runs-on": "windows-latest", "steps": []}}}
    found = scope.foreign_required_check_offenders(document, "windows-followup.yml")
    assert len(found) == 1 and found[0].file == "windows-followup.yml"


def test_a_second_workflow_naming_a_job_gate_is_also_reported():
    document = {"jobs": {"shadow": {"name": "gate", "runs-on": "windows-latest", "steps": []}}}
    found = scope.foreign_required_check_offenders(document, "windows-followup.yml")
    assert len(found) == 1 and found[0].file == "windows-followup.yml"


@pytest.mark.parametrize(
    "job_id,display_name,file_name,claimed",
    [
        ("gate", None, "extra.yml", "gate"),
        ("Gate", None, "extra.yml", "gate"),
        ("shadow", " GATE ", "extra.yml", "gate"),
        ("contributing-rules", None, "extra.yml", "contributing-rules"),
        ("shadow", "Contributing-Rules", "gate.yml", "contributing-rules"),
        ("gate", None, "contributing-rules.yml", "gate"),
    ],
)
def test_a_required_check_name_outside_its_owning_file_is_reported(job_id, display_name, file_name, claimed):
    job = {"runs-on": "ubuntu-latest", "steps": []}
    if display_name is not None:
        job["name"] = display_name
    found = scope.foreign_required_check_offenders({"jobs": {job_id: job}}, file_name)
    assert len(found) == 1 and f"reserved check name {claimed!r}" in found[0].message, found


def test_a_job_whose_name_only_contains_a_check_name_is_not_a_claim():
    jobs = {"gate-preview": {"name": "contributing-rules helper"}, "lint": {"name": "gatekeeper"}}
    assert scope.foreign_required_check_offenders({"jobs": jobs}, "extra.yml") == []


def test_two_jobs_folding_to_one_required_id_are_reported():
    document = copy.deepcopy(TREE[HYGIENE])
    document["jobs"]["Contributing-Rules"] = copy.deepcopy(document["jobs"]["contributing-rules"])
    found = scope.owned_job_offenders(document, HYGIENE)
    assert any("defines 2 jobs with id 'contributing-rules'" in item.message for item in found), found


def test_a_relaxed_job_or_step_in_the_hygiene_file_is_reported():
    assert policy.relaxed_gate_surfaces(HYGIENE_TEXT, HYGIENE) == []
    job_relaxed = yaml.safe_load(HYGIENE_TEXT)
    job_relaxed["jobs"]["contributing-rules"]["continue-on-error"] = True
    found = policy.relaxed_gate_surfaces(yaml.safe_dump(job_relaxed), HYGIENE)
    assert len(found) == 1 and "job contributing-rules is relaxed" in found[0].message
    step_relaxed = yaml.safe_load(HYGIENE_TEXT)
    check_step(step_relaxed["jobs"]["contributing-rules"]).update({"continue-on-error": True, "if": "always()"})
    assert len(policy.relaxed_gate_surfaces(yaml.safe_dump(step_relaxed), HYGIENE)) == 1


@pytest.mark.parametrize(
    "permissions",
    [{"contents": "read"}, {"pull-requests": "read"}, {"contents": "read", "pull-requests": "read"}],
)
def test_a_job_token_reading_contents_and_pull_requests_is_allowed(permissions):
    document = {"jobs": {"job": {"permissions": permissions}}}
    assert scope.job_permission_offenders(document, "wf.yml") == []


@pytest.mark.parametrize(
    "permissions",
    [
        {"pull-requests": "write"},
        {"contents": "write"},
        {"issues": "read"},
        {"contents": "read", "actions": "read"},
        {"contents": "none"},
        "read-all",
        "write-all",
    ],
)
def test_a_job_token_outside_the_whitelist_is_reported(permissions):
    document = {"jobs": {"job": {"permissions": permissions}}}
    assert scope.job_permission_offenders(document, "wf.yml")


def test_architecture_review_evaluate_can_publish_a_commit_status():
    name = "architecture-review.yml"
    job = TREE[name]["jobs"]["evaluate"]
    assert job["permissions"] == {"statuses": "write", "contents": "read", "pull-requests": "read"}
    assert scope.job_permission_offenders({"jobs": {"evaluate": job}}, name) == []


@pytest.mark.parametrize(
    "name,job,scope_name,level",
    [
        ("other.yml", "evaluate", "statuses", "write"),
        ("architecture-review.yml", "other", "statuses", "write"),
        ("architecture-review.yml", "evaluate", "contents", "write"),
        ("architecture-review.yml", "evaluate", "checks", "write"),
        ("architecture-review.yml", "evaluate", "actions", "read"),
        ("architecture-review.yml", "evaluate", "statuses", "read"),
    ],
)
def test_commit_status_exception_does_not_apply_to_other_grants(name, job, scope_name, level):
    document = {"jobs": {job: {"permissions": {scope_name: level}}}}
    found = scope.job_permission_offenders(document, name)
    assert len(found) == 1 and f"job {job} permissions grants {scope_name}: {level}" in found[0].message, found


def test_the_actor_turn_audit_may_read_statuses_and_actions():
    job = TREE["gate.yml"]["jobs"]["actor-turn-audit"]
    assert job["permissions"] == {"contents": "read", "actions": "read", "pull-requests": "read", "statuses": "read"}
    assert "permissions" not in TREE["gate.yml"] or set(TREE["gate.yml"]["permissions"]) <= scope.JOB_TOKEN_SCOPES
    assert scope.job_permission_offenders({"jobs": {"actor-turn-audit": job}}, "gate.yml") == []


@pytest.mark.parametrize(
    "name,job,scope_name,level",
    [
        ("gate.yml", "static", "statuses", "read"),
        ("gate.yml", "pytest", "actions", "read"),
        ("other.yml", "actor-turn-audit", "statuses", "read"),
        ("other.yml", "actor-turn-audit", "actions", "read"),
        ("gate.yml", "actor-turn-audit", "checks", "read"),
        ("gate.yml", "actor-turn-audit", "deployments", "read"),
        ("gate.yml", "actor-turn-audit", "contents", "write"),
        ("gate.yml", "actor-turn-audit", "statuses", "write"),
        ("gate.yml", "actor-turn-audit", "actions", "write"),
    ],
)
def test_actor_turn_audit_exception_does_not_apply_to_other_grants(name, job, scope_name, level):
    document = {"jobs": {job: {"permissions": {scope_name: level}}}}
    found = scope.job_permission_offenders(document, name)
    assert len(found) == 1 and f"job {job} permissions grants {scope_name}: {level}" in found[0].message, found


def test_stale_issue_writer_can_use_the_minimum_token_on_dev():
    document = TREE["stale-issues.yml"]
    assert document["permissions"] == {"contents": "read"}
    assert document["jobs"]["stale-issues"]["permissions"] == {"contents": "read", "issues": "write"}
    assert scope.job_permission_offenders(document, "stale-issues.yml") == []


@pytest.mark.parametrize(
    "name, mutate",
    [
        ("other.yml", lambda _doc, _job: None),
        ("stale-issues.yml", lambda doc, job: doc.update(jobs={"other": job})),
        ("stale-issues.yml", lambda doc, _job: scope.triggers(doc).update(pull_request=None)),
        ("stale-issues.yml", lambda doc, _job: scope.triggers(doc).pop("schedule")),
        ("stale-issues.yml", lambda doc, _job: doc.update(on=scope.triggers(doc))),
        ("stale-issues.yml", lambda doc, _job: doc["permissions"].update(issues="write")),
        ("stale-issues.yml", lambda doc, _job: doc.update(env={"NODE_OPTIONS": "--require ./other.js"})),
        ("stale-issues.yml", lambda _doc, job: job.update({"if": "github.ref == 'refs/heads/dev'"})),
        ("stale-issues.yml", lambda _doc, job: job.update({"if": job["if"].replace("Hyprial/mobe", "example/mobe")})),
        ("stale-issues.yml", lambda _doc, job: job.update({"if": job["if"].replace("/dev", "/main")})),
        ("stale-issues.yml", lambda _doc, job: job.update({"runs-on": "self-hosted"})),
        ("stale-issues.yml", lambda _doc, job: job["permissions"].update(issues="read")),
        ("stale-issues.yml", lambda _doc, job: job["permissions"].update({"pull-requests": "read"})),
        ("stale-issues.yml", lambda _doc, job: job["steps"].append({"run": "true"})),
        ("stale-issues.yml", lambda _doc, job: job["steps"][0].update(run="true")),
        ("stale-issues.yml", lambda _doc, job: job["steps"].append({"uses": "actions/checkout@" + "a" * 40})),
        ("stale-issues.yml", lambda _doc, job: job["steps"][0].update(uses="actions/stale@v11")),
        ("stale-issues.yml", lambda _doc, job: job["steps"][0].update(uses="actions/stale@" + "a" * 40)),
        ("stale-issues.yml", lambda _doc, job: job["steps"][0]["with"].update({"repo-token": "${{ secrets.TOKEN }}"})),
        ("stale-issues.yml", lambda _doc, job: job["steps"][0]["with"].update({"days-before-pr-close": 1})),
    ],
)
def test_stale_issue_writer_rejects_wider_workflow_shapes(name, mutate):
    document = copy.deepcopy(TREE["stale-issues.yml"])
    mutate(document, document["jobs"]["stale-issues"])
    findings = scope.job_permission_offenders(document, name)
    assert any("permissions grants issues:" in finding.message for finding in findings), findings


@pytest.mark.parametrize("field, value", [("default", False), ("default", 1), ("type", "string")])
def test_stale_issue_writer_requires_boolean_dry_run_by_default(field, value):
    name = "stale-issues.yml"
    document = copy.deepcopy(TREE[name])
    scope.triggers(document)["workflow_dispatch"]["inputs"]["dry-run"][field] = value
    found = scope.job_permission_offenders(document, name)
    assert len(found) == 1 and "permissions grants issues: write" in found[0].message, found


@pytest.mark.parametrize(
    "key, value",
    [
        ("days-before-issue-stale", 4),
        ("days-before-issue-close", 1),
        ("exempt-issue-labels", "keep-open"),
        ("close-issue-reason", "completed"),
        ("remove-stale-when-updated", False),
        ("remove-pr-stale-when-updated", True),
        ("operations-per-run", 101),
        ("debug-only", False),
        ("stale-issue-message", "${{ secrets.TOKEN }}"),
        ("unknown-input", "unused"),
    ],
)
def test_stale_issue_writer_requires_the_approved_action_inputs(key, value):
    name = "stale-issues.yml"
    document = copy.deepcopy(TREE[name])
    inputs = document["jobs"]["stale-issues"]["steps"][0]["with"]
    inputs[key] = value
    found = scope.job_permission_offenders(document, name)
    assert len(found) == 1 and "permissions grants issues: write" in found[0].message, found
    del inputs[key]
    if key != "unknown-input":
        found = scope.job_permission_offenders(document, name)
        assert len(found) == 1 and "permissions grants issues: write" in found[0].message, found


def test_every_job_token_in_the_tree_is_on_the_whitelist():
    for name, document in TREE.items():
        assert scope.job_permission_offenders(document, name) == []
    assert TREE[HYGIENE]["jobs"]["contributing-rules"]["permissions"] == {
        "contents": "read", "pull-requests": "read", "issues": "read",
    }


@pytest.mark.parametrize("name,job,level", [
    ("other.yml", "contributing-rules", "read"), (HYGIENE, "other", "read"), (HYGIENE, "contributing-rules", "write"),
])
def test_issue_lookup_permission_is_specific_to_pr_hygiene(name, job, level):
    document = {"jobs": {job: {"permissions": {"issues": level}}}}
    assert scope.job_permission_offenders(document, name)


def test_a_s3_no_workflow_reads_the_body_from_the_event_and_hygiene_reads_it_live():
    for name, document in TREE.items():
        assert scope.event_body_offenders(document, name) == []
    assert scope.live_body_offenders(TREE[HYGIENE], HYGIENE) == []
    step = check_step(TREE[HYGIENE]["jobs"]["contributing-rules"])
    assert step["env"]["GH_TOKEN"] == scope.RUN_TOKEN
    assert "PR_BODY" not in step["env"] and "PR_CREATED_AT" not in step["env"]


SECRET_FINDING = "references a secret"


def test_the_event_body_scan_reads_values_not_comments():
    text = "# never read github.event.pull_request.body here\non: pull_request\njobs: {}\n"
    assert scope.event_body_offenders(policy.load(text), "wf.yml") == []


@pytest.mark.parametrize(
    "case_id,mutate",
    [
        ("KP256-dot-in-run", lambda job, _t: job["steps"].append({"run": "echo ${{ secrets.DEPLOY_KEY }}"})),
        ("KP256-bracket-in-run", lambda job, _t: job["steps"].append({"run": "echo ${{ secrets['DEPLOY_KEY'] }}"})),
        (
            "KP256-format-bracket-in-run",
            lambda job, _t: job["steps"].append({"run": "echo ${{ secrets[format('{0}_KEY', matrix.target)] }}"}),
        ),
        ("KP256-whole-object-in-run", lambda job, _t: job["steps"].append({"run": "echo ${{ toJSON(secrets) }}"})),
        ("KP256-dot-in-step-env", lambda job, _t: check_step(job)["env"].update(TOKEN="${{ secrets.DEPLOY_KEY }}")),
        ("KP256-dot-in-job-env", lambda job, _t: job.update(env={"DEPLOY_TOKEN": "${{ secrets.DEPLOY_KEY }}"})),
        (
            "KP256-bracket-in-step-env",
            lambda job, _t: check_step(job)["env"].update(TOKEN="${{ secrets['DEPLOY_KEY'] }}"),
        ),
        (
            "KP256-whole-object-in-step-env",
            lambda job, _t: check_step(job)["env"].update(ALL="${{ toJSON(secrets) }}"),
        ),
    ],
)
def test_every_spelling_of_a_secret_in_the_hygiene_file_is_reported(case_id, mutate):
    """``secrets.NAME`` is one spelling; bracket, ``format`` and ``toJSON`` read the same values."""

    tree = hygiene_tree(mutate)
    messages = [item.message for item in scope.live_body_offenders(tree[HYGIENE], HYGIENE)]
    assert any(SECRET_FINDING in message for message in messages), (case_id, messages)


@pytest.mark.parametrize(
    "case_id,mutate",
    [
        ("word-run", lambda job, _t: job["steps"].append({"run": "echo nosecrets_here"})),
        ("suffix-run", lambda job, _t: job["steps"].append({"run": "echo secretsauce"})),
        ("underscore-run", lambda job, _t: job["steps"].append({"run": "echo my_secrets"})),
        ("word-env", lambda job, _t: check_step(job)["env"].update(X="nosecrets_here")),
        ("suffix-env", lambda job, _t: check_step(job)["env"].update(X="secretsauce")),
    ],
)
def test_a_longer_word_that_contains_secrets_is_not_a_secret_reference(case_id, mutate):
    """The check is a whole-word match: a word that merely contains ``secrets`` reads no secret."""

    tree = hygiene_tree(mutate)
    assert scope.live_body_offenders(tree[HYGIENE], HYGIENE) == [], case_id


@pytest.mark.parametrize(
    "case_id,mutate,fragment",
    [
        ("AS3-event-body-env", lambda job, _t: check_step(job)["env"].update(PR_BODY="${{ github.event.pull_request.body }}"), "event payload"),
        ("AS3-event-body-brackets", lambda job, _t: check_step(job)["env"].update(B="${{ github.event['pull_request']['body'] }}"), "event payload"),
        ("AS3-event-object-json", lambda job, _t: check_step(job)["env"].update(E="${{ toJSON(github.event.pull_request) }}"), "event payload"),
        ("AS3-gate-reads-event-body", lambda _job, t: t["gate.yml"]["jobs"]["static"]["steps"][-1].update(env={"B": "${{ github.event.pull_request.body }}"}), "gate.yml:0: reads the pull request body"),
        ("AS3-secret-token", lambda job, _t: check_step(job)["env"].update(GH_TOKEN="${{ secrets.GITHUB_TOKEN }}"), "references a secret"),
        ("AS3-no-api-read", lambda job, _t: check_step(job).update(run="set -euo pipefail\nprintf '' > b\nuv run python scripts/ci/check_pr_hygiene.py submitted-by --body-file b"), "not exactly one"),
        ("AS3-pull-requests-write", lambda job, _t: job["permissions"].update({"pull-requests": "write"}), "only contents and pull-requests may be read"),
        ("AS3-no-pull-requests-scope", lambda job, _t: job["permissions"].pop("pull-requests"), "must read contents and pull-requests"),
        ("no-issue-lookup", lambda job, _t: job["permissions"].pop("issues"), "issues"),
        ("S2-gate-reads-body-via-github-brackets", lambda _job, t: t["gate.yml"]["jobs"]["static"]["steps"][-1].update(env={"B": "${{ github['event']['pull_request']['body'] }}"}), "gate.yml:0: reads the pull request body"),
        ("S2-gate-dumps-github-context", lambda _job, t: t["gate.yml"]["jobs"]["static"]["steps"][-1].update(env={"B": "${{ toJSON(github) }}"}), "gate.yml:0: reads the pull request body"),
    ],
)
def test_a_s3_mutations_are_reported(case_id, mutate, fragment):
    messages = [str(item) for item in scope.gate_scope_offenders(hygiene_tree(mutate))]
    assert any(fragment in message for message in messages), (case_id, messages)


WHITELIST = "reaches the event outside github.event.pull_request.number"


@pytest.mark.parametrize(
    "case_id,value",
    [
        ("S2-github-brackets", "${{ github['event']['pull_request']['body'] }}"),
        ("S2-tojson-github", "${{ toJSON(github) }}"),
        ("S2-join-wildcard", "${{ join(github.event.*.body, '') }}"),
        ("S2-changes-body-from", "${{ github.event.changes.body.from }}"),
        ("S2-changes-title", "${{ github.event.changes.title }}"),
        ("S2-guard-in-step", scope.HYGIENE_IF),
        ("S2-name-in-step", scope.HYGIENE_NAME),
        ("S2-event-path-context", "${{ github.event_path }}"),
        ("S2-event-upper-case", "${{ GITHUB.EVENT.PULL_REQUEST.BODY }}"),
        ("S2-number-then-more", "${{ github.event.pull_request.number }}${{ github.event.pull_request.title }}"),
    ],
)
def test_s2_the_hygiene_steps_reach_the_event_only_as_the_pull_request_number(case_id, value):
    tree = hygiene_tree(lambda job, _t: check_step(job)["env"].update(X=value))
    messages = [str(item) for item in scope.hygiene_event_offenders(tree[HYGIENE], HYGIENE)]
    assert messages and all(WHITELIST in message for message in messages), (case_id, messages)
    assert any(WHITELIST in str(item) for item in scope.gate_scope_offenders(tree)), case_id


def test_s2_the_hygiene_script_may_not_read_the_event_file():
    def mutate(job, _t):
        step = check_step(job)
        step["run"] = step["run"].replace(
            'jq -j \'.body // ""\' "${RUNNER_TEMP}/pr.json"', 'jq -j \'.pull_request.body // ""\' "${GITHUB_EVENT_PATH}"'
        )

    tree = hygiene_tree(mutate)
    messages = [str(item) for item in scope.hygiene_event_offenders(tree[HYGIENE], HYGIENE)]
    assert any("'GITHUB_EVENT_PATH'" in message for message in messages), messages


def test_s2_only_job_scheduling_and_naming_read_the_edit_metadata():
    assert scope.hygiene_event_offenders(TREE[HYGIENE], HYGIENE) == []
    steps = TREE[HYGIENE]["jobs"]["contributing-rules"]["steps"]
    production = [{key: value for key, value in step.items() if key != "if"}
                  for step in steps if step.get("if") == scope.PRODUCTION_HYGIENE_IF]
    references = [text for text in scope.strings_of(production) if "github.event" in text]
    assert references and all("github.event.pull_request.number" in text for text in references)


def run_check_step(
    tmp_path: Path,
    gh_stdout: str,
    gh_exit: int = 0,
    *,
    uv_exit: int = 0,
    extra_env: dict[str, str] | None = None,
    script: str | None = None,
) -> tuple[subprocess.CompletedProcess, Path]:
    """Run the real step script (or ``script``) with ``gh`` and ``uv`` replaced by recorders."""

    bash, jq = shutil.which("bash"), shutil.which("jq")
    if bash is None or jq is None:
        pytest.fail("bash and jq are required to run the contributing-rules step (both are on GitHub's ubuntu image)")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (tmp_path / "gh.json").write_text(gh_stdout, encoding="utf-8")
    (stubs / "gh").write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/gh.args"\ncat "{tmp_path}/gh.json"\nexit {gh_exit}\n'
    )
    (stubs / "uv").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/uv.args"\nexit {uv_exit}\n')
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    temp = tmp_path / "runner-temp"
    temp.mkdir()
    env = {
        "PATH": os.pathsep.join([str(stubs), str(Path(jq).parent), "/usr/bin", "/bin"]),
        "GITHUB_REPOSITORY": "example/repo",
        "PR_NUMBER": "7",
        "RUNNER_TEMP": str(temp),
        "PYTHON_VERSION": "3.12",
        "GH_TOKEN": "token-stand-in",
        **(extra_env or {}),
    }
    if script is None:
        script = check_step(TREE[HYGIENE]["jobs"]["contributing-rules"])["run"]
    proc = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail"],
        input=script, text=True, capture_output=True, env=env, cwd=tmp_path, check=False,
    )
    return proc, temp


def test_a_s3_the_step_reads_the_live_pull_request_and_passes_its_body(tmp_path):
    body = "Submitted-by: someone\n\nline two\n"
    proc, temp = run_check_step(tmp_path, json.dumps({"body": body, "created_at": CREATED_AT}))
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "gh.args").read_text().split("\n")[:2] == ["api", "repos/example/repo/pulls/7"]
    assert (temp / "pr-body.txt").read_bytes() == body.encode()
    uv_args = (tmp_path / "uv.args").read_text().splitlines()
    assert uv_args[uv_args.index("--created-at") + 1] == CREATED_AT
    assert uv_args[uv_args.index("--pr-number") + 1] == "7"
    assert "submitted-by" in uv_args


def test_s2_an_event_file_with_another_body_is_ignored(tmp_path):
    live = "Submitted-by: agent:live\n"
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"body": "Submitted-by: agent:stale\n", "number": 7}}), encoding="utf-8")
    proc, temp = run_check_step(
        tmp_path, json.dumps({"body": live, "created_at": CREATED_AT}), extra_env={"GITHUB_EVENT_PATH": str(event)}
    )
    assert proc.returncode == 0, proc.stderr
    assert (temp / "pr-body.txt").read_bytes() == live.encode()


def check_failure_fails_the_step(tmp_path: Path, script: str | None = None) -> bool:
    proc, _temp = run_check_step(
        tmp_path, json.dumps({"body": "x", "created_at": CREATED_AT}), uv_exit=1, script=script
    )
    assert (tmp_path / "uv.args").is_file()
    return proc.returncode != 0


def test_s3_a_failing_check_fails_the_step(tmp_path):
    assert check_failure_fails_the_step(tmp_path)


def test_s3_a_swallowed_check_exit_code_is_caught(tmp_path):
    script = check_step(TREE[HYGIENE]["jobs"]["contributing-rules"])["run"]
    swallowed = script.rstrip("\n") + " || true\n"
    assert swallowed != script
    assert not check_failure_fails_the_step(tmp_path, swallowed)


def test_a_s3_a_null_body_is_judged_as_empty(tmp_path):
    proc, temp = run_check_step(tmp_path, '{"body": null, "created_at": "%s"}' % CREATED_AT)
    assert proc.returncode == 0, proc.stderr
    assert (temp / "pr-body.txt").read_bytes() == b""
    assert (tmp_path / "uv.args").is_file()


@pytest.mark.parametrize(
    "case_id,stdout,exit_code",
    [
        ("api-error", '{"message": "Bad credentials"}', 1),
        ("not-json", "<html>502</html>", 0),
        ("no-created-at", '{"body": "Submitted-by: x"}', 0),
    ],
)
def test_a_s3_the_step_fails_closed_without_a_live_pull_request(tmp_path, case_id, stdout, exit_code):
    proc, _temp = run_check_step(tmp_path, stdout, exit_code)
    assert proc.returncode != 0, case_id
    assert not (tmp_path / "uv.args").exists(), case_id


@pytest.mark.parametrize("environment", ["pypi", {"name": "pypi", "url": "https://pypi.org/project/mobe/"}])
def test_the_pypi_publish_job_may_mint_an_oidc_token_inside_the_pypi_environment(environment):
    job = {"environment": environment, "permissions": {"contents": "read", "id-token": "write"}}
    document = {"jobs": {"publish": job}}
    assert scope.job_permission_offenders(document, "pypi-publish.yml") == []


@pytest.mark.parametrize(
    ("name", "job_name", "environment"),
    [
        ("pypi-publish.yml", "publish", None),
        ("pypi-publish.yml", "publish", "staging"),
        ("pypi-publish.yml", "build", "pypi"),
        ("gate.yml", "publish", "pypi"),
    ],
)
def test_an_oidc_token_outside_the_pypi_publish_job_and_environment_is_reported(name, job_name, environment):
    job = {"permissions": {"contents": "read", "id-token": "write"}}
    if environment is not None:
        job["environment"] = environment
    assert scope.job_permission_offenders({"jobs": {job_name: job}}, name)


def test_the_pypi_publish_job_gets_no_other_write_scope():
    job = {"environment": "pypi", "permissions": {"contents": "write", "id-token": "write"}}
    assert scope.job_permission_offenders({"jobs": {"publish": job}}, "pypi-publish.yml")


def test_release_dispatch_grant_requires_manual_dev_publication():
    job = {"if": "github.ref == 'refs/heads/dev' && !inputs.dry_run", "permissions": {"actions": "write"}}
    document = {"on": {"workflow_dispatch": {}}, "jobs": {"dispatch": job}}
    assert not scope.job_permission_offenders(document, "release-tag.yml")
    assert scope.job_permission_offenders(document, "gate.yml")
    document["on"]["push"] = {}
    assert scope.job_permission_offenders(document, "release-tag.yml")
    del document["on"]["push"]
    job["if"] = "github.ref == 'refs/heads/dev'"
    assert scope.job_permission_offenders(document, "release-tag.yml")


def test_tag_job_may_read_actions_only_for_manual_dev_publication():
    job = {"if": "github.ref == 'refs/heads/dev' && !inputs.dry_run", "permissions": {"actions": "read"}}
    document = {"on": {"workflow_dispatch": {}}, "jobs": {"tags": job}}
    assert not scope.job_permission_offenders(document, "release-tag.yml")
    job["permissions"]["actions"] = "write"
    assert scope.job_permission_offenders(document, "release-tag.yml")
    job["permissions"]["actions"] = "read"
    job["if"] = "github.ref == 'refs/heads/dev'"
    assert scope.job_permission_offenders(document, "release-tag.yml")


INTERNAL_PUBLISH = "internal-publish.yml"
INTERNAL_IF = "github.ref == 'refs/heads/dev'"
INTERNAL_JOB_PERMISSIONS = {"contents": "read", "actions": "write"}


def internal_publish_document(**overrides) -> dict:
    """The manual internal wheel publication, as it is since 2026-12-21."""

    job = {
        "if": INTERNAL_IF,
        "permissions": dict(INTERNAL_JOB_PERMISSIONS),
        "runs-on": "ubuntu-24.04",
        "steps": [{"run": "uv run --no-project python scripts/ci/internal_publish.py"}],
        **overrides.pop("job", {}),
    }
    return {
        "on": {"workflow_dispatch": None},
        "permissions": {"contents": "read"},
        "jobs": {"publish": job},
        **overrides,
    }


def test_the_manual_internal_publication_may_dispatch():
    """A registered dispatcher may hold actions: write in its exact shape.

    Owner 2026-12-07 (KP-256 step 2); its schedule moved to track-release.yml
    on 2026-12-21. The job dispatches wheel-release for the
    internal track only and holds no secret; wheel-release's own publish job
    and its gates still write R2 and the Release.

    The job's permissions are contents: read and actions: write. A job-level
    block replaces the workflow default, so the job names contents: read again
    for its own checkout, and actions: write already includes actions: read: a
    scope carries one level, so the two cannot both be spelled out.
    """

    assert scope.job_permission_offenders(internal_publish_document(), INTERNAL_PUBLISH) == []


@pytest.mark.parametrize(
    "case_id,mutate",
    [
        ("other-file", lambda document: None),
        ("other-job", lambda document: document["jobs"].update({"other": document["jobs"].pop("publish")})),
        ("extra-push-trigger", lambda document: document["on"].update(push={})),
        ("extra-workflow-run-trigger", lambda document: document["on"].update(workflow_run={})),
        ("schedule-added", lambda document: document["on"].update(schedule=[{"cron": "50 15 * * *"}])),
        ("if-padded", lambda document: document["jobs"]["publish"].update({"if": INTERNAL_IF + " "})),
        ("if-prefixed-space", lambda document: document["jobs"]["publish"].update({"if": " " + INTERNAL_IF})),
        ("if-appended", lambda document: document["jobs"]["publish"].update({"if": INTERNAL_IF + " && true"})),
        ("if-dropped", lambda document: document["jobs"]["publish"].pop("if")),
        ("if-parens", lambda document: document["jobs"]["publish"].update({"if": f"({INTERNAL_IF})"})),
        ("reads-a-secret", lambda document: document["jobs"]["publish"]["steps"].append(
            {"run": "echo ${{ secrets.R2_SECRET_ACCESS_KEY }}"})),
        ("secret-in-env", lambda document: document["jobs"]["publish"].update(
            env={"GH_TOKEN": "${{ secrets.GH_PAT }}"})),
        ("secret-by-bracket", lambda document: document["jobs"]["publish"]["steps"].append(
            {"run": "echo ${{ secrets['R2_SECRET_ACCESS_KEY'] }}"})),
        ("secret-by-computed-bracket", lambda document: document["jobs"]["publish"]["steps"].append(
            {"run": "echo ${{ secrets[format('{0}_ACCESS_KEY', matrix.name)] }}"})),
        ("secret-whole-object", lambda document: document["jobs"]["publish"]["steps"].append(
            {"run": "echo ${{ toJSON(secrets) }}"})),
        ("top-permissions-widened", lambda document: document["permissions"].update({"contents": "write"})),
        ("top-permissions-missing", lambda document: document.pop("permissions")),
        ("top-permissions-read-all", lambda document: document.update({"permissions": "read-all"})),
        ("top-permissions-none", lambda document: document.update({"permissions": "none"})),
        ("job-adds-contents-write", lambda document: document["jobs"]["publish"]["permissions"].update({"contents": "write"})),
    ],
)
def test_the_internal_publication_exception_holds_only_for_its_exact_shape(case_id, mutate):
    """Every other shape of the same file is reported, as before the exception."""

    document = internal_publish_document()
    name = "other.yml" if case_id == "other-file" else INTERNAL_PUBLISH
    mutate(document)
    assert document != internal_publish_document() or case_id == "other-file", case_id
    found = scope.job_permission_offenders(document, name)
    assert found, case_id
    assert all("only contents and pull-requests may be read" in item.message for item in found), case_id


@pytest.mark.parametrize("scope_name,level", [
    ("actions", "read"), ("actions", "none"), ("contents", "write"), ("contents", "none"),
    ("id-token", "write"), ("packages", "write"), ("statuses", "write"), ("pull-requests", "write"),
])
def test_the_internal_publication_exception_grants_no_other_scope(scope_name, level):
    """Only contents: read and actions: write pass; any other grant is reported."""

    document = internal_publish_document()
    document["jobs"]["publish"]["permissions"] = {"contents": "read", scope_name: level}
    found = scope.job_permission_offenders(document, INTERNAL_PUBLISH)
    assert len(found) == 1 and f"grants {scope_name}: {level}" in found[0].message, (scope_name, level, found)


def test_the_manual_publication_rules_are_untouched_by_the_internal_exception():
    """The six earlier grants still require a workflow_dispatch-only workflow."""

    job = {"if": "github.ref == 'refs/heads/dev' && !inputs.dry_run", "permissions": {"actions": "write"}}
    document = {"on": {"schedule": [{"cron": "50 15 * * *"}], "workflow_dispatch": None},
                "permissions": {"contents": "read"}, "jobs": {"dispatch": job}}
    assert scope.job_permission_offenders(document, "release-tag.yml")
    assert scope.job_permission_offenders(document, "wheel-release.yml")
    read_only = {"on": {"schedule": [{"cron": "50 15 * * *"}], "workflow_dispatch": None},
                 "permissions": {"contents": "read"}, "jobs": {"admit": {**job, "permissions": {"actions": "read"}}}}
    assert scope.job_permission_offenders(read_only, "wheel-release.yml")
    fixed = {"on": {"workflow_dispatch": None}, "jobs": {"dispatch": job}}
    assert scope.job_permission_offenders(fixed, "release-tag.yml") == []
    del job["permissions"]["actions"]
    job["permissions"]["actions"] = "read"
    assert scope.job_permission_offenders(fixed, "release-tag.yml")


def test_raw_pilot_triggers_and_local_actions_are_isolated():
    allowed = {scope.PILOT_GATE, scope.PILOT_WAITS, HYGIENE}
    extra_filters = {
        "magpie-accounts.yml": [".github/workflows/magpie-accounts.yml", "src/mobe/core/edge/adapters/provider/magpie/**",
                                "src/mobe/core/edge/api/request_catalog/provider_accounts/**",
                                "scripts/verify/check_magpie_create_only.py"],
        "transport-crate.yml": ["crates/**", ".github/workflows/transport-crate.yml"],
    }
    read_only_extra = set()
    for name, document in TREE.items():
        on = scope.triggers(document)
        assert isinstance(on, (dict, str, list)), name
        for event in {"merge_group", "push", "pull_request", "pull_request_target", "workflow_run"} & scope.trigger_names(document):
            config = on.get(event) if isinstance(on, dict) else None
            config = config or {}
            branches = config.get("branches") or ["*"]
            if event == "workflow_run":
                for pilot in ("mq-pilot-r2-gate", "mq-pilot-r2-waits", "contributing-rules"):
                    assert not any(fnmatchcase(pilot, pattern) for pattern in config.get("workflows", [])), name
                continue
            refs = [scope.PILOT_BRANCH]
            if event == "push":
                refs += ["mq-pilot-r2-realcode", f"gh-readonly-queue/{scope.PILOT_BRANCH}/pr-1-abc"]
            matched = any(fnmatchcase(ref, pattern) for ref in refs for pattern in branches)
            if matched and name not in allowed:
                assert event == "pull_request" and name in extra_filters, (name, event)
                assert config.get("paths") == extra_filters[name]
                assert document["permissions"] == {"contents": "read"}
                assert all("permissions" not in job and "environment" not in job for job in document["jobs"].values())
                read_only_extra.add(name)
        if name in allowed | read_only_extra:
            for job in document["jobs"].values():
                assert "environment" not in job and "uses" not in job
                assert all(not step.get("uses", "").startswith("./") for step in job.get("steps", []))
    assert read_only_extra == set(extra_filters)


@pytest.mark.parametrize("event, config", [
    ("push", {"branches": ["mq-pilot-r2"]}),
    ("pull_request", {"branches": ["*"]}),
    ("merge_group", {"types": ["checks_requested"], "branches": ["dev", "mq-pilot-r2"]}),
    ("merge_group", {"types": ["destroyed"], "branches": ["mq-pilot-r2"]}),
])
def test_pilot_required_check_exceptions_reject_widened_triggers(event, config):
    gate = copy.deepcopy(TREE[scope.PILOT_GATE])
    waits = copy.deepcopy(TREE[scope.PILOT_WAITS])
    for document in (gate, waits):
        scope.triggers(document)[event] = config
    assert scope.foreign_required_check_offenders(gate, scope.PILOT_GATE)
    assert scope.job_permission_offenders(waits, scope.PILOT_WAITS)


def test_pilot_wait_publisher_cannot_check_out_or_run_candidate_data():
    waits = copy.deepcopy(TREE[scope.PILOT_WAITS])
    waits["jobs"]["publish"]["steps"].insert(0, {"uses": "actions/checkout@" + "a" * 40})
    assert scope.job_permission_offenders(waits, scope.PILOT_WAITS)
    waits = copy.deepcopy(TREE[scope.PILOT_WAITS])
    waits["jobs"]["publish"]["steps"][0]["run"] += "git checkout HEAD\n"
    assert scope.job_permission_offenders(waits, scope.PILOT_WAITS)
