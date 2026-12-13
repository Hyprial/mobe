# Decisions (2026-12-08):
# - The credentialed E2E-004 workflow is pinned by shape (trigger, dev guard,
#   environment, the single registered runner label lark-e2e, single
#   uncancelled concurrency group,
#   read-only token, credentials only where they are needed) and by
#   behaviour: the run step and the verdict step are executed with bash as
#   GitHub runs them (-eo pipefail), with a stub uv in place of the runner.
"""The e2e-lark-credentialed workflow: shape, exit-code recording, verdict."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.support.ci.ci_workflow_policy import (
    relaxed_gate_steps,
    runner_jobs_in,
    secret_argv_offenders_in,
    unpinned_uses_offenders_in,
)
from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy

WORKFLOW = "e2e-lark-credentialed.yml"
CHECKOUT = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_UV = "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d"
UPLOAD = "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"
RUN_SECRETS = {
    "MOBE_E2E_LARK_APP_ID": "${{ secrets.MOBE_E2E_LARK_APP_ID }}",
    "MOBE_E2E_LARK_APP_SECRET": "${{ secrets.MOBE_E2E_LARK_APP_SECRET }}",
    "MOBE_E2E_LARK_CHAT_ID": "${{ vars.MOBE_E2E_LARK_CHAT_ID }}",
    "MOBE_E2E_LARK_CLI": "${{ vars.MOBE_E2E_LARK_CLI }}",
}
CHECK_SECRETS = {
    "MOBE_E2E_LARK_APP_SECRET": "${{ secrets.MOBE_E2E_LARK_APP_SECRET }}",
    "MOBE_E2E_LARK_CHAT_ID": "${{ vars.MOBE_E2E_LARK_CHAT_ID }}",
}


def workflow_path() -> Path:
    return policy.gate_path().parent / WORKFLOW


def document() -> dict[str, Any]:
    return scope.tree_documents()[WORKFLOW]


def job() -> dict[str, Any]:
    (only,) = policy.jobs_of(document()).values()
    return only


def step_named(name: str) -> dict[str, Any]:
    (found,) = [step for step in job()["steps"] if step.get("name") == name]
    return found


def test_manual_dev_only_environment_gated_and_read_only() -> None:
    workflow = document()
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
        "group": "e2e-lark-credentialed",
        "cancel-in-progress": False,
    }
    assert not {"env", "secrets"} & workflow.keys()
    current = job()
    assert current["if"] == "github.ref == 'refs/heads/dev'"
    assert current["environment"] == "lark-e2e"
    assert current["runs-on"] == "lark-e2e"
    assert 0 < current["timeout-minutes"] <= 90
    assert not {"permissions", "env", "secrets", "continue-on-error"} & current.keys()


def test_actions_are_the_pinned_gate_actions_without_kept_credentials() -> None:
    steps = job()["steps"]
    assert steps[0]["uses"] == CHECKOUT
    assert steps[0]["with"] == {"persist-credentials": False, "fetch-depth": 0}
    uses = [step["uses"] for step in steps if "uses" in step]
    assert uses == [CHECKOUT, SETUP_UV, UPLOAD]
    text = workflow_path().read_text(encoding="utf-8")
    assert unpinned_uses_offenders_in(text, WORKFLOW) == []
    assert relaxed_gate_steps(runner_jobs_in(text, workflow_path())) == []
    assert policy.relaxed_gate_surfaces(text, WORKFLOW) == []
    assert scope.gate_scope_offenders(scope.tree_documents()) == []


def test_credentials_reach_only_the_run_and_the_evidence_check() -> None:
    run = step_named("E2E-004 Feishu roundtrip")
    check = step_named("Check evidence for credentials and tokens")
    assert run["env"] == RUN_SECRETS
    assert check["env"] == CHECK_SECRETS
    for step in job()["steps"]:
        if step.get("name") in {run["name"], check["name"]}:
            continue
        assert "secrets." not in str(step)
        assert "vars." not in str(step)
    for step in job()["steps"]:
        if isinstance(step.get("run"), str):
            assert secret_argv_offenders_in(step["run"], step.get("name", "?")) == []
    assert "lark-cli" not in run["run"]
    assert not any(
        re.search(r"(brew|npm|curl|wget)\b.*lark", str(step.get("run", "")))
        for step in job()["steps"]
    )


def test_requested_sha_is_refused_unless_full_hex_and_on_dev() -> None:
    select = step_named("Check out the requested dev commit")
    assert select["env"] == {"REQUESTED_SHA": "${{ inputs.sha }}"}
    script = select["run"]
    assert "^[0-9a-f]{40}$" in script
    assert 'git merge-base --is-ancestor "${REQUESTED_SHA}" origin/dev' in script
    assert 'git worktree add --detach "${E2E_SOURCE}" "${REQUESTED_SHA}"' in script
    assert "${{" not in script


def test_upload_follows_a_successful_evidence_check_only() -> None:
    check = step_named("Check evidence for credentials and tokens")
    assert "scripts/ci/check_e2e_evidence.py" in check["run"]
    assert "--literal-env MOBE_E2E_LARK_APP_SECRET" in check["run"]
    assert "--literal-env MOBE_E2E_LARK_CHAT_ID" in check["run"]
    (upload,) = [step for step in job()["steps"] if step.get("uses") == UPLOAD]
    assert upload["if"] == "always() && steps.evidence_check.outcome == 'success'"
    assert upload["with"]["if-no-files-found"] == "error"
    assert 0 < upload["with"]["retention-days"] <= 7
    names = [step.get("name") for step in job()["steps"]]
    assert names.index(check["name"]) < names.index(upload["name"])


def test_every_step_after_the_run_survives_a_red_run_and_cleanup_is_last() -> None:
    steps = job()["steps"]
    names = [step.get("name") for step in steps]
    start = names.index("E2E-004 Feishu roundtrip")
    for step in steps[start + 1:]:
        assert str(step["if"]).startswith("always()")
    assert names[-1] == "Clean run-scoped state"
    assert steps[-1]["if"] == "always()"
    assert names[-2] == "Verdict"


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
    base = tmp_path / "lark-e2e"
    source = base / "src"
    (base / "evidence").mkdir(parents=True)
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


@pytest.mark.parametrize("code", [0, 1, 2, 7])
def test_run_step_records_the_runner_exit_code_through_tee(
    code: int, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "uv").write_text(
        "#!/usr/bin/env bash\n"
        'echo "stub-runner args=$*"\n'
        'echo "stub-runner-stderr" >&2\n'
        'exit "${STUB_CODE}"\n',
        encoding="utf-8",
    )
    (stub / "uv").chmod(0o755)
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    env["STUB_CODE"] = str(code)
    result = _bash_step(step_named("E2E-004 Feishu roundtrip")["run"], env, tmp_path)
    base = Path(env["E2E_BASE"])
    assert result.returncode == code
    assert (base / "E2E-004.code").read_text(encoding="utf-8").strip() == str(code)
    log = (base / "evidence" / "E2E-004.log").read_text(encoding="utf-8")
    assert "contract/e2e/run-feishu-roundtrip.py" in log
    assert "stub-runner-stderr" in log


def test_run_step_keeps_only_the_named_preserved_evidence(tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "uv").write_text(
        "#!/usr/bin/env bash\n"
        'tree="${MOBE_E2E_ROOT}/artifacts/E2E-004"\n'
        'mkdir -p "${tree}/home/secrets" "${tree}/outbound-daemon/home/secrets"\n'
        'echo "{}" > "${tree}/evidence.ndjson"\n'
        'echo "out" > "${tree}/gateway-1.stdout"\n'
        'echo "{}" > "${tree}/outbound-daemon/home/secrets/lark-mobe-e2e.json"\n'
        "exit 1\n",
        encoding="utf-8",
    )
    (stub / "uv").chmod(0o755)
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    result = _bash_step(step_named("E2E-004 Feishu roundtrip")["run"], env, tmp_path)
    assert result.returncode == 1
    evidence = Path(env["E2E_BASE"]) / "evidence"
    kept = sorted(path.relative_to(evidence).as_posix() for path in evidence.rglob("*") if path.is_file())
    assert kept == ["E2E-004.log", "preserved/evidence.ndjson", "preserved/gateway-1.stdout"]


@pytest.mark.parametrize(
    ("code", "check", "verdict", "exit_zero"),
    [
        ("0", "success", "PASS", True),
        ("0", "failure", "PASS", False),
        ("1", "success", "FAIL", False),
        ("2", "success", "BLOCKED", False),
        ("9", "success", "FAIL", False),
        (None, "skipped", "NOT-RUN", False),
    ],
)
def test_verdict_maps_exit_codes_and_fails_unless_pass(
    code: str | None, check: str, verdict: str, exit_zero: bool, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    if code is not None:
        (Path(env["E2E_BASE"]) / "E2E-004.code").write_text(code + "\n", encoding="utf-8")
    env["EVIDENCE_CHECK"] = check
    result = _bash_step(step_named("Verdict")["run"], env, tmp_path)
    assert (result.returncode == 0) is exit_zero
    summary = Path(env["GITHUB_STEP_SUMMARY"]).read_text(encoding="utf-8")
    assert f"## E2E-004 {verdict}" in summary
    assert f"E2E-004 {verdict}:" in result.stdout
    if check == "success":
        assert "evidence artifact: e2e-004-evidence-101-1" in summary
    else:
        assert "no evidence was uploaded" in summary


def test_run_name_titles_the_exact_candidate_for_nightly_evidence() -> None:
    """Gap 1 (D6): the promoter matches E2E evidence by display_title."""

    assert document()["run-name"] == "E2E Lark credentialed ${{ inputs.sha }}"
