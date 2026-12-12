"""Pin the macOS isolated E2E workflow by policy shape and bash behaviour.

Decisions (2026-12-11): the dedicated macos-e2e label is dispatch-only and
restricted to one dev-guarded job. The scenarios use no credentials, secrets,
or environment approval. The run records the isolated gate's own exit code;
only PASS with sanitised evidence succeeds. Bash steps are executed with
small git and uv stand-ins so extraction, verdict, and cleanup regressions do
not depend on YAML string inspection alone.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from contract.e2e._mobe_resolution import MOBEResolution, assert_tree_matches_declared_sha
from tests.support.ci.ci_workflow_policy import (
    relaxed_gate_steps,
    runner_jobs_in,
    secret_argv_offenders_in,
    unpinned_uses_offenders_in,
)
from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = "e2e-macos-isolated.yml"
CHECKOUT = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_UV = "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d"
UPLOAD = "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
RUN_NAME = "E2E-007 and E2E-011 isolated gate"


def workflow_path() -> Path:
    return policy.gate_path().parent / WORKFLOW


def document() -> dict[str, Any]:
    return policy.load(workflow_path().read_text(encoding="utf-8"))


def job() -> dict[str, Any]:
    (only,) = policy.jobs_of(document()).values()
    return only


def step_named(name: str) -> dict[str, Any]:
    (found,) = [step for step in job()["steps"] if step.get("name") == name]
    return found


def test_manual_dev_only_read_only_without_secrets_or_environment() -> None:
    workflow = document()
    assert workflow["run-name"] == "E2E macOS isolated ${{ inputs.sha }}"
    assert policy.triggers(workflow) == {
        "workflow_dispatch": {
            "inputs": {
                "sha": {
                    "description": "Full 40-hex commit on dev to test",
                    "required": True,
                    "type": "string",
                }
            }
        }
    }
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"] == {
        "group": "e2e-macos-isolated",
        "cancel-in-progress": False,
    }
    assert not {"env", "secrets"} & workflow.keys()
    current = job()
    assert current["if"] == "github.ref == 'refs/heads/dev'"
    assert current["runs-on"] == ["macos-e2e"]
    assert current["timeout-minutes"] == 60
    assert not {"permissions", "environment", "env", "secrets", "continue-on-error"} & current.keys()
    text = workflow_path().read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "vars." not in text
    assert "MOBE_BIN" not in text


def test_actions_are_pinned_and_the_real_tree_has_no_scope_offender() -> None:
    steps = job()["steps"]
    assert steps[0]["uses"] == CHECKOUT
    assert steps[0]["with"] == {"persist-credentials": False, "fetch-depth": 0}
    uses = [step["uses"] for step in steps if "uses" in step]
    assert uses == [CHECKOUT, SETUP_UV, UPLOAD]
    text = workflow_path().read_text(encoding="utf-8")
    assert unpinned_uses_offenders_in(text, WORKFLOW) == []
    assert relaxed_gate_steps(runner_jobs_in(text, workflow_path())) == []
    assert policy.relaxed_gate_surfaces(text, WORKFLOW) == []
    assert scope.e2e_runner_offenders(document(), WORKFLOW) == []
    assert scope.gate_scope_offenders(scope.tree_documents()) == []


def _valid_policy_document() -> dict[str, Any]:
    return {
        "on": {"workflow_dispatch": {}},
        "jobs": {
            "isolated-macos": {
                "if": "github.ref == 'refs/heads/dev'",
                "runs-on": ["macos-e2e"],
            }
        },
    }


def test_runner_policy_accepts_only_the_exact_dispatch_job() -> None:
    assert scope.e2e_runner_offenders(_valid_policy_document(), WORKFLOW) == []


@pytest.mark.parametrize("mutation", ["other-job", "self-hosted", "scalar", "pull-request", "no-dev-guard"])
def test_runner_policy_rejects_every_escape(mutation: str) -> None:
    changed = _valid_policy_document()
    current = changed["jobs"]["isolated-macos"]
    if mutation == "other-job":
        changed["jobs"] = {"other": current}
    elif mutation == "self-hosted":
        current["runs-on"] = ["self-hosted", "macos-e2e"]
    elif mutation == "scalar":
        current["runs-on"] = "macos-e2e"
    elif mutation == "pull-request":
        changed["on"]["pull_request"] = {}
    elif mutation == "no-dev-guard":
        current.pop("if")
    found = scope.e2e_runner_offenders(changed, WORKFLOW)
    assert found, mutation


def _bash_step(script: str, env: dict[str, str], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "step.sh"
    path.write_text(script, encoding="utf-8")
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(path)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _base_env(tmp_path: Path) -> dict[str, str]:
    base = tmp_path / "e2e-macos"
    source = base / "src"
    (base / "root" / "diag").mkdir(parents=True)
    source.mkdir(parents=True)
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "E2E_BASE": str(base),
        "E2E_SOURCE": str(source),
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_RUN_ID": "101",
        "GITHUB_RUN_ATTEMPT": "1",
    }


def _stub_executable(directory: Path, name: str, body: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.parametrize(
    ("requested", "cat_file_code", "ancestor_code", "forbidden_git_call"),
    [
        ("not-a-sha", "99", "99", "cat-file"),
        ("A" * 40, "99", "99", "cat-file"),
        ("a" * 40, "1", "99", "merge-base"),
        ("a" * 40, "0", "1", "worktree"),
    ],
)
def test_requested_sha_is_refused_before_the_next_validation_or_tested_code(
    requested: str, cat_file_code: str, ancestor_code: str, forbidden_git_call: str, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    env.update(
        {
            "REQUESTED_SHA": requested,
            "CAT_FILE_CODE": cat_file_code,
            "ANCESTOR_CODE": ancestor_code,
            "GIT_LOG": str(tmp_path / "git.log"),
        }
    )
    stub = tmp_path / "bin"
    _stub_executable(
        stub,
        "git",
        'printf "%s\\n" "$*" >> "${GIT_LOG}"\n'
        'case "$1" in\n'
        '  cat-file) exit "${CAT_FILE_CODE}" ;;\n'
        '  merge-base) exit "${ANCESTOR_CODE}" ;;\n'
        '  worktree) exit 0 ;;\n'
        'esac\n'
        "exit 99\n",
    )
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    select = step_named("Check out the requested dev commit")
    result = _bash_step(select["run"], env, tmp_path)
    assert result.returncode != 0
    git_log = Path(env["GIT_LOG"])
    calls = git_log.read_text(encoding="utf-8") if git_log.exists() else ""
    assert forbidden_git_call not in calls
    assert not Path(env["E2E_SOURCE"]).joinpath("tested-code-ran").exists()
    assert select["env"] == {"REQUESTED_SHA": "${{ inputs.sha }}"}
    assert "${{" not in select["run"]


def test_valid_requested_sha_is_detached_into_the_tested_worktree(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    requested = "a" * 40
    env.update(
        {
            "REQUESTED_SHA": requested,
            "CAT_FILE_CODE": "0",
            "ANCESTOR_CODE": "0",
            "GIT_LOG": str(tmp_path / "git.log"),
        }
    )
    stub = tmp_path / "bin"
    _stub_executable(
        stub,
        "git",
        'printf "%s\\n" "$*" >> "${GIT_LOG}"\n'
        'case "$1" in\n'
        '  cat-file) exit 0 ;;\n'
        '  merge-base) exit 0 ;;\n'
        '  worktree) exit 0 ;;\n'
        'esac\n'
        "exit 99\n",
    )
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    result = _bash_step(step_named("Check out the requested dev commit")["run"], env, tmp_path)
    assert result.returncode == 0, result.stderr
    calls = Path(env["GIT_LOG"]).read_text(encoding="utf-8")
    assert f"cat-file -e {requested}^{{commit}}" in calls
    assert f"merge-base --is-ancestor {requested} origin/dev" in calls
    assert f"worktree add --detach {env['E2E_SOURCE']} {requested}" in calls


def test_install_raises_fd_soft_limit_before_uv_sync_and_nowhere_else() -> None:
    install = step_named("Install the locked environment and the native engine")["run"]
    assert "ulimit -S -n 65536 ||" in install
    assert 'ulimit -S -n "$(ulimit -H -n)"' in install
    assert install.index("ulimit -S -n 65536") < install.index("uv sync --locked --python 3.12")
    commands = [
        "uv sync --locked --python 3.12",
        'rustup toolchain install "${RUST_VERSION}" --profile minimal',
        "bash scripts/build/build_native_engine.sh",
        "uv run --locked --no-sync python -c 'import mobe._core.actors as a; print(a.ENGINE_ABI_VERSION)'",
    ]
    assert all(command in install for command in commands)
    for step in job()["steps"]:
        if step.get("name") != "Install the locked environment and the native engine":
            assert "ulimit" not in str(step.get("run", ""))


def test_run_environment_is_run_scoped_and_pins_the_requested_tree(tmp_path: Path) -> None:
    runner_temp = tmp_path / "runner temp"
    github_env = tmp_path / "runner-env"
    capture = tmp_path / "gate-env"
    stub = tmp_path / "bin"
    env = {
        "PATH": f"{stub}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_ENV": str(github_env),
        "CAPTURE": str(capture),
    }
    prepare = step_named("Prepare run-scoped directories")
    result = _bash_step(prepare["run"], env, tmp_path)
    assert result.returncode == 0, result.stderr
    env.update(line.split("=", 1) for line in github_env.read_text(encoding="utf-8").splitlines())
    base = runner_temp / "e2e-macos"
    source = base / "src"
    assert env["E2E_BASE"] == str(base)
    assert env["E2E_SOURCE"] == str(source)
    source.mkdir()

    _stub_executable(
        stub,
        "uv",
        'set -eu\n'
        'printf "%s\\n" "$MOBE_E2E_ROOT" "$MOBE_HOME" "$HARNESS_STATE_DIR" '
        '"$TMPDIR" "$CLAUDE_CONFIG_DIR" "$MOBE_E2E_EXPECT_SHA" > "$CAPTURE"\n'
        'mkdir -p "$MOBE_E2E_ROOT/diag"\n',
    )
    run = step_named(RUN_NAME)
    env.update(run["env"])
    assert env["MOBE_E2E_EXPECT_SHA"] == "${{ inputs.sha }}"
    assert env["MOBE_INIT_READY_TIMEOUT"] == "45"
    requested = "a" * 40
    env["MOBE_E2E_EXPECT_SHA"] = requested
    result = _bash_step(run["run"], env, tmp_path)
    assert result.returncode == 0, result.stderr
    paths = [base / name for name in ("root", "home", "state", "tmp", "claude")]
    assert capture.read_text(encoding="utf-8").splitlines() == [*map(str, paths), requested]
    assert all(path.stat().st_mode & 0o777 == 0o700 for path in (base, *paths))
    assert (base / "root" / "diag").is_dir()
    assert list(source.iterdir()) == []


def test_declared_sha_override_handles_a_dispatch_head_different_from_the_tested_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "tested-tree"
    tree.mkdir()
    subprocess.run(["git", "init", "-q", str(tree)], check=True, timeout=30)
    subprocess.run(
        ["git", "-C", str(tree), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-qm", "tested"],
        check=True,
        timeout=30,
    )
    head = subprocess.run(
        ["git", "-C", str(tree), "rev-parse", "HEAD"], check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()
    resolution = MOBEResolution(
        path=tmp_path / "mobe",
        source="tree .venv",
        src_dir=tree,
        tree_head=head,
    )
    monkeypatch.setenv("GITHUB_SHA", "b" * 40)
    monkeypatch.delenv("MOBE_E2E_EXPECT_SHA", raising=False)
    with pytest.raises(AssertionError, match="declared"):
        assert_tree_matches_declared_sha(resolution)
    monkeypatch.setenv("MOBE_E2E_EXPECT_SHA", head)
    assert_tree_matches_declared_sha(resolution)


@pytest.mark.parametrize("code", [0, 1, 2, 4, 130])
def test_run_step_records_gate_exit_code_through_tee(code: int, tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    stub = tmp_path / "bin"
    _stub_executable(
        stub,
        "uv",
        'echo "stub-gate args=$*"\n'
        'echo "stub-gate-stderr" >&2\n'
        'exit "${STUB_CODE}"\n',
    )
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    env["STUB_CODE"] = str(code)
    result = _bash_step(step_named(RUN_NAME)["run"], env, tmp_path)
    base = Path(env["E2E_BASE"])
    assert result.returncode == code
    assert (base / "gate.code").read_text(encoding="utf-8").strip() == str(code)
    log = (base / "gate.log").read_text(encoding="utf-8")
    assert "contract/e2e/run-isolated-gate.py E2E-007 E2E-011" in log
    assert "stub-gate-stderr" in log


def _string_constant(path: Path, name: str) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            value = ast.literal_eval(node.value)
            assert isinstance(value, str)
            return value
    raise AssertionError(f"missing {name} in {path}")


def _plant_scenario_sources(source: Path) -> None:
    destination = source / "contract" / "e2e"
    destination.mkdir(parents=True, exist_ok=True)
    for name in ("run-four-lark-adapters.py", "run-lark-app-onboarding.py"):
        (destination / name).write_text((ROOT / "contract" / "e2e" / name).read_text(encoding="utf-8"), encoding="utf-8")


def test_evidence_check_extracts_both_literal_markers_from_the_tested_tree(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    source = Path(env["E2E_SOURCE"])
    _plant_scenario_sources(source)
    capture = tmp_path / "capture"
    capture.mkdir()
    env["CAPTURE_DIR"] = str(capture)
    stub = tmp_path / "bin"
    _stub_executable(
        stub,
        "uv",
        'printf "%s" "$*" > "${CAPTURE_DIR}/args"\n'
        'printf "%s" "${E2E007_SECRET_MARKER}" > "${CAPTURE_DIR}/007"\n'
        'printf "%s" "${E2E011_STUB_APP_SECRET}" > "${CAPTURE_DIR}/011"\n',
    )
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    check = step_named("Check evidence for credentials and tokens")
    result = _bash_step(check["run"], env, tmp_path)
    assert result.returncode == 0, result.stderr
    assert (capture / "007").read_text(encoding="utf-8") == _string_constant(source / "contract/e2e/run-four-lark-adapters.py", "SECRET_MARKER")
    assert (capture / "011").read_text(encoding="utf-8") == _string_constant(source / "contract/e2e/run-lark-app-onboarding.py", "STUB_APP_SECRET")
    args = (capture / "args").read_text(encoding="utf-8")
    assert args.count("--literal-env") == 2
    assert "--literal-env E2E007_SECRET_MARKER" in args
    assert "--literal-env E2E011_STUB_APP_SECRET" in args
    assert f'{env["E2E_BASE"]}/root/diag' in args


@pytest.mark.parametrize(
    ("filename", "constant"),
    [("run-four-lark-adapters.py", "SECRET_MARKER"), ("run-lark-app-onboarding.py", "STUB_APP_SECRET")],
)
def test_evidence_check_fails_closed_when_a_marker_is_renamed(filename: str, constant: str, tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    source = Path(env["E2E_SOURCE"])
    _plant_scenario_sources(source)
    scenario = source / "contract" / "e2e" / filename
    scenario.write_text(scenario.read_text(encoding="utf-8").replace(f"{constant} =", f"RENAMED_{constant} =", 1), encoding="utf-8")
    capture = tmp_path / "capture"
    capture.mkdir()
    env["CAPTURE_DIR"] = str(capture)
    stub = tmp_path / "bin"
    _stub_executable(stub, "uv", 'touch "${CAPTURE_DIR}/checker-ran"\n')
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    result = _bash_step(step_named("Check evidence for credentials and tokens")["run"], env, tmp_path)
    assert result.returncode != 0
    assert not (capture / "checker-ran").exists()


def test_evidence_check_rejects_more_than_one_marker_line(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    source = Path(env["E2E_SOURCE"])
    _plant_scenario_sources(source)
    scenario = source / "contract/e2e/run-four-lark-adapters.py"
    original = scenario.read_text(encoding="utf-8")
    assignment = next(line for line in original.splitlines() if line.startswith("SECRET_MARKER ="))
    scenario.write_text(original.replace(assignment, assignment + "\n" + assignment, 1), encoding="utf-8")
    capture = tmp_path / "capture"
    capture.mkdir()
    env["CAPTURE_DIR"] = str(capture)
    stub = tmp_path / "bin"
    _stub_executable(stub, "uv", 'touch "${CAPTURE_DIR}/checker-ran"\n')
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    result = _bash_step(step_named("Check evidence for credentials and tokens")["run"], env, tmp_path)
    assert result.returncode != 0
    assert "exactly one line" in result.stdout
    assert not (capture / "checker-ran").exists()


def test_upload_follows_a_successful_evidence_check_only() -> None:
    check = step_named("Check evidence for credentials and tokens")
    assert check["if"] == "always() && (steps.gate.outcome == 'success' || steps.gate.outcome == 'failure')"
    (upload,) = [step for step in job()["steps"] if step.get("uses") == UPLOAD]
    assert upload["if"] == "always() && steps.evidence_check.outcome == 'success'"
    assert upload["with"] == {
        "name": "e2e-macos-isolated-evidence-${{ github.run_id }}-${{ github.run_attempt }}",
        "path": "${{ runner.temp }}/e2e-macos/root/diag",
        "if-no-files-found": "error",
        "retention-days": 5,
    }
    names = [step.get("name") for step in job()["steps"]]
    assert names.index(check["name"]) < names.index(upload["name"])


@pytest.mark.parametrize(
    ("code", "check", "verdict", "exit_zero"),
    [
        ("0", "success", "PASS", True),
        ("0", "failure", "PASS", False),
        ("1", "success", "FAIL", False),
        ("2", "success", "FAIL", False),
        ("4", "success", "INCOMPLETE", False),
        ("130", "success", "ABORTED", False),
        ("9", "success", "FAIL", False),
        (None, "skipped", "NOT-RUN", False),
    ],
)
def test_verdict_maps_exit_codes_and_fails_unless_pass_with_sanitised_evidence(
    code: str | None, check: str, verdict: str, exit_zero: bool, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    if code is not None:
        (Path(env["E2E_BASE"]) / "gate.code").write_text(code + "\n", encoding="utf-8")
    env["EVIDENCE_CHECK"] = check
    result = _bash_step(step_named("Verdict")["run"], env, tmp_path)
    assert (result.returncode == 0) is exit_zero
    summary = Path(env["GITHUB_STEP_SUMMARY"]).read_text(encoding="utf-8")
    assert f"## macOS isolated E2E {verdict}" in summary
    assert f"macOS isolated E2E {verdict}:" in result.stdout
    if check == "success":
        assert "evidence artifact: e2e-macos-isolated-evidence-101-1" in summary
    else:
        assert "no evidence was uploaded" in summary


def test_verdict_summary_contains_steps_and_only_the_first_red_result_per_scenario(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    base = Path(env["E2E_BASE"])
    (base / "gate.code").write_text("1\n", encoding="utf-8")
    diag = base / "root" / "diag"
    (diag / "steps.tsv").write_text("1\tE2E-007\t1\n", encoding="utf-8")
    (diag / "E2E-007.log").write_text("RESULT FAIL E2E-007 first\nRESULT FAIL E2E-007 second\n", encoding="utf-8")
    (diag / "E2E-011.log").write_text("RESULT BLOCKED E2E-011 preflight\nRESULT BLOCKED E2E-011 later\n", encoding="utf-8")
    env["EVIDENCE_CHECK"] = "success"
    result = _bash_step(step_named("Verdict")["run"], env, tmp_path)
    assert result.returncode != 0
    summary = Path(env["GITHUB_STEP_SUMMARY"]).read_text(encoding="utf-8")
    assert "1\tE2E-007\t1" in summary
    assert "RESULT FAIL E2E-007 first" in summary
    assert "RESULT FAIL E2E-007 second" not in summary
    assert "RESULT BLOCKED E2E-011 preflight" in summary
    assert "RESULT BLOCKED E2E-011 later" not in summary


def test_verdict_does_not_copy_raw_diagnostics_when_evidence_check_failed(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    base = Path(env["E2E_BASE"])
    (base / "gate.code").write_text("1\n", encoding="utf-8")
    diag = base / "root" / "diag"
    (diag / "steps.tsv").write_text("raw-step-that-must-stay-out\n", encoding="utf-8")
    (diag / "E2E-007.log").write_text("RESULT FAIL E2E-007 raw-result-that-must-stay-out\n", encoding="utf-8")
    env["EVIDENCE_CHECK"] = "failure"
    result = _bash_step(step_named("Verdict")["run"], env, tmp_path)
    assert result.returncode != 0
    summary = Path(env["GITHUB_STEP_SUMMARY"]).read_text(encoding="utf-8")
    assert "raw-step-that-must-stay-out" not in summary
    assert "raw-result-that-must-stay-out" not in summary
    assert "no evidence was uploaded" in summary


def test_every_step_after_the_run_survives_a_red_run_and_cleanup_is_last() -> None:
    steps = job()["steps"]
    names = [step.get("name") for step in steps]
    start = names.index(RUN_NAME)
    for step in steps[start + 1:]:
        assert str(step["if"]).startswith("always()")
    assert names[-1] == "Clean run-scoped state"
    assert steps[-1]["if"] == "always()"
    assert names[-2] == "Verdict"
    cleanup = steps[-1]["run"]
    assert "git worktree remove --force" in cleanup
    assert "git worktree prune" in cleanup
    assert 'rm -f "/tmp/mobe-e2e-trace-${GITHUB_RUN_ID}.tsv"' in cleanup
    assert "mobe-four-lark-*" in cleanup
    assert "mobe-e2e011-*" in cleanup


def test_no_run_step_receives_secret_values_on_its_command_line() -> None:
    for step in job()["steps"]:
        if isinstance(step.get("run"), str):
            assert secret_argv_offenders_in(step["run"], step.get("name", "?")) == []
            assert not re.search(r"(brew|npm|curl|wget)\b.*lark", step["run"])
