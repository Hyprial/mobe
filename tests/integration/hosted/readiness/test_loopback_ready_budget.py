"""The loopback check of real programs in terminals: what passes, what fails, and that it always cleans up.

The daemon, the clock and the model are stand-ins here; no program is started.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import pytest

from mobe.core.runtime.harness.runtime.ports import HarnessStatusProjection

RUNNER = Path(__file__).resolve().parents[4] / "contract/e2e/run-real-harness-loopback.py"


class Clock:
    seconds = 0.0

    def monotonic(self) -> float:
        return self.seconds

    def sleep(self, seconds: float) -> None:
        self.seconds += seconds


class Daemon:
    """Answers like a daemon whose one Agent replies to every message, unless told otherwise."""

    def __init__(self, provider: Any, *, replies: bool = True, session_after: str = "s1", reads_again: bool = True):
        self.provider, self.answers = provider, 0 if not replies else 2 if reads_again else 1
        self.inbox: list[dict[str, Any]] = []
        self.sent = 0
        self.sessions = ["s1", session_after]
        self.events: list[Any] = []
        self.env: dict[str, str] = {"MOBE_HOME": "home"}
        self.root = Path("/nonexistent")

    def start(self) -> None:
        self.events.append("start")

    def stop(self) -> None:
        self.events.append("stop")

    def wait_stopped(self) -> None:
        self.events.append("stopped")

    def command(self, *args: str, **_kwargs: Any) -> dict[str, Any]:
        self.events.append(args)
        if args[:2] == ("message", "send"):
            self.sent += 1
            request = f"request-{self.sent}"
            if self.sent <= self.answers:
                self.inbox.append({
                    "messageId": str(uuid5(NAMESPACE_URL, f"mobe:reply:{request}")),
                    "conversationId": args[args.index("--conversation") + 1],
                    "summary": args[-2].rsplit(" ", 1)[-1],
                })
            return {"ok": True, "messageId": request}
        if args[:2] == ("message", "ack"):
            self.inbox = [row for row in self.inbox if row["messageId"] not in args]
            return {"acknowledged": True}
        return {"ok": True, "running": True}

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "agent.model.status":
            return {"cell": {"revision": 3}}
        return {"messages": list(self.inbox) if params["actor"] == "driver" else []}

    def ps(self) -> dict[str, Any]:
        program = HarnessStatusProjection(
            version=1, harness_id="pi:worker-pi", runtime="pi", name="worker-pi", running=True, pid=71
        )
        return {"connectors": [program.to_payload()]}

    def desired(self) -> dict[str, Any]:
        session = self.sessions[min(self.events.count("start"), 2) - 1]
        return {"providers": [{"provider": "pi", "name": "worker-pi", "sessionRef": session}]}


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Any:
    spec = importlib.util.spec_from_file_location("loopback_check", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    monkeypatch.setattr(sys, "path", list(sys.path))
    spec.loader.exec_module(module)
    monkeypatch.setattr(sys.modules["_terminal_agents"], "time", Clock())
    monkeypatch.setattr(sys.modules["_terminal_agents"], "git_workspace", lambda _path: None)
    monkeypatch.setattr(module, "missing_programs", lambda _names: [])
    monkeypatch.setattr(module, "mobe_executable", lambda: Path("mobe-test"))
    monkeypatch.setattr(module, "stage_private_hc", lambda _daemon: True)
    monkeypatch.setattr(module, "stop_agents", lambda daemon: daemon.events.append("stop-agents"))
    monkeypatch.setattr(module, "end_private_hc", lambda daemon: daemon.events.append("hc-ended"))
    return module


def _use(runner: Any, monkeypatch: pytest.MonkeyPatch, **behaviour: Any) -> Daemon:
    provider = SimpleNamespace(requests=[], request_bodies=[])
    daemon = Daemon(provider, **behaviour)
    model = SimpleNamespace(provider=provider)
    monkeypatch.setattr(runner, "model_under_test", lambda _daemon, scripted: nullcontext(model))
    monkeypatch.setattr(runner, "IsolatedDaemon", lambda *_args: daemon)
    monkeypatch.setattr(sys.modules["_terminal_agents"], "desired_state_document", lambda _root: daemon.desired())
    return daemon


def test_a_reply_and_a_kept_session_over_a_restart_pass(
    runner: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    daemon = _use(runner, monkeypatch)
    assert runner.main(["--harness", "pi"]) == 0
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert [row["harness"] for row in result["scenarios"]] == ["pi"]
    configure = next(event for event in daemon.events if event[:3] == ("agent", "model", "configure"))
    assert configure[configure.index("--cell-revision") + 1] == "3"
    start = next(event for event in daemon.events if event[:2] == ("agent", "start"))
    assert "--provider" not in start and "--headless" not in start
    assert daemon.events[-4:] == ["stop-agents", "stop", "stopped", "hc-ended"]


@pytest.mark.parametrize(
    ("behaviour", "message"),
    [
        ({"replies": False}, r"budget 180\.00s\): worker-pi to answer loopback-worker-pi-FIRST"),
        ({"session_after": "s2"}, "changed its session over a daemon restart"),
        ({"reads_again": False}, "worker-pi to answer loopback-worker-pi-SECOND"),
    ],
    ids=["no-reply", "new-session", "silent-after-restart"],
)
def test_a_failure_is_reported_with_diagnostics_and_cleaned_up(
    runner: Any, monkeypatch: pytest.MonkeyPatch, behaviour: dict[str, Any], message: str
) -> None:
    daemon = _use(runner, monkeypatch, **behaviour)
    with pytest.raises(AssertionError, match=message) as caught:
        runner.main(["--harness", "pi"])
    assert any("loopback diagnostics:" in note for note in caught.value.__notes__)
    assert daemon.events[-4:] == ["stop-agents", "stop", "stopped", "hc-ended"]


def test_a_missing_program_or_magpie_is_blocked_and_not_a_pass(
    runner: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(runner, "missing_programs", lambda names: list(names))
    assert runner.main([]) == 2
    assert "RESULT BLOCKED loopback programs missing from PATH: pi, codex, claude" in capsys.readouterr().err

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise runner.ModelPrerequisite("missing executable: MOBE_E2E_MAGPIE")

    monkeypatch.setattr(runner, "missing_programs", lambda _names: [])
    _use(runner, monkeypatch)
    monkeypatch.setattr(runner, "model_under_test", refuse)
    assert runner.main(["--harness", "pi"]) == 2
    assert "RESULT BLOCKED loopback-pi missing executable: MOBE_E2E_MAGPIE" in capsys.readouterr().err
