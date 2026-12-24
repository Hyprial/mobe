"""E2E-006: the checks of one Agent in a terminal, with a stand-in daemon and no program started."""

from __future__ import annotations

import importlib.util
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCENARIOS = ROOT / "contract" / "e2e"
RUNNER = SCENARIOS / "run-resident-providers.py"


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(SCENARIOS))
    spec = importlib.util.spec_from_file_location("e2e006_under_test", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def checks(runner: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    module = sys.modules["_terminal_checks"]
    seconds = [0.0]
    clock = SimpleNamespace(
        monotonic=lambda: seconds[0], sleep=lambda step: seconds.__setitem__(0, seconds[0] + step)
    )
    monkeypatch.setattr(sys.modules["_terminal_agents"], "time", clock)
    return module


class Inbox:
    """A daemon with one message and the answers a test gives it."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = list(replies)
        self.acknowledged: list[str] = []

    def command(self, *args: str, **_kwargs: Any) -> dict[str, Any]:
        if args[:2] == ("message", "send"):
            return {"ok": True, "messageId": "request"}
        self.acknowledged.append(args[4])
        return {"acknowledged": True}

    def request(self, _method: str, _params: dict[str, Any]) -> dict[str, Any]:
        return {"messages": self.replies}


REPLY_ID = str(uuid5(NAMESPACE_URL, "mobe:reply:request"))


def _reply(message_id: str = REPLY_ID, conversation: str = "c1") -> dict[str, Any]:
    return {"messageId": message_id, "conversationId": conversation, "summary": "WORD"}


def test_only_the_one_harness_reply_to_the_message_counts(checks: Any) -> None:
    daemon = Inbox(_reply(), _reply("other", "c2"))
    assert checks.roundtrip(daemon, "driver", "worker", "say WORD", "c1") == "WORD"
    assert daemon.acknowledged == [REPLY_ID]


@pytest.mark.parametrize(
    ("replies", "message"),
    [
        ((), "timed out"),
        ((_reply("request"),), "timed out"),
        ((_reply(conversation="c2"),), "timed out"),
        ((_reply("made-by-the-daemon"),), "expected the one harness_reply"),
        ((_reply(), _reply("second")), "expected the one harness_reply"),
    ],
    ids=["none", "the-request-itself", "other-conversation", "not-from-harness-reply", "two-replies"],
)
def test_anything_else_is_a_failure(checks: Any, replies: tuple[dict[str, Any], ...], message: str) -> None:
    daemon = Inbox(*replies)
    with pytest.raises(AssertionError, match=message):
        checks.roundtrip(daemon, "driver", "worker", "say WORD", "c1")
    assert daemon.acknowledged == []


def test_a_failed_step_blocks_what_depends_on_it(checks: Any, capsys: pytest.CaptureFixture[str]) -> None:
    def broken() -> str:
        raise AssertionError("no")

    report = checks.Report("E2E-006", "resident-providers")
    steps = (("launch", lambda: "ok"), ("saved", broken), ("reply", broken), ("later", lambda: "ok"))
    assert report.run("pi", steps, independent=("saved",)) is False
    assert report.counts == {"PASS": 1, "FAIL": 2, "BLOCKED": 1}
    assert report.exit_code() == 1
    assert "RESULT BLOCKED E2E-006 pi.later pi.reply failed" in capsys.readouterr().out


def test_blocked_is_never_a_pass(checks: Any) -> None:
    report = checks.Report("E2E-006", "resident-providers")
    report.add("PASS", "pi.launch", "ok")
    report.block(["codex.launch"], "codex is not on PATH")
    assert report.exit_code() == 2


def test_pi_gets_an_approvable_project_with_a_word_of_its_own(runner: Any, tmp_path: Path) -> None:
    from mobe.core.edge.adapters.harness.pi.project import folders_from_root, skill_folder

    project = tmp_path / "pi"
    word = runner.stage_pi_project(project)
    skill = (project / ".pi/skills" / runner.SKILL_NAME / "SKILL.md").read_text(encoding="utf-8")
    assert f"name: {runner.SKILL_NAME}" in skill and word in skill and runner.SKILL_WORD not in skill
    assert word not in runner.SKILL.read_text(encoding="utf-8")
    assert runner.stage_pi_project(tmp_path / "again") != word
    assert folders_from_root(project) == (project,)
    assert skill_folder(project / ".pi" / "skills", project) == project / ".pi" / "skills"


def test_the_skill_must_reach_the_scripted_model(runner: Any) -> None:
    model = SimpleNamespace(provider=SimpleNamespace(request_bodies=[{"system": "skills: SKILLabc"}]))
    assert "description" in runner.skill_loaded(None, model, "SKILLabc")
    with pytest.raises(AssertionError, match="never sent"):
        runner.skill_loaded(None, model, "SKILLother")


def test_without_a_key_deepseek_is_blocked_and_never_replaced(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(runner.ModelPrerequisite, match="DEEPSEEK_API_KEY is not set"):
        with runner.model_under_test(None, scripted=False):
            raise AssertionError("a model was offered without a key")


def test_the_wait_after_a_daemon_restart_outlasts_a_start(checks: Any) -> None:
    assert checks.RUNNING_TIMEOUT_SECONDS > sys.modules["_terminal_agents"].START_TIMEOUT_SECONDS


def test_a_daemon_command_takes_a_timeout_for_slow_starts_and_stops(runner: Any) -> None:
    assert "timeout" in inspect.signature(runner.IsolatedDaemon.command).parameters
