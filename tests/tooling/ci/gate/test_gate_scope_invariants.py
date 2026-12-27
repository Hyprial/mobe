"""The seven gate-scope invariants (owner ruling 2026-11-27, plan A; invariant 7 owner 2026-12-09), each with mutations that go red.

``gate`` (``gate.yml``) and ``contributing-rules`` (``contributing-rules.yml``) run on
PRs into dev, main and intg/057-delivery. Every test asserts the property on the real
tree and then applies mutations to a deep copy of the loaded tree; each
mutation must be reported by the reader named for it, recognised by a message
fragment, so a mutation caught only by an unrelated rule does not count.

1. edited cannot turn a red gate green, nor wash out a green one.
2. edited cannot cancel the full run in progress.
3. A required check can never be left pending for ever.
4. Pure-documentation detection is the second step's work. Until it exists,
   every change runs the full suite. The guard here: the shards take every
   tracked test file, the pytest job and its steps carry no condition, and
   the "Run the shard" command deselects nothing (no ``-k``, ``--ignore``,
   ``--deselect`` or ``PYTEST_ADDOPTS``; ``-m`` is only
   ``"not gui_acceptance"``).
5. The full-suite backstop (revised 2026-12-08, owner: dev pushes no longer
   cancel). A push to dev or main is never interrupted once running; only a
   newer push to a pull request cancels the older pull-request run. GitHub
   keeps at most one pending run per group and replaces it with the newest,
   so on dev a running gate always finishes and the newest dev head runs
   next; intermediate heads queued in between are skipped, never cut off
   half way. The concurrency group is unchanged and no job carries a
   concurrency block, so what cancels what is decided by
   ``cancel-in-progress`` alone. What is kept: the push backstop exists for
   dev and main, a pull request and a push never share a group, a dev push
   never cancels a main push, nightly-full is an independent full run, and
   pytest is not conditioned on the event.
6. The gate tells an intended skip from a failure or a cancel: only
   success/success passes (truth table in ``test_gate_summary_truth_table``);
   here, the gate's one step cannot be skipped or run under another shell.
7. Pull request CI runs for pull requests into dev, main and intg/057-delivery
   (#3153). ``gate.yml`` and ``contributing-rules.yml`` name exactly those three
   bases in ``on.pull_request.branches``; no negated pattern, no wildcard, no
   ``branches-ignore``, and the two files never disagree. The decision and the
   rule it replaces are recorded in ``gate_scope_policy``.
"""

from __future__ import annotations

import copy
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import tests.support.ci_download.gate_scope_policy as scope
import tests.support.ci_download.github_gate_policy as policy

ROOT = Path(__file__).resolve().parents[4]
TREE = scope.tree_documents()
GATE = policy.GATE_FILE
HYGIENE = policy.CONTRIBUTING_RULES_FILE
SELECT_STEP = "Select this shard's test files"
RUN_STEP = "Run the shard"
ONLY_MARKER = '"not gui_acceptance"'
DESELECTING = re.compile(r"(?:^|\s)(-k\S*|--keyword\S*|--ignore\S*|--deselect\S*)")
MARKER = re.compile(r"(?:^|\s)(?:-m|--markexpr)(?:=|\s+)?(\"[^\"]*\"|'[^']*'|\S+)")
SHARDS = 4

Mutator = Callable[[dict[str, dict[str, Any]]], None]


def on(document: dict[str, Any]) -> dict[str, Any]:
    return document["on"] if "on" in document else document[True]


def hygiene_job(tree: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return tree[HYGIENE]["jobs"]["contributing-rules"]


def gate_job(tree: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return tree[GATE]["jobs"]["gate"]


def full_suite_offenders(document: dict[str, Any]) -> list[str]:
    """Anything in ``gate.yml`` that would let a change run less than the full suite."""

    found: list[str] = []
    pytest_job = policy.jobs_of(document).get("pytest") or {}
    if "if" in pytest_job:
        found.append(f"pytest job is conditioned: if {pytest_job['if']!r}")
    steps = [step for step in pytest_job.get("steps") or [] if isinstance(step, dict)]
    select_indices = [idx for idx, step in enumerate(steps) if step.get("name") == SELECT_STEP]
    run_indices = [idx for idx, step in enumerate(steps) if step.get("name") == RUN_STEP]
    select_index = select_indices[0] if len(select_indices) == 1 else None
    run_index = run_indices[0] if len(run_indices) == 1 else None
    for index, step in enumerate(steps):
        if (
            "if" in step
            and not policy.is_instrumentation(step)
            and not scope.is_allowed_pytest_setup_condition(step, index, select_index, run_index)
        ):
            found.append(f"pytest step[{index}] is conditioned: if {step['if']!r}")
        if "github.event" in str(step.get("if") or ""):
            found.append(f"pytest step[{index}] depends on the event")
    select = [step for step in steps if step.get("name") == SELECT_STEP]
    if len(select) != 1:
        found.append(f"{len(select)} steps named {SELECT_STEP!r}, not exactly one")
    elif "scripts/ci/pytest_impact.py" not in str(select[0].get("run")) or "--emit-shard" not in str(select[0].get("run")):
        found.append("the shard input does not use the shared selector")
    run = [step for step in steps if step.get("name") == RUN_STEP]
    if len(run) != 1:
        found.append(f"{len(run)} steps named {RUN_STEP!r}, not exactly one")
    else:
        command = str(run[0].get("run"))
        found.extend(f"{RUN_STEP!r} deselects tests with {match}" for match in DESELECTING.findall(command))
        if MARKER.findall(command) != [ONLY_MARKER]:
            found.append(f"{RUN_STEP!r} marker selection is {MARKER.findall(command)}, must be only [{ONLY_MARKER}]")
        if "PYTEST_ADDOPTS" in str(run[0].get("env") or {}) or "PYTEST_ADDOPTS" in command:
            found.append(f"{RUN_STEP!r} sets PYTEST_ADDOPTS")
    for trigger, config in (policy.triggers(document) or {}).items():
        if isinstance(config, dict) and ({"paths", "paths-ignore"} & set(config)):
            found.append(f"on.{trigger} has a path filter")
    return found


def mutated(mutator: Mutator) -> dict[str, dict[str, Any]]:
    tree = copy.deepcopy(TREE)
    mutator(tree)
    assert tree != TREE, "the mutation did not apply"
    return tree


def assert_reported(mutator: Mutator, fragment: str) -> None:
    messages = [str(item) for item in scope.gate_scope_offenders(mutated(mutator))]
    assert any(fragment in message for message in messages), (fragment, messages)


def test_the_real_tree_has_no_gate_scope_offender():
    assert set(policy.REQUIRED_CHECK_OWNERS.values()) <= set(TREE)
    assert scope.gate_scope_offenders(TREE) == []
    assert full_suite_offenders(TREE[GATE]) == []


def test_invariant_1_only_gate_yml_reports_gate_and_it_ignores_edited():
    assert scope.trigger_values(TREE[GATE], "pull_request", "types") == {"opened", "synchronize", "reopened"}
    owners = {
        check: sorted(name for name, document in TREE.items() if check in {
            claimed for job_name, job in policy.jobs_of(document).items()
            for claimed in scope.reserved_names_of(job_name, job)
        })
        for check in policy.REQUIRED_CHECK_OWNERS
    }
    assert owners == {"gate": [GATE], "contributing-rules": [HYGIENE]}


@pytest.mark.parametrize(
    "case_id,mutator,fragment",
    [
        ("I1-gate-listens-to-edited", lambda t: on(t[GATE])["pull_request"]["types"].append("edited"), "must be exactly"),
        ("I1-hygiene-defines-gate", lambda t: t[HYGIENE]["jobs"].update(gate=copy.deepcopy(gate_job(t))), "reserved check name 'gate'"),
        ("I1-hygiene-job-named-gate", lambda t: hygiene_job(t).update(name=" Gate "), "reserved check name 'gate'"),
        ("I1-another-workflow-reports-gate", lambda t: t.update({"extra.yml": {"on": "pull_request", "jobs": {"GATE": {"runs-on": "ubuntu-latest", "steps": []}}}}), "reserved check name 'gate'"),
        ("I1-gate-yml-regains-contributing-rules", lambda t: t[GATE]["jobs"].update({"contributing-rules": copy.deepcopy(hygiene_job(t))}), "reserved check name 'contributing-rules'"),
    ],
)
def test_invariant_1_mutations_are_reported(case_id, mutator, fragment):
    """Invariant 1: an edited run must not be able to replace or wash out a gate result."""

    assert_reported(mutator, fragment)


def test_invariant_2_the_two_checks_never_share_a_concurrency_group():
    gate_group = scope.concurrency_group(TREE[GATE]["concurrency"])
    assert "concurrency" not in TREE[HYGIENE]
    hygiene_group = scope.concurrency_group(hygiene_job(TREE)["concurrency"])
    assert gate_group == scope.REQUIRED_CONCURRENCY_GROUPS[GATE] == "gate-${{ github.event.pull_request.number || github.ref }}"
    assert hygiene_group == scope.REQUIRED_CONCURRENCY_GROUPS[HYGIENE] == "contributing-rules-${{ github.event.pull_request.number }}"
    assert hygiene_job(TREE)["concurrency"]["cancel-in-progress"] is True
    assert all("concurrency" not in job for job in policy.jobs_of(TREE[GATE]).values())


@pytest.mark.parametrize(
    "case_id,mutator,fragment",
    [
        ("I2-hygiene-joins-gate-group", lambda t: hygiene_job(t)["concurrency"].update(group="gate-${{ github.event.pull_request.number }}"), "contributing-rules.yml:0: concurrency group is 'gate-"),
        ("I2-gate-joins-hygiene-group", lambda t: t[GATE]["concurrency"].update(group="contributing-rules-${{ github.ref }}"), "gate.yml:0: concurrency group is 'contributing-rules-"),
        ("S4-gate-shared", lambda t: t[GATE]["concurrency"].update(group="gate-shared"), "concurrency group is 'gate-shared', must be exactly"),
        ("S4-contributing-rules-all", lambda t: hygiene_job(t)["concurrency"].update(group="contributing-rules-all"), "concurrency group is 'contributing-rules-all', must be exactly"),
        ("S4-gate-group-without-ref", lambda t: t[GATE]["concurrency"].update(group="gate-${{ github.event.pull_request.number }}"), "gate.yml:0: concurrency group is 'gate-${{ github.event.pull_request.number }}'"),
        ("I2-gate-job-level-group-uses-hygiene-prefix", lambda t: t[GATE]["jobs"]["static"].update(concurrency="contributing-rules-x"), "job static concurrency group 'contributing-rules-x' uses contributing-rules.yml's prefix"),
        ("I2-other-workflow-uses-gate-prefix", lambda t: t["windows-smoke.yml"]["concurrency"].update(group="Gate-${{ github.ref }}"), "uses gate.yml's prefix"),
        ("I2-job-level-group-uses-gate-prefix", lambda t: t["windows-smoke.yml"]["jobs"]["build-wheel"].update(concurrency="gate-x"), "job build-wheel concurrency group"),
        ("I2-ignored-edit-cancels-check", lambda t: t[HYGIENE].update(concurrency=hygiene_job(t)["concurrency"]), "workflow-level concurrency"),
        ("I2-hygiene-no-cancel", lambda t: hygiene_job(t)["concurrency"].update({"cancel-in-progress": False}), "cancel-in-progress"),
    ],
)
def test_invariant_2_mutations_are_reported(case_id, mutator, fragment):
    """Invariant 2: an edited run must not cancel a full run in progress."""

    assert_reported(mutator, fragment)


def test_invariant_3_both_required_checks_appear_on_every_code_change():
    for name in policy.STRICT_FILES:
        assert scope.trigger_filter_offenders(TREE[name], name) == []
    assert scope.trigger_values(TREE[HYGIENE], "pull_request", "types") == scope.CONTRIBUTING_RULES_PR_TYPES
    assert scope.trigger_values(TREE[HYGIENE], "pull_request", "branches") == scope.trigger_values(TREE[GATE], "pull_request", "branches")
    assert on(TREE[HYGIENE])["pull_request"].get("branches") == on(TREE[GATE])["pull_request"].get("branches") == ["dev", "main", "intg/057-delivery"]
    assert {"strategy", "needs", "environment"}.isdisjoint(hygiene_job(TREE))
    assert list(TREE[HYGIENE]["jobs"]) == ["contributing-rules"]
    assert gate_job(TREE)["if"] == "always()"


def test_only_title_and_body_edits_can_report_a_new_hygiene_result():
    job = hygiene_job(TREE)
    guard = "github.event.action != 'edited' || github.event.changes.title != null || github.event.changes.body != null"
    assert job.get("if") == guard
    assert job.get("name") == "${{ (" + guard + ") && 'contributing-rules' || 'ignored PR edit' }}"


def add_prep_job(needs: bool) -> Mutator:
    """critic2 S1: a ``prep`` job skipped on edited, which ``contributing-rules`` may depend on."""

    def mutate(tree: dict[str, dict[str, Any]]) -> None:
        tree[HYGIENE]["jobs"]["prep"] = {
            "if": "github.event.action != 'edited'",
            "runs-on": "ubuntu-latest",
            "steps": [{"run": "true"}],
        }
        if needs:
            hygiene_job(tree)["needs"] = ["prep"]

    return mutate


@pytest.mark.parametrize(
    "case_id,mutator,fragment",
    [
        ("I3-hygiene-job-if", lambda t: hygiene_job(t).update({"if": "github.event.action == 'edited'"}), "job contributing-rules if"),
        ("I3-hygiene-all-edits", lambda t: hygiene_job(t).pop("if"), "job contributing-rules if"),
        ("I3-skipped-edit-shadows-red", lambda t: hygiene_job(t).pop("name"), "check name"),
        ("I3-hygiene-matrix", lambda t: hygiene_job(t).update(strategy={"matrix": {"x": [1]}}), "has a strategy"),
        ("I3-hygiene-name", lambda t: hygiene_job(t).update(name="Submitted-by"), "overrides its check name"),
        ("I3-hygiene-step-if", lambda t: hygiene_job(t)["steps"][-1].update({"if": "false"}), "step-level if"),
        ("I3-gate-if-success", lambda t: gate_job(t).update({"if": "success()"}), "must be 'always()'"),
        ("I3-hygiene-paths-ignore", lambda t: on(t[HYGIENE])["pull_request"].update({"paths-ignore": ["docs/**"]}), "defines 'paths-ignore'"),
        ("I3-hygiene-branches-ignore", lambda t: on(t[HYGIENE])["pull_request"].update({"branches-ignore": ["x"]}), "defines 'branches-ignore'"),
        ("I3-gate-paths", lambda t: on(t[GATE])["push"].update(paths=["src/**"]), "defines 'paths'"),
        ("I3-hygiene-drops-edited", lambda t: on(t[HYGIENE])["pull_request"].update(types=["opened", "synchronize", "reopened"]), "contributing-rules.yml:0: on.pull_request.types"),
        ("I3-hygiene-branches-differ", lambda t: on(t[HYGIENE])["pull_request"].update(branches=["dev", "main", "intg/x"]), "differ from gate.yml"),
        ("I3-hygiene-on-push", lambda t: on(t[HYGIENE]).update(push={"branches": ["dev"]}), "must be only pull_request"),
        ("I3-hygiene-file-missing", lambda t: t.pop(HYGIENE), "owning file of a required check is missing"),
        ("S1-prep-and-needs", add_prep_job(needs=True), "job contributing-rules has needs: ['prep']"),
        ("S1-prep-and-needs-second-job", add_prep_job(needs=True), "not exactly one job"),
        ("S1-second-job-alone", add_prep_job(needs=False), "defines 2 jobs ['contributing-rules', 'prep'], not exactly one job"),
        ("S1-needs-alone", lambda t: hygiene_job(t).update(needs=[]), "job contributing-rules has needs: []"),
        ("N5-hygiene-environment", lambda t: hygiene_job(t).update(environment="review"), "job contributing-rules has environment: 'review'"),
        ("N5-gate-environment", lambda t: gate_job(t).update(environment={"name": "review"}), "job gate has environment"),
    ],
)
def test_invariant_3_mutations_are_reported(case_id, mutator, fragment):
    """Invariant 3: a skipped job reports Success and a filtered workflow stays pending."""

    assert_reported(mutator, fragment)


def shard_files(script: str, shard: int, runner_temp: Path) -> list[str]:
    bash = shutil.which("bash")
    if bash is None:
        pytest.fail("bash is required to run the shard selection step")
    proc = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail"],
        input=script.replace("${{ matrix.shard }}", str(shard)),
        text=True,
        capture_output=True,
        cwd=ROOT,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHON_VERSION": "3.12",
            "RUNNER_TEMP": str(runner_temp),
        },
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return (runner_temp / "shard-files.txt").read_text(encoding="utf-8").split()


def test_invariant_4_uses_the_shared_selector_and_four_shards():
    steps = policy.jobs_of(TREE[GATE])["pytest"]["steps"]
    script = next(step["run"] for step in steps if step.get("name") == SELECT_STEP)
    run_script = str(next(step["run"] for step in steps if step.get("name") == RUN_STEP))
    assert "scripts/ci/pytest_impact.py" in script
    assert "--emit-shard" in script
    assert "git ls-files -z -- 'tests/**/test_*.py' 'tests/test_*.py' 'tests/**/*_test.py' 'tests/*_test.py'" in run_script
    assert "tr -dc '\\0' | wc -c" in run_script
    assert policy.jobs_of(TREE[GATE])["pytest"]["strategy"]["matrix"]["shard"] == list(range(1, SHARDS + 1))


@pytest.mark.parametrize(
    "case_id,mutate",
    [
        ("I4-pytest-job-if", lambda d: d["jobs"]["pytest"].update({"if": "needs.classify.outputs.docs_only != 'true'"})),
        ("I4-select-step-if", lambda d: next(s for s in d["jobs"]["pytest"]["steps"] if s.get("name") == SELECT_STEP).update({"if": "steps.select_tests.outputs.run_shard == 'true'"})),
        ("I4-setup-step-bad-if", lambda d: next(s for s in d["jobs"]["pytest"]["steps"] if s.get("name") == "Install the locked environment").update({"if": "false"})),
        ("I4-select-tooling-only", lambda d: next(s for s in d["jobs"]["pytest"]["steps"] if s.get("name") == SELECT_STEP).update(run="git ls-files 'tests/tooling/**/test_*.py' > x")),
        ("I4-run-shard-step-if", lambda d: d["jobs"]["pytest"]["steps"][-2].update({"if": "github.event_name == 'push'"})),
        ("I4-run-shard-always-false", lambda d: d["jobs"]["pytest"]["steps"][-2].update({"if": "always() && false"})),
        ("I4-run-shard-always-or-false", lambda d: d["jobs"]["pytest"]["steps"][-2].update({"if": "always() || false"})),
        ("I4-run-shard-expression-always-false", lambda d: d["jobs"]["pytest"]["steps"][-2].update({"if": "${{ always() && false }}"})),
        ("I4-gate-paths-ignore", lambda d: on(d)["pull_request"].update({"paths-ignore": ["docs/**"]})),
        ("N3-ignore", lambda d: run_step(d).update(run=run_step(d)["run"].replace("-p no:cacheprovider", "--ignore=tests/tooling -p no:cacheprovider"))),
        ("N3-keyword", lambda d: run_step(d).update(run=run_step(d)["run"].replace("-p no:cacheprovider", '-k "not daemon" -p no:cacheprovider'))),
        ("N3-deselect", lambda d: run_step(d).update(run=run_step(d)["run"].replace("-p no:cacheprovider", "--deselect tests/x.py -p no:cacheprovider"))),
        ("N3-other-marker", lambda d: run_step(d).update(run=run_step(d)["run"].replace(ONLY_MARKER, '"not gui_acceptance and not slow"'))),
        ("N3-second-marker", lambda d: run_step(d).update(run=run_step(d)["run"].replace("-p no:cacheprovider", "-m slow -p no:cacheprovider"))),
        ("N3-addopts", lambda d: run_step(d)["env"].update(PYTEST_ADDOPTS="-k smoke")),
    ],
)
def test_invariant_4_guard_mutations_are_reported(case_id, mutate):
    document = copy.deepcopy(TREE[GATE])
    mutate(document)
    assert document != TREE[GATE]
    assert full_suite_offenders(document), case_id


def run_step(document: dict[str, Any]) -> dict[str, Any]:
    return next(step for step in document["jobs"]["pytest"]["steps"] if step.get("name") == RUN_STEP)


def test_invariant_4_the_shard_command_deselects_nothing():
    command = run_step(TREE[GATE])["run"]
    assert MARKER.findall(command) == [ONLY_MARKER]
    assert DESELECTING.findall(command) == []


def test_invariant_4_non_pr_metadata_must_be_full(tmp_path):
    metadata = "PLAN_MODE=selected\nPLAN_KIND=docs-only\nPLAN_TOTAL=7\nSHARD_INDEX=1\nSHARD_COUNT=7\nPLAN_DIGEST=" + "a" * 64 + "\n"
    result = run_empty_shard(tmp_path, metadata, event_name="push")
    assert result.returncode != 0
    assert not (tmp_path / "runner-temp" / "uv-called").exists()


def run_empty_shard(tmp_path: Path, metadata: str, event_name: str = "pull_request") -> subprocess.CompletedProcess:
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    (runner_temp / "pytest-plan.env").write_text(metadata, encoding="utf-8")
    (runner_temp / "shard-files.txt").write_text("", encoding="utf-8")
    stub = tmp_path / "uv"
    stub.write_text("#!/bin/sh\ntouch \"$RUNNER_TEMP/uv-called\"\nexit 99\n", encoding="utf-8")
    stub.chmod(0o755)
    command = run_step(TREE[GATE])["run"].replace("${{ matrix.shard }}", "2")
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail"],
        input=command,
        text=True,
        capture_output=True,
        cwd=ROOT,
        env={
            "PATH": f"{tmp_path}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_EVENT_NAME": event_name,
        },
        check=False,
    )


@pytest.mark.parametrize(
    "metadata,expected,marker",
    [
        ("PLAN_MODE=selected\nPLAN_KIND=docs-only\nPLAN_TOTAL=7\nSHARD_INDEX=2\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", True, "PYTEST_SHARD_EMPTY"),
        ("PLAN_MODE=skip\nPLAN_KIND=no-python-impact\nPLAN_TOTAL=0\nSHARD_INDEX=1\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", True, "PYTEST_SKIPPED"),
        ("PLAN_MODE=skip\nPLAN_KIND=no-python-impact\nPLAN_TOTAL=1\nSHARD_INDEX=1\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", False, ""),
        ("PLAN_MODE=skip\nPLAN_KIND=docs-only\nPLAN_TOTAL=0\nSHARD_INDEX=1\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", False, ""),
        ("PLAN_MODE=full\nPLAN_KIND=full\nPLAN_TOTAL=7\nSHARD_INDEX=2\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", False, ""),
        ("PLAN_MODE=selected\nPLAN_KIND=docs-only\nPLAN_TOTAL=0\nSHARD_INDEX=2\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", False, ""),
        ("PLAN_MODE=selected\nPLAN_KIND=docs-only\nPLAN_TOTAL=17\nSHARD_INDEX=2\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", False, ""),
        ("PLAN_MODE=selected\nPLAN_KIND=docs-only\nPLAN_TOTAL=7\nSHARD_INDEX=1\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n", False, ""),
    ],
)
def test_invariant_4_empty_shard_contract(metadata, expected, marker, tmp_path):
    result = run_empty_shard(tmp_path, metadata)
    assert (result.returncode == 0) is expected, result.stderr
    if expected:
        assert marker in result.stdout
        assert not (tmp_path / "runner-temp" / "uv-called").exists()
    else:
        assert "PYTEST_SHARD_EMPTY" not in result.stdout
        assert "PYTEST_SKIPPED" not in result.stdout


def test_invariant_4_skip_metadata_is_rejected_on_push(tmp_path):
    metadata = "PLAN_MODE=skip\nPLAN_KIND=no-python-impact\nPLAN_TOTAL=0\nSHARD_INDEX=1\nSHARD_COUNT=0\nPLAN_DIGEST=" + "a" * 64 + "\n"
    result = run_empty_shard(tmp_path, metadata, event_name="push")
    assert result.returncode != 0
    assert "PYTEST_SKIPPED" not in result.stdout
    assert not (tmp_path / "runner-temp" / "uv-called").exists()


def test_invariant_4_selector_precedes_heavy_setup_steps():
    steps = policy.jobs_of(TREE[GATE])["pytest"]["steps"]
    names = [step.get("name") or step.get("uses", "") for step in steps]
    select_idx = names.index(SELECT_STEP)
    run_idx = names.index(RUN_STEP)
    build_idx = names.index("Build and stage the native engine")
    pi_idx = names.index("Install the pinned Pi SDK")
    env_idx = names.index("Install the locked environment")
    assert select_idx < pi_idx < run_idx
    assert select_idx < env_idx < run_idx
    assert select_idx < build_idx < run_idx


@pytest.mark.parametrize(
    "metadata",
    [
        "PLAN_MODE=selected\nPLAN_MODE=full\nPLAN_KIND=selected\nPLAN_TOTAL=7\nSHARD_INDEX=1\nSHARD_COUNT=1\nPLAN_DIGEST=" + "a" * 64 + "\n",
        "PLAN_MODE=selected\nPLAN_KIND=selected\nPLAN_TOTAL=7\nSHARD_INDEX=1\nSHARD_COUNT=1\nPLAN_DIGEST=short\n",
        "PLAN_MODE=selected\nPLAN_KIND=selected\nPLAN_TOTAL=7\nSHARD_INDEX=1\nSHARD_COUNT=1\nEXTRA=value\nPLAN_DIGEST=" + "a" * 64 + "\n",
    ],
)
def test_invariant_4_metadata_requires_unique_controlled_keys_and_digest(metadata, tmp_path):
    result = run_empty_shard(tmp_path, metadata)
    assert result.returncode != 0
    assert not (tmp_path / "runner-temp" / "uv-called").exists()


PR_ONLY_CANCEL = "${{ github.event_name == 'pull_request' }}"


def test_invariant_5_only_a_pull_request_cancels_the_older_run():
    """The group is unchanged and no job carries one, so this one text decides what may cancel what."""

    assert TREE[GATE]["concurrency"]["group"] == scope.REQUIRED_CONCURRENCY_GROUPS[GATE]
    assert TREE[GATE]["concurrency"]["cancel-in-progress"] == PR_ONLY_CANCEL
    assert TREE[GATE]["concurrency"].get("queue", "single") == "single"
    assert scope.GATE_CANCEL_IN_PROGRESS == PR_ONLY_CANCEL
    assert scope.trigger_values(TREE[GATE], "push", "branches") == scope.BACKSTOP_BRANCHES == {"dev", "main"}
    jobs = policy.jobs_of(TREE[GATE])
    assert "if" not in jobs["pytest"]
    assert "if" not in jobs["static"]
    assert all("concurrency" not in job for job in jobs.values())


@pytest.mark.parametrize(
    "case_id,mutator,fragment",
    [
        ("I5-cancel-true", lambda t: t[GATE]["concurrency"].update({"cancel-in-progress": True}), "cancel-in-progress is"),
        ("I5-cancel-dev-too", lambda t: t[GATE]["concurrency"].update({"cancel-in-progress": "${{ github.event_name == 'pull_request' || (github.event_name == 'push' && github.ref == 'refs/heads/dev') }}"}), "cancel-in-progress is"),
        ("I5-cancel-main-too", lambda t: t[GATE]["concurrency"].update({"cancel-in-progress": "${{ github.event_name == 'pull_request' || github.event_name == 'push' }}"}), "cancel-in-progress is"),
        ("I5-cancel-dev-only", lambda t: t[GATE]["concurrency"].update({"cancel-in-progress": "${{ github.event_name == 'push' && github.ref == 'refs/heads/dev' }}"}), "cancel-in-progress is"),
        ("I5-cancel-main-too-pr", lambda t: t[GATE]["concurrency"].update({"cancel-in-progress": "${{ github.event_name == 'pull_request' || (github.event_name == 'push' && github.ref == 'refs/heads/main') }}"}), "cancel-in-progress is"),
        ("I5-cancel-false", lambda t: t[GATE]["concurrency"].update({"cancel-in-progress": False}), "cancel-in-progress is"),
        ("I5-queue-every-push", lambda t: t[GATE]["concurrency"].update(queue="max"), "concurrency.queue"),
        ("I5-push-drops-main", lambda t: on(t[GATE])["push"].update(branches=["dev"]), "on.push.branches"),
        ("I5-push-removed", lambda t: on(t[GATE]).pop("push"), "on.push.branches"),
        ("N1-push-negates-main", lambda t: on(t[GATE])["push"]["branches"].append("!main"), "on.push.branches is ['!main', 'dev', 'main'], must be exactly"),
    ],
)
def test_invariant_5_mutations_are_reported(case_id, mutator, fragment):
    """Invariant 5: the push backstop exists for dev and main, and main is not interrupted."""

    assert_reported(mutator, fragment)


def test_invariant_5_a_job_level_concurrency_block_is_reported():
    """A second key on one job would let it escape the workflow's cancel policy.

    The real tree is already red on dev for an unrelated reason (the write
    grant of architecture-review.yml), so this asserts the one finding the
    mutation adds, never merely that some finding exists.
    """

    baseline = {str(item) for item in scope.gate_scope_offenders(TREE)}

    def mutate(tree: dict[str, dict[str, Any]]) -> None:
        tree[GATE]["jobs"]["pytest"]["concurrency"] = {"group": "gate-pytest-${{ matrix.shard }}", "cancel-in-progress": True}

    added = {str(item) for item in scope.gate_scope_offenders(mutated(mutate))} - baseline
    assert len(added) == 1, added
    assert next(iter(added)).startswith(f"{GATE}:0: job pytest concurrency group"), added


def test_invariant_5_pytest_conditioned_on_the_event_is_reported():
    document = copy.deepcopy(TREE[GATE])
    document["jobs"]["pytest"]["if"] = "github.event_name == 'push'"
    assert any("pytest job is conditioned" in item for item in full_suite_offenders(document))


def test_invariant_6_the_gate_has_one_unconditional_step():
    steps = gate_job(TREE)["steps"]
    assert len(steps) == 1 and "if" not in steps[0] and "shell" not in steps[0]
    assert steps[0]["run"].startswith(scope.STRICT_PREAMBLE)


@pytest.mark.parametrize(
    "case_id,mutator,fragment",
    [
        ("I6-gate-step-if", lambda t: gate_job(t)["steps"][0].update({"if": "github.event_name == 'push'"}), "step-level if"),
        ("I6-gate-second-step", lambda t: gate_job(t)["steps"].append({"run": "set -euo pipefail\necho"}), "not exactly one"),
        ("I6-gate-step-shell", lambda t: gate_job(t)["steps"][0].update(shell="sh"), "overrides the shell"),
        ("I6-gate-job-default-shell", lambda t: gate_job(t).update(defaults={"run": {"shell": "sh"}}), "job defaults.run.shell"),
        ("I6-gate-workflow-default-shell", lambda t: t[GATE].update(defaults={"run": {"shell": "sh"}}), "workflow defaults.run.shell"),
        ("I6-gate-loses-strict-mode", lambda t: gate_job(t)["steps"][0].update(run="test \"${STATIC}\" = success"), "does not start with 'set -euo pipefail'"),
    ],
)
def test_invariant_6_mutations_are_reported(case_id, mutator, fragment):
    """Invariant 6: a skipped or reshelled verdict step would report Success."""

    assert_reported(mutator, fragment)


@pytest.mark.parametrize("name", sorted(policy.STRICT_FILES))
def test_invariant_7_pull_request_ci_runs_only_for_named_bases(name):
    branches = on(TREE[name])["pull_request"].get("branches")
    assert branches == ["dev", "main", "intg/057-delivery"], (name, branches)
    assert scope.trigger_values(TREE[name], "pull_request", "branches") == scope.PR_BASE_BRANCHES == {"dev", "main", "intg/057-delivery"}
    assert scope.trigger_filter_offenders(TREE[name], name) == []
    assert scope.gate_scope_offenders(TREE) == []


def set_pr_branches(name: str, value: Any) -> Mutator:
    def mutate(tree: dict[str, dict[str, Any]]) -> None:
        on(tree[name])["pull_request"]["branches"] = value

    return mutate


def drop_pr_branches(name: str) -> Mutator:
    def mutate(tree: dict[str, dict[str, Any]]) -> None:
        on(tree[name])["pull_request"].pop("branches", None)

    return mutate


def swap_for_branches_ignore(name: str) -> Mutator:
    def mutate(tree: dict[str, dict[str, Any]]) -> None:
        block = on(tree[name])["pull_request"]
        block.pop("branches", None)
        block["branches-ignore"] = ["intg/**"]

    return mutate


@pytest.mark.parametrize(
    "case_id,mutator,fragment",
    [
        ("I7-gate-drops-branches", drop_pr_branches(GATE), "gate.yml:0: on.pull_request.branches is [], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-drops-delivery", set_pr_branches(GATE, ["dev", "main"]), "gate.yml:0: on.pull_request.branches is ['dev', 'main'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-dev-only", set_pr_branches(GATE, ["dev"]), "gate.yml:0: on.pull_request.branches is ['dev'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-main-only", set_pr_branches(GATE, ["main"]), "gate.yml:0: on.pull_request.branches is ['main'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-adds-intg", set_pr_branches(GATE, ["dev", "main", "intg/x"]), "gate.yml:0: on.pull_request.branches is ['dev', 'intg/x', 'main'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-adds-intg-wildcard", set_pr_branches(GATE, ["dev", "main", "intg/**"]), "gate.yml:0: on.pull_request.branches is ['dev', 'intg/**', 'main'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-adds-not-intg", set_pr_branches(GATE, ["dev", "main", "!intg/**"]), "gate.yml:0: on.pull_request.branches is ['!intg/**', 'dev', 'main'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-star", set_pr_branches(GATE, ["*"]), "gate.yml:0: on.pull_request.branches is ['*'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-star-and-dev-main", set_pr_branches(GATE, ["*", "dev", "main"]), "gate.yml:0: on.pull_request.branches is ['*', 'dev', 'main'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-gate-branches-ignore", swap_for_branches_ignore(GATE), "gate.yml:0: on.pull_request defines 'branches-ignore'"),
        ("I7-hygiene-drops-branches", drop_pr_branches(HYGIENE), "contributing-rules.yml:0: on.pull_request.branches [] differ from gate.yml's ['dev', 'intg/057-delivery', 'main']"),
        ("I7-hygiene-dev-only", set_pr_branches(HYGIENE, ["dev"]), "contributing-rules.yml:0: on.pull_request.branches ['dev'] differ from gate.yml's ['dev', 'intg/057-delivery', 'main']"),
        ("I7-hygiene-adds-intg", set_pr_branches(HYGIENE, ["dev", "main", "intg/x"]), "contributing-rules.yml:0: on.pull_request.branches ['dev', 'intg/x', 'main'] differ from gate.yml's ['dev', 'intg/057-delivery', 'main']"),
        ("I7-hygiene-star", set_pr_branches(HYGIENE, ["*"]), "contributing-rules.yml:0: on.pull_request.branches ['*'] differ from gate.yml's ['dev', 'intg/057-delivery', 'main']"),
        ("I7-hygiene-branches-ignore", swap_for_branches_ignore(HYGIENE), "contributing-rules.yml:0: on.pull_request defines 'branches-ignore'"),
        ("I7-both-drop-branches", lambda t: [drop_pr_branches(name)(t) for name in (GATE, HYGIENE)], "gate.yml:0: on.pull_request.branches is [], must be exactly ['dev', 'intg/057-delivery', 'main']"),
        ("I7-both-add-intg", lambda t: [set_pr_branches(name, ["dev", "main", "intg/x"])(t) for name in (GATE, HYGIENE)], "gate.yml:0: on.pull_request.branches is ['dev', 'intg/x', 'main'], must be exactly ['dev', 'intg/057-delivery', 'main']"),
    ],
)
def test_invariant_7_mutations_are_reported(case_id, mutator, fragment):
    """Invariant 7: a pull request into an unlisted base starts no public CI."""

    messages = [str(item) for item in scope.gate_scope_offenders(mutated(mutator))]
    assert any(message.startswith(fragment) for message in messages), (case_id, fragment, messages)


def test_nightly_promote_grants_apply_to_the_two_registered_jobs_only():
    """Gap 1: admit may read actions, publish may dispatch; nothing else is granted."""

    name = "release-nightly-promote.yml"
    document = TREE[name]
    assert scope.job_permission_offenders(document, name) == []

    def offenders(mutator):
        mutated_document = copy.deepcopy(document)
        mutator(mutated_document)
        return scope.job_permission_offenders(mutated_document, name)

    assert offenders(lambda doc: doc["jobs"]["admit"].__setitem__("if", "github.ref == 'refs/heads/main'"))
    assert offenders(lambda doc: doc["jobs"]["admit"]["permissions"].__setitem__("actions", "write"))
    assert offenders(lambda doc: doc["jobs"]["publish"]["permissions"].__setitem__("contents", "write"))
    assert offenders(lambda doc: doc["jobs"]["publish"].__setitem__(
        "if", "github.ref == 'refs/heads/dev' && !inputs.dry_run && needs.promote.outputs.promoted != ''"))
    assert offenders(lambda doc: doc["jobs"].__setitem__("promote", doc["jobs"].pop("admit")))
    assert scope.job_permission_offenders(document, "nightly-full.yml")


def test_package_clients_release_requires_successful_admit_and_manifest():
    name = "package-clients.yml"
    document = TREE[name]
    release = document["jobs"]["release"]
    required_checks = (
        "always()",
        "needs.admit.result == 'success'",
        "needs.manifest.result == 'success'",
        "github.ref == 'refs/heads/dev'",
    )

    assert release["needs"] == ["admit", "manifest"]
    assert release["if"] == " && ".join(required_checks)
    assert scope.job_permission_offenders(document, name) == []

    altered = copy.deepcopy(document)
    for missing in required_checks:
        altered["jobs"]["release"]["if"] = " && ".join(
            check for check in required_checks if check != missing
        )
        assert any(
            "job release permissions grants contents: write" in str(finding)
            for finding in scope.job_permission_offenders(altered, name)
        ), missing
