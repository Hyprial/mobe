"""The native conformance job selects its run and proves that it happened.

The counter-examples are the point: a run that did not happen, a skipped port
test and a BLOCKED verdict must each fail the job, and only a verified pull
request diff without an engine input may pass without a run. The BLOCKED
document comes from the suite's own ``decide``, not from a hand-written copy.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]


def load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


GATE = load("native_conformance_gate", "scripts/ci/native_conformance.py")
VERDICT = load("native_conformance_verdict", "conformance/actor_engine/support/verdict.py")
FREE_03 = "cases/lifecycle/test_free.py::test_free_03_module_import_keeps_gil_disabled"


def suite(tmp_path: Path, outcomes: dict[str, tuple[str, str]], backend: str = "native") -> Path:
    path = tmp_path / "verdict.json"
    path.write_text(json.dumps(asdict(VERDICT.decide(outcomes, backend=backend))), encoding="utf-8")
    return path


def port(tmp_path: Path, *children: str) -> Path:
    path = tmp_path / "port.xml"
    cases = "".join(f'<testcase name="t{index}">{child}</testcase>' for index, child in enumerate(children))
    path.write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>", encoding="utf-8")
    return path


PASSED = {"case": ("passed", "")}


def test_a_complete_green_run_passes(tmp_path, capsys):
    assert GATE.verify("true", suite(tmp_path, PASSED), port(tmp_path, "", "")) == 0
    assert "NATIVE_CONFORMANCE_PASS" in capsys.readouterr().out


def test_a_run_that_did_not_happen_fails(tmp_path, capsys):
    assert GATE.verify("true", tmp_path / "absent.json", tmp_path / "absent.xml") == 1
    output = capsys.readouterr().out
    assert "no readable verdict" in output and "no readable JUnit" in output
    assert GATE.verify("true", suite(tmp_path, {}), port(tmp_path, "")) == 1
    assert GATE.verify("true", suite(tmp_path, PASSED), port(tmp_path)) == 1
    assert "ran no test" in capsys.readouterr().out


def test_a_skipped_port_test_fails_and_is_named(tmp_path, capsys):
    assert GATE.verify("true", suite(tmp_path, PASSED), port(tmp_path, "", '<skipped message="x"/>')) == 1
    assert "1 engine port test(s) skipped: t1" in capsys.readouterr().out


def test_a_blocked_verdict_fails(tmp_path, capsys):
    verdict = suite(tmp_path, {**PASSED, FREE_03: ("blocked", "BLOCKED: no free-threaded interpreter")})
    assert json.loads(verdict.read_text(encoding="utf-8"))["verdict"] == "BLOCKED"
    assert GATE.verify("true", verdict, port(tmp_path, "")) == 1
    assert "'BLOCKED', not PASS" in capsys.readouterr().out


@pytest.mark.parametrize("child", ["<failure/>", "<error/>"])
def test_a_failed_port_test_fails(tmp_path, child):
    assert GATE.verify("true", suite(tmp_path, PASSED), port(tmp_path, child)) == 1


def test_a_failed_suite_or_another_backend_fails(tmp_path):
    good = port(tmp_path, "")
    assert GATE.verify("true", suite(tmp_path, {"case": ("failed", "x")}), good) == 1
    assert GATE.verify("true", suite(tmp_path, PASSED, backend="reference-abi"), good) == 1


def test_only_an_explicit_false_passes_without_a_run(tmp_path, capsys):
    absent = (tmp_path / "absent.json", tmp_path / "absent.xml")
    assert GATE.verify("false", *absent) == 0
    output = capsys.readouterr().out
    assert GATE.NOT_SELECTED in output and "NATIVE_CONFORMANCE_PASS" not in output
    for missing in ("", "False", "skipped"):
        assert GATE.verify(missing, *absent) == 1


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
        "crates/mobe-core/src/lib.rs",
        "conformance/actor_engine/conftest.py",
        "src/mobe/core/engine/port/engine.py",
        "tests/kernel/actors/port/test_port_keyed_actors.py",
        "uv.lock",
        ".github/workflows/gate.yml",
    ],
)
def test_an_engine_input_selects_the_run(tmp_path, merge, path):
    selected, reason = GATE.select(tmp_path, merge("docs/a.md", path), "pull_request")
    assert selected and path in reason


def test_unrelated_paths_do_not_select_the_run(tmp_path, merge):
    event = merge("docs/a.md", "gui/src/main.tsx", "src/mobe/core/engine_notes.py", "src/mobe/core/app/x.py")
    selected, reason = GATE.select(tmp_path, event, "pull_request")
    assert not selected and "4 changed path(s)" in reason


def test_pushes_and_unverifiable_comparisons_select_the_run(tmp_path, merge):
    event = merge("docs/a.md")
    for name in ("push", "workflow_dispatch", ""):
        assert GATE.select(tmp_path, event, name)[0]
    assert GATE.select(tmp_path, None, "pull_request")[0]
    event["pull_request"]["head"]["sha"] = "a" * 40
    assert GATE.select(tmp_path, event, "pull_request")[0]
    assert GATE.select(tmp_path / "nowhere", event, "pull_request")[0]


def test_every_declared_input_exists():
    assert [path for path in GATE.INPUT_FILES if not (ROOT / path).is_file()] == []
    assert [path for path in GATE.INPUT_PREFIXES if not (ROOT / path).is_dir()] == []


def test_the_scope_command_writes_the_step_output(tmp_path):
    output = tmp_path / "output"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci/native_conformance.py"), "scope"],
        env={"GITHUB_EVENT_NAME": "push", "GITHUB_OUTPUT": str(output)},
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text(encoding="utf-8") == "selected=true\n"


def steps(workflow: str, job: str) -> list[dict]:
    document = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    entry = document["jobs"][job]
    assert "if" not in entry and "needs" not in entry
    return entry["steps"]


CACHE_STEPS = [
    "Remove our own crates before saving free-threaded Rust dependencies",
    "Save free-threaded Rust dependencies",
    "Remove our own crates before saving conformance Rust dependencies",
    "Save conformance Rust dependencies",
]


def verify_step(entries: list[dict], after_verify: list[str]) -> dict:
    """The verify step: no condition, after all work, before only the named steps."""
    work = [step for step in entries if "scripts/build" in step.get("run", "") or " pytest " in step.get("run", "")]
    (verify,) = [step for step in entries if "native_conformance.py verify" in step.get("run", "")]
    position = entries.index(verify)
    assert "if" not in verify, "the verify step has a condition"
    assert all(entries.index(step) < position for step in work), "the verify step runs before the work"
    assert [step.get("name") for step in entries[position + 1 :]] == after_verify, "other steps follow the verify step"
    assert not any("continue-on-error" in step for step in entries), "a step may fail unseen"
    return verify


@pytest.mark.parametrize(
    ("workflow", "job", "condition", "after_verify"),
    [
        ("gate.yml", "native-conformance", "steps.scope.outputs.selected == 'true'", CACHE_STEPS),
        ("nightly-full.yml", "nightly-conformance", None, []),
    ],
)
def test_both_workflows_run_the_suite_and_always_verify(workflow, job, condition, after_verify):
    """Only the named cache steps may follow the verify step, which has no condition."""
    entries = steps(workflow, job)
    named = {step["name"]: step for step in entries if "name" in step}
    work = [step for step in entries if "scripts/build" in step.get("run", "") or " pytest " in step.get("run", "")]
    assert len(work) == 3
    assert all(step.get("if") == condition for step in work)
    build = named["Build both conformance engines"]["run"].splitlines()
    assert [line.split("build_native_engine.sh ")[1] for line in build if "build_native_engine.sh" in line] == [
        "--free-threaded --conformance", "--conformance",
    ]
    assert "--actor-backend=native" in named["Run the conformance suite on native"]["run"]
    verify = verify_step(entries, after_verify)
    assert ("--selected true" in verify["run"]) == (condition is None)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda entries, verify: entries.append({"name": "Another step", "run": "true"}), "other steps follow"),
        (lambda entries, verify: entries.insert(entries.index(verify) + 1, {"run": "true"}), "other steps follow"),
        (lambda entries, verify: verify.update({"if": "always()"}), "has a condition"),
        (lambda entries, verify: entries.insert(0, entries.pop(entries.index(verify))), "before the work"),
        (lambda entries, verify: entries[-1].update({"continue-on-error": True}), "fail unseen"),
    ],
)
def test_a_weaker_verify_step_is_reported(mutate, message):
    entries = steps("gate.yml", "native-conformance")
    mutate(entries, verify_step(entries, CACHE_STEPS))
    with pytest.raises(AssertionError, match=message):
        verify_step(entries, CACHE_STEPS)
