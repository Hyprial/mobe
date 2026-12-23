"""A declared member whose download failed says so and how to start it (#2237).

A change of its settings stops such a member first and starts it again.  With
the dependency missing it stays stopped, and nothing starts it again by
itself.  ``mobe agent list`` and ``mobe agent cell show`` then name the member,
the cause and a command, and that command works.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from mobe.cli.commands.agent.cell.commands import render_cell_show
from mobe.core.app.composition.cells import recheck_started_members
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyFailed
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    _cell,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _shut_down,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _boot,
    _durable_rows,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_application import (
    _close_test_applications as _close_test_applications,
    _Download,
    _download as _download,
    real_rig as real_rig,
)

_FAILED = "成员 w1 已停止：下载依赖 claude-agent-sdk 失败（没有权限）"
_FAILED_UNKNOWN = "成员 w1 已停止：下载依赖 claude-agent-sdk 失败"
_INTERRUPTED = "成员 w1 已停止：上次启动时依赖 claude-agent-sdk 没有下载完"


def _declare(app: Any, **member: Any) -> int:
    """Set ``w1``; the revision is the one with the rules the daemon adds to it."""

    _runtime, agent, cell = _cell(app, "foo")
    declared = {"kind": "claude", "cwd": app.test_workspace, **member}
    params = {key: cell.param(key) for key in cell.params if not key.startswith("org.")}
    app.handle(
        "agent.cell.update",
        {
            "name": "foo",
            "expectedRevision": cell.revision,
            "members": [
                *(item.to_json() for item in cell.members if item.ref != "w1"),
                {"ref": "w1", "role": "harness"},
            ],
            "params": {
                **params,
                "cell.entry": agent.uri,
                "cell.members": {**(cell.param("cell.members") or {}), "w1": declared},
            },
        },
    )
    _until(app, lambda: "deny" in _cell(app, "foo")[2].param("cell.members")["w1"])
    return int(_cell(app, "foo")[2].revision)


def _listed(app: Any) -> dict[str, Any]:
    [agent] = [
        item for item in app.handle("agent.list", {})["agents"] if item["actor"] == "foo"
    ]
    return agent


def _in_cell(app: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    shown = app.handle("agent.cell.get", {"name": "foo"})["snapshot"]
    [member] = [item for item in shown["members"] if item["name"].endswith("w1")]
    return shown, member


def _phase(app: Any) -> str | None:
    answer = app.handle("agent.cell.get", {"name": "foo"})
    return None if answer["snapshot"] is None else _in_cell(app)[1]["phase"]


def _until(app: Any, reached: Callable[[], bool]) -> None:
    def tick() -> bool:
        app._harnesses.reconcile()
        recheck_started_members(app)
        return reached()

    wait_until(tick, timeout=40.0)


def _start_member(app: Any) -> None:
    answer = app.handle(
        "agent.start", {"name": "foo", "harness": "claude", "mode": "headless", "member": "w1"}
    )
    assert answer["ok"] is True


def _launched(launcher: Any) -> list[tuple[str | None, bool]]:
    return [
        (spec.model, process.running)
        for spec, _options, process in launcher.launches
        if spec.member == "w1"
    ]


@pytest.fixture(name="member")
def _member_that_waits(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> tuple[_Download, int]:
    """``w1`` ran; its new settings stopped it, and its dependency is missing."""

    app, prepare = download.app, download.launcher.prepare_start

    def marked(spec: Any, wait: float, before_download: Callable[[str], bool]) -> bool:
        if not download.finished.is_set():
            before_download("上次启动时依赖 claude-agent-sdk 没有下载完，请手动启动")
        return prepare(spec, wait, before_download)

    monkeypatch.setattr(download.launcher, "prepare_start", marked)
    download.finished.set()
    _declare(app)
    params = {"name": "foo", "harness": "claude", "mode": "headless", "member": "w1"}
    app.handle("agent.start", {**params, "cwd": app.test_workspace})
    _until(app, lambda: _in_cell(app)[1]["policyRevision"] == _cell(app, "foo")[2].revision)
    download.finished.clear()
    revision = _declare(app, model="opus")
    _until(app, lambda: _phase(app) == "starting")
    _until(app, lambda: {row.member: row.status for row in _durable_rows(app)}["w1"] == "failed")
    return download, revision


def _fail(download: _Download, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    def prepare(*_: Any) -> bool:
        raise AgentSdkDependencyFailed(
            f"下载依赖 claude-agent-sdk 1.2.3 失败，请手动启动：{reason}", reason
        )

    monkeypatch.setattr(download.launcher, "prepare_start", prepare)
    _until(download.app, lambda: _phase(download.app) == "failed")


def _assert_stopped(app: Any, sentence: str, revision: int) -> None:
    shown, member = _in_cell(app)
    assert (shown["state"], shown["reason"]) == ("degraded", sentence)
    assert shown["effectiveRevision"] < revision == shown["revision"]
    assert (member["phase"], member["running"], member["lastError"]) == (
        "failed",
        False,
        sentence,
    )
    assert f"reason: {sentence}" in render_cell_show(app.handle("agent.cell.get", {"name": "foo"}))
    assert _listed(app)["startupFailure"]["message"] == sentence


def _assert_runs(app: Any, launcher: Any, revision: int) -> None:
    _until(app, lambda: _in_cell(app)[0]["effectiveRevision"] == revision)
    shown, member = _in_cell(app)
    assert (shown["state"], shown["reason"], member["lastError"]) == ("active", None, None)
    assert member["phase"] != "failed"
    assert "startupFailure" not in _listed(app)
    assert [item for item in _launched(launcher) if item[1]] == [("opus", True)]


def test_a_member_that_waits_is_starting_and_not_failed(member: tuple[_Download, int]) -> None:
    download, revision = member
    shown, waiting = _in_cell(download.app)
    assert waiting["phase"] == "starting"
    assert "正在下载依赖" in waiting["lastError"]
    assert shown["effectiveRevision"] < revision
    assert "失败" not in _listed(download.app).get("startupFailure", {}).get("message", "")
    download.finished.set()
    _assert_runs(download.app, download.launcher, revision)


def test_a_terminal_download_failure_shows_the_cause_and_leaves_the_member_stopped(
    member: tuple[_Download, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    download, revision = member
    app, launcher = download.app, download.launcher
    _fail(download, monkeypatch, "没有权限")
    _assert_stopped(app, _FAILED, revision)

    monkeypatch.setattr(launcher, "prepare_start", lambda *_: False)
    launches = len(launcher.launches)
    for _ in range(20):
        app._harnesses.reconcile()
        recheck_started_members(app)
    assert len(launcher.launches) == launches
    _assert_stopped(app, _FAILED, revision)

    _start_member(app)
    _assert_runs(app, launcher, revision)


@pytest.mark.parametrize("interrupted", [False, True], ids=["failed", "interrupted"])
def test_the_stopped_member_keeps_its_download_reason_after_daemon_restart(
    member: tuple[_Download, int], monkeypatch: pytest.MonkeyPatch, interrupted: bool
) -> None:
    download, revision = member
    if not interrupted:
        _fail(download, monkeypatch, "没有权限")
    app, launcher, close = _boot(_shut_down(download.app), monkeypatch)
    try:
        app._restore_harnesses()
        assert _cell(app, "foo")[2].revision == revision
        _until(app, lambda: _phase(app) == "failed")
        sentence = _INTERRUPTED if interrupted else _FAILED
        _assert_stopped(app, sentence, revision)
        assert _launched(launcher) == []

        _start_member(app)
        _assert_runs(app, launcher, revision)
    finally:
        close()


def test_the_cause_passes_only_as_a_known_category(
    member: tuple[_Download, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    download, revision = member
    _fail(download, monkeypatch, "open /home/someone/.cache via http://u:p@proxy.test:1")
    _assert_stopped(download.app, _FAILED_UNKNOWN, revision)
