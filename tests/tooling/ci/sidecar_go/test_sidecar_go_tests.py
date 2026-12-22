"""The sidecar-go job selects its run from changed paths and proves it ran.

The counter-examples are the point: a run that did not happen, a failed or
empty Go test output, or an unrecognized selection value must fail verify,
and only a verified pull request diff without a sidecar or contract input
may pass without running Go tests.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = ROOT / "scripts/ci/sidecar_go_tests.py"
GATE_PATH = ROOT / ".github/workflows/gate.yml"

VALID_GO_TEST_OUTPUT = "\n".join(
    [
        "ok  \texample.invalid/mobe/sidecar/mobe-tailcat/internal/membership\t1.234s",
        "ok  \texample.invalid/mobe/sidecar/mobe-tailcat/internal/membership/boundtest\t2.345s",
        "ok  \texample.invalid/mobe/sidecar/mobe-tailcat/internal/membership/decisiontest\t3.456s",
        "ok  \texample.invalid/mobe/sidecar/mobe-tailcat/internal/proto\t0.567s",
    ]
) + "\n"


@pytest.fixture(scope="module")
def gate():
    assert SCRIPT_PATH.is_file(), f"missing selector/verifier script: {SCRIPT_PATH}"
    spec = importlib.util.spec_from_file_location("sidecar_go_tests_gate", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sidecar_go_tests_gate"] = module
    spec.loader.exec_module(module)
    return module


def write_output(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "sidecar-go.out"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_complete_green_run_passes(gate, tmp_path, capsys):
    assert gate.verify("true", write_output(tmp_path, VALID_GO_TEST_OUTPUT)) == 0
    assert "SIDECAR_GO_TESTS_PASS" in capsys.readouterr().out


def test_a_run_that_did_not_happen_fails(gate, tmp_path, capsys):
    assert gate.verify("true", tmp_path / "absent.out") == 1
    assert "no readable Go test output" in capsys.readouterr().out
    assert gate.verify("true", write_output(tmp_path, "")) == 1
    assert "no passing Go test packages" in capsys.readouterr().out


def test_a_failed_or_incomplete_go_test_run_fails(gate, tmp_path):
    failed = VALID_GO_TEST_OUTPUT + "FAIL\texample.invalid/mobe/sidecar/mobe-tailcat/internal/proto\t0.100s\n"
    assert gate.verify("true", write_output(tmp_path, failed)) == 1

    no_proto = "\n".join(line for line in VALID_GO_TEST_OUTPUT.splitlines() if "/internal/proto" not in line) + "\n"
    assert gate.verify("true", write_output(tmp_path, no_proto)) == 1

    no_membership = (
        "\n".join(line for line in VALID_GO_TEST_OUTPUT.splitlines() if not line.endswith("internal/membership\t1.234s"))
        + "\n"
    )
    assert gate.verify("true", write_output(tmp_path, no_membership)) == 1

    no_subpackages = (
        "ok  \texample.invalid/mobe/sidecar/mobe-tailcat/internal/membership\t1.234s\n"
        "ok  \texample.invalid/mobe/sidecar/mobe-tailcat/internal/proto\t0.567s\n"
    )
    assert gate.verify("true", write_output(tmp_path, no_subpackages)) == 1

    no_tests_to_run = VALID_GO_TEST_OUTPUT.replace("0.567s", "0.001s [no tests to run]")
    assert gate.verify("true", write_output(tmp_path, no_tests_to_run)) == 1

    no_test_files = VALID_GO_TEST_OUTPUT.replace(
        "ok  \texample.invalid/mobe/sidecar/mobe-tailcat/internal/proto\t0.567s",
        "?   \texample.invalid/mobe/sidecar/mobe-tailcat/internal/proto\t[no test files]",
    )
    assert gate.verify("true", write_output(tmp_path, no_test_files)) == 1


def test_only_an_explicit_false_passes_without_a_run(gate, tmp_path, capsys):
    absent = tmp_path / "absent.out"
    assert gate.verify("false", absent) == 0
    output = capsys.readouterr().out
    assert gate.NOT_SELECTED in output and "SIDECAR_GO_TESTS_PASS" not in output
    for invalid in ("", "False", "skipped"):
        assert gate.verify(invalid, absent) == 1


@pytest.fixture
def merge(tmp_path):
    """Build a two-parent pull request merge that changes the given paths."""

    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    def build(*paths: str) -> dict[str, object]:
        git("init", "-q", "-b", "dev")
        (tmp_path / "seed").write_text("seed", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "seed")
        git("switch", "-qc", "topic")
        for path in paths:
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("changed", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", "topic")
        head = git("rev-parse", "HEAD")
        git("switch", "-q", "dev")
        git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        return {"pull_request": {"base": {"ref": "dev"}, "head": {"sha": head}}}

    return build


@pytest.mark.parametrize(
    "path",
    [
        "sidecar/mobe-tailcat/internal/membership/store.go",
        "sidecar/mobe-tailcat/internal/proto/message.go",
        "sidecar/mobe-tailcat/go.mod",
        "contract/sidecar-tailcat/README.md",
        "contract/sidecar-tailcat/dm-roster.md",
        ".github/workflows/gate.yml",
        "scripts/ci/sidecar_go_tests.py",
        "scripts/ci/docs_only.py",
        "scripts/git_environment.py",
    ],
)
def test_a_sidecar_or_contract_input_selects_the_run(gate, tmp_path, merge, path):
    selected, reason = gate.select(tmp_path, merge("docs/a.md", path), "pull_request")
    assert selected and path in reason


def test_unrelated_paths_do_not_select_the_run(gate, tmp_path, merge):
    event = merge(
        "docs/a.md",
        "gui/src/main.tsx",
        "src/mobe/core/app/x.py",
        "contract/daemon-request/README.md",
        "sidecar/other-tool/main.go",
    )
    selected, reason = gate.select(tmp_path, event, "pull_request")
    assert not selected and "5 changed path(s)" in reason


def test_pushes_and_unverifiable_comparisons_select_the_run(gate, tmp_path, merge):
    event = merge("docs/a.md")
    for name in ("push", "workflow_dispatch", ""):
        assert gate.select(tmp_path, event, name)[0]
    assert gate.select(tmp_path, None, "pull_request")[0]
    event["pull_request"]["head"]["sha"] = "a" * 40
    assert gate.select(tmp_path, event, "pull_request")[0]
    assert gate.select(tmp_path / "nowhere", event, "pull_request")[0]


def test_every_declared_input_exists(gate):
    assert [path for path in gate.INPUT_FILES if not (ROOT / path).is_file()] == []
    assert [path for path in gate.INPUT_PREFIXES if not (ROOT / path).is_dir()] == []


def test_the_scope_command_writes_the_step_output(gate, tmp_path):
    output = tmp_path / "output"
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "scope"],
        env={"GITHUB_EVENT_NAME": "push", "GITHUB_OUTPUT": str(output)},
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text(encoding="utf-8") == "selected=true\n"


def test_gate_workflow_wires_sidecar_go_job_and_summary():
    document = yaml.safe_load(GATE_PATH.read_text(encoding="utf-8"))
    jobs = document["jobs"]
    assert "sidecar-go" in jobs
    job = jobs["sidecar-go"]
    assert job["runs-on"] == "ubuntu-latest"
    assert "if" not in job and "needs" not in job and "continue-on-error" not in job
    assert "permissions" not in job

    steps = job["steps"]
    setup_go = next(step for step in steps if str(step.get("uses", "")).startswith("actions/setup-go@"))
    assert setup_go["uses"] == "actions/setup-go@924ae3a1cded613372ab5595356fb5720e22ba16"
    assert setup_go["if"] == "steps.scope.outputs.selected == 'true'"
    assert setup_go["with"] == {
        "go-version-file": "sidecar/mobe-tailcat/go.mod",
        "cache": False,
    }

    run_step = next(step for step in steps if step.get("name") == "Run the sidecar membership and protocol Go tests")
    assert run_step["if"] == "steps.scope.outputs.selected == 'true'"
    assert run_step["env"]["GOTOOLCHAIN"] == "local"
    assert run_step["env"]["GOFLAGS"] == "-mod=readonly"
    assert "cd sidecar/mobe-tailcat" in run_step["run"]
    assert "go test ./internal/membership/... ./internal/proto" in run_step["run"]

    last = steps[-1]
    assert "if" not in last and "sidecar_go_tests.py verify" in last["run"]

    gate_job = jobs["gate"]
    assert "sidecar-go" in gate_job["needs"]
    assert gate_job["steps"][0]["env"]["SIDECAR_GO"] == "${{ needs.sidecar-go.result }}"
    assert 'test "${SIDECAR_GO}" = success' in gate_job["steps"][0]["run"]
