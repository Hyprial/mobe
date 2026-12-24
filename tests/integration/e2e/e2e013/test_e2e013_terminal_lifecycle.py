"""E2E-013: starting with a saved model, ``kill -9``, and where Pi's session files are; no program is started.

The daemon is a stand-in that behaves like the product: after ``kill -9`` the Agent
is not running, its session stays saved, and the next message starts it again.
"""

from __future__ import annotations

import importlib.util
import signal
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCENARIO = ROOT / "contract" / "e2e" / "run-all-harness-lifecycle.py"


@pytest.fixture
def scenario(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(SCENARIO.parent))
    spec = importlib.util.spec_from_file_location("e2e013_under_test", SCENARIO)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


class Daemon:
    """One Pi Agent. A test changes what happens when the next message arrives."""

    def __init__(self, *, dies: bool = True, answers: bool = True, session_after: str = "s1", pid_after: int = 72):
        self.dies, self.answers, self.session_after, self.pid_after = dies, answers, session_after, pid_after
        self.running, self.pid, self.session = True, 71, "s1"

    def row(self) -> dict[str, Any]:
        return {"running": self.running, "pid": self.pid if self.running else None}

    def kill(self, pid: int, sent: int) -> None:
        assert (pid, sent) == (71, signal.SIGKILL)
        self.running = not self.dies

    def message(self, prompt: str) -> str:
        if not self.answers:
            raise AssertionError("timed out")
        self.running, self.pid, self.session = True, self.pid_after, self.session_after
        return prompt.split("exactly ")[1].split(" ")[0]

    @staticmethod
    def wait(read: Any, accept: Any, *, timeout: float) -> Any:
        value = read()
        if not accept(value):
            raise AssertionError(f"timed out after {timeout}")
        return value


def _liveness(scenario: Any, monkeypatch: pytest.MonkeyPatch, daemon: Daemon) -> dict[str, str]:
    monkeypatch.setattr(scenario, "connector_row", lambda *_args: daemon.row())
    monkeypatch.setattr(scenario, "desired_entry", lambda *_args: {"sessionRef": daemon.session})
    monkeypatch.setattr(scenario, "roundtrip", lambda *_args, prompt, **_kwargs: daemon.message(prompt))
    monkeypatch.setattr(scenario, "os", SimpleNamespace(kill=daemon.kill))
    report = scenario.Report()
    case = scenario.HarnessCase("pi", "e2e013-pi", "e2e013p", Path("/work"), (), "OK")
    scenario.run_liveness_phase(daemon, Path("/root"), case, report)
    assert [result.check for result in report.results] == list(scenario.LIVENESS_CHECKS)
    return {result.check.removeprefix("liveness."): result.status for result in report.results}


def test_the_next_message_starts_a_killed_program_in_the_same_session(
    scenario: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert set(_liveness(scenario, monkeypatch, Daemon()).values()) == {"PASS"}


@pytest.mark.parametrize(
    ("behaviour", "failed"),
    [
        ({"dies": False}, "stopped"),
        ({"answers": False}, "next-message-answered"),
        ({"session_after": "s2"}, "same-session-new-process"),
        ({"pid_after": 71}, "same-session-new-process"),
    ],
    ids=["still-running", "no-answer", "new-session", "same-process"],
)
def test_every_other_outcome_of_a_kill_is_a_failure(
    scenario: Any, monkeypatch: pytest.MonkeyPatch, behaviour: dict[str, Any], failed: str
) -> None:
    statuses = _liveness(scenario, monkeypatch, Daemon(**behaviour))
    assert [check for check, status in statuses.items() if status == "FAIL"] == [failed]


def test_a_start_saves_program_and_model_first(scenario: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(scenario, "configure_model", lambda _daemon, *args: calls.append(args))

    def run_cli(_daemon: Any, *args: str) -> tuple[int, dict[str, Any], str]:
        calls.append(args)
        return 0, {"ok": True}, ""

    monkeypatch.setattr(scenario, "run_cli", run_cli)
    started = scenario.start_worker(
        None, scenario.Report(), harness="pi", name="worker", nickname=None, cwd=tmp_path, args=("--approve",),
        check="launch", model="provider/model",
    )
    assert started == {"ok": True}
    assert calls == [
        ("pi", "worker", "provider/model"),
        ("agent", "start", "pi", "--name", "worker", "--cwd", str(tmp_path), "--json", "--", "--approve"),
    ]


def test_only_pi_session_files_of_the_test_home_are_transcripts(scenario: Any, tmp_path: Path) -> None:
    pi = tmp_path / "home/agents/one/sessions/--work--/1_a.jsonl"
    codex = tmp_path / "home/agents/two/sessions/2026/rollout-1.jsonl"
    log = tmp_path / "state/logs/daemon.jsonl"
    for path in (pi, codex, log):
        path.parent.mkdir(parents=True)
        path.write_text("{}\n")
    assert scenario.pi_transcripts(tmp_path) == [pi]


def test_the_skill_word_is_only_in_the_project_of_pi(scenario: Any, tmp_path: Path) -> None:
    token = scenario.write_probe_skill(tmp_path)
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert files == [tmp_path / ".pi/skills/e2e013-cfgprobe/SKILL.md"]
    assert token in files[0].read_text(encoding="utf-8")
