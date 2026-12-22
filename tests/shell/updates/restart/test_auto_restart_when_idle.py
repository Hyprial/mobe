"""The timer restarts the daemon onto an installed wheel only while no agent works.

Owner 2026-12-10: after a scheduled install the daemon restarts by itself,
avoiding open agent turns.  "Working" is the ``top.snapshot`` signal -- a row
with an ``openTurnStartedAtMs`` or a non-zero ``pendingCount``.  Busy or
unreadable keeps the restart pending for a later scheduled run.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.updates import installation

from mobe.cli.commands.common import support as _cli_support
from mobe.cli.commands.common.services import get_services as _cli_get_services
from mobe.cli.commands.upgrade import auto_restart
from mobe.core.app.autoupdate import AUTOUPDATE_CHILD_ENV
from mobe.core.app.autoupdate import AUTOUPDATE_TRIGGER_ENV
from mobe.kernel import ipc_errors
import mobe.core.app.updates.pending as _pending_module
import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)

def _row(name: str, *, open_turn: int | None = None, pending: int = 0) -> dict[str, Any]:
    return {
        "name": name,
        "openTurnStartedAtMs": open_turn,
        "pendingCount": pending,
        "stateDetail": {"busy": open_turn is not None},
    }


def _snapshot(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "daemon": {"pid": 4101}, "nowMs": 0, "actors": list(rows)}


def test_an_idle_fleet_has_no_busy_agents() -> None:
    assert auto_restart.busy_agents(_snapshot(_row("a"), _row("b"))) == []
    assert auto_restart.busy_agents(_snapshot()) == []


def test_an_open_turn_is_busy() -> None:
    busy = auto_restart.busy_agents(_snapshot(_row("a"), _row("b", open_turn=1765000000000)))
    assert busy == [{"name": "b", "openTurnStartedAtMs": 1765000000000, "pendingCount": 0}]


def test_queued_messages_are_busy() -> None:
    busy = auto_restart.busy_agents(_snapshot(_row("a", pending=3)))
    assert busy == [{"name": "a", "openTurnStartedAtMs": None, "pendingCount": 3}]


@pytest.mark.parametrize(
    "snapshot",
    (None, [], "top", {}, {"actors": None}, {"actors": {"a": {}}}),
)
def test_a_malformed_snapshot_is_unreadable_not_idle(snapshot: object) -> None:
    assert auto_restart.busy_agents(snapshot) is None


@pytest.mark.parametrize("open_turn", (True, False, "1765000000000", 1.5, {}))
def test_any_non_null_open_turn_keeps_the_restart_waiting(open_turn: object) -> None:
    row = {"name": "a", "openTurnStartedAtMs": open_turn, "pendingCount": 0}
    assert auto_restart.busy_agents({"actors": [row]}) == [row]


@pytest.mark.parametrize("pending", (True, "3", 0, -1, None))
def test_only_a_positive_integer_counts_as_queued(pending: object) -> None:
    row = {"name": "a", "openTurnStartedAtMs": None, "pendingCount": pending}
    assert auto_restart.busy_agents({"actors": [row]}) == []


def test_non_object_rows_are_ignored() -> None:
    assert auto_restart.busy_agents({"actors": ["a", 3, None]}) == []


def _with_pending(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / _pending_module.PENDING_RESTART_FILE).write_text(
        json.dumps({"track": "nightly", "version": "0.4.0.dev2", "before": {"pid": 4101}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(_cli_get_services(), "_state_dir", lambda: state)


def _answer_top(monkeypatch: pytest.MonkeyPatch, answer: object) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    def request(method: str, *_args: object, **kwargs: Any) -> object:
        calls.append((method, kwargs))
        if method != "top.snapshot":
            raise AssertionError(method)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(_cli_support, "_daemon_request", request)
    return calls


def _record_spawn(spawned: list[str]) -> int:
    spawned.append("apply")
    return 4321


def test_nothing_pending_schedules_nothing_and_asks_nobody(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(_cli_get_services(), "_state_dir", lambda: tmp_path / "state")
    calls = _answer_top(monkeypatch, _snapshot())
    spawned = []

    assert auto_restart.apply_pending_restart_when_idle(lambda: _record_spawn(spawned)) == {
        "scheduled": False,
        "reason": "no pending restart",
    }
    assert calls == []
    assert spawned == []


def test_an_idle_daemon_starts_the_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _with_pending(monkeypatch, tmp_path)
    calls = _answer_top(monkeypatch, _snapshot(_row("a"), _row("b")))
    spawned = []

    result = auto_restart.apply_pending_restart_when_idle(lambda: _record_spawn(spawned))

    assert result == {"scheduled": True, "pid": 4321, "via": "mobe daemon upgrade apply"}
    assert spawned == ["apply"]
    assert calls == [
        ("top.snapshot", {"timeout": auto_restart.TOP_TIMEOUT_SECONDS, "restore_wait": 0.0})
    ]


@pytest.mark.parametrize(
    "rows",
    (
        (_row("a"), _row("worker", open_turn=1765000000000)),
        (_row("a", pending=1),),
    ),
)
def test_a_working_agent_keeps_the_restart_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: tuple[dict[str, Any], ...]
) -> None:
    _with_pending(monkeypatch, tmp_path)
    _answer_top(monkeypatch, _snapshot(*rows))
    spawned = []

    result = auto_restart.apply_pending_restart_when_idle(lambda: _record_spawn(spawned))

    assert result["scheduled"] is False
    assert "the restart stays pending" in result["reason"]
    assert len(result["busy"]) == 1
    assert spawned == []
    assert (tmp_path / "state" / _pending_module.PENDING_RESTART_FILE).exists()


def test_the_busy_list_is_capped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _with_pending(monkeypatch, tmp_path)
    _answer_top(monkeypatch, _snapshot(*(_row(f"a{i}", pending=1) for i in range(30))))
    spawned = []

    result = auto_restart.apply_pending_restart_when_idle(lambda: _record_spawn(spawned))

    assert result["reason"].startswith("30 agent(s)")
    assert len(result["busy"]) == 20


@pytest.mark.parametrize(
    "answer",
    (
        ipc_errors.DaemonUnavailableError("no daemon"),
        ipc_errors.IpcTimeoutError("top timed out"),
        {"ok": True},
        ["not", "an", "object"],
    ),
)
def test_unreadable_activity_keeps_the_restart_pending(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: object
) -> None:
    _with_pending(monkeypatch, tmp_path)
    _answer_top(monkeypatch, answer)
    spawned = []

    result = auto_restart.apply_pending_restart_when_idle(lambda: _record_spawn(spawned))

    assert result["scheduled"] is False
    assert result["reason"].startswith("agent activity unreadable")
    assert spawned == []


def test_a_failed_spawn_is_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _with_pending(monkeypatch, tmp_path)
    _answer_top(monkeypatch, _snapshot())

    def refuse() -> int:
        raise OSError("fork refused")

    result = auto_restart.apply_pending_restart_when_idle(refuse)

    assert result == {"scheduled": False, "reason": "could not start the restart: fork refused"}


@pytest.mark.skipif(os.name == "nt", reason="POSIX session detach")
def test_the_apply_runs_detached_without_the_child_markers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The apply must outlive the daemon whose autoupdate child starts it."""

    state = tmp_path / "state"
    monkeypatch.setattr(_cli_get_services(), "_state_dir", lambda: state)
    monkeypatch.setenv(AUTOUPDATE_CHILD_ENV, "1")
    monkeypatch.setenv(AUTOUPDATE_TRIGGER_ENV, "schedule")
    monkeypatch.setenv("MOBE_SERVICE_MANAGED", "1")
    monkeypatch.setenv("MOBE_SERVICE_MANAGER", "launchd")
    monkeypatch.setenv("MOBE_SERVICE_UNIT", "com.hyprial.mobe.daemon")
    monkeypatch.setenv("MOBE_OWNER", "configured-owner")
    seen: dict[str, Any] = {}

    class FakePopen:
        pid = 5150

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            seen["argv"] = argv
            seen["kwargs"] = kwargs

    monkeypatch.setattr(subprocess, "Popen", FakePopen)

    assert installation.spawn_pending_restart(state) == 5150

    assert seen["argv"] == [
        sys.executable, "-m", "mobe.cli", "daemon", "upgrade", "apply", "--json"
    ]
    kwargs = seen["kwargs"]
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.STDOUT
    assert AUTOUPDATE_CHILD_ENV not in kwargs["env"]
    assert AUTOUPDATE_TRIGGER_ENV not in kwargs["env"]
    assert not any(
        key in kwargs["env"]
        for key in ("MOBE_SERVICE_MANAGED", "MOBE_SERVICE_MANAGER", "MOBE_SERVICE_UNIT")
    )
    assert kwargs["env"]["MOBE_OWNER"] == "configured-owner"
    log = state / installation.APPLY_LOG_FILENAME
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
