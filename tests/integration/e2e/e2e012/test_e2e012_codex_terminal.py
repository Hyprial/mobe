"""E2E-012: how the runner reads Codex's command line and its session file; no Codex is started."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

SCENARIOS = Path(__file__).resolve().parents[4] / "contract" / "e2e"
RUNNER = SCENARIOS / "run-codex-worker.py"
GOOD = (
    'codex --no-alt-screen --ask-for-approval on-request --sandbox workspace-write -c approvals_reviewer="auto_review"'
)


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(SCENARIOS))
    spec = importlib.util.spec_from_file_location("e2e012_under_test", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_the_running_codex_must_have_todays_arguments(runner: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "process_command", lambda _pid: GOOD)
    assert "reviewer" in runner.codex_arguments(SimpleNamespace(pid=7))
    monkeypatch.setattr(runner, "process_command", lambda _pid: GOOD.replace("on-request", "never") + " SECRET-TEXT")
    with pytest.raises(AssertionError, match="ask-for-approval on-request") as caught:
        runner.codex_arguments(SimpleNamespace(pid=7))
    assert "SECRET-TEXT" not in str(caught.value)


def test_the_product_gives_codex_these_permissions(runner: Any) -> None:
    from mobe.core.edge.adapters.harness.codex.interface import _permission_args

    given = " ".join(_permission_args((), None, False))
    assert [item for item in runner.CODEX_ARGUMENTS if item not in given] == ["--no-alt-screen"], given


def _agent(root: Path, *messages: str, session: str = "thread-a") -> SimpleNamespace:
    folder = root / "state" / "private" / "sessions"
    folder.mkdir(parents=True)
    (folder / "rollout-2026-12-25-thread-a.jsonl").write_text("\n".join(messages))
    return SimpleNamespace(daemon=SimpleNamespace(root=root), session=session, nonces=["N1", "N2"])


def test_one_codex_session_must_hold_both_messages(runner: Any, tmp_path: Path) -> None:
    assert "thread-a" in runner.resumed_thread(_agent(tmp_path, "N1", "N2"))


def test_a_message_missing_from_the_session_fails(runner: Any, tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match=r"messages not in them: \['N2'\]"):
        runner.resumed_thread(_agent(tmp_path, "N1"))


def test_a_session_without_a_file_fails(runner: Any, tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="0 files"):
        runner.resumed_thread(_agent(tmp_path, "N1", "N2", session="thread-b"))
