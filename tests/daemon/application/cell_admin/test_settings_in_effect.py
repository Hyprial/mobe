"""``mobe agent cell show`` tells the settings in effect from the stored ones (#2237).

The Agent runs with its earlier settings while its new ones wait for a
download, and after they could not be applied.  Nothing a user reads may show
the new ones as in effect until a worker has acknowledged them.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import pytest

from mobe.cli.commands.agent.cell.commands import render_cell_apply, render_cell_show
from mobe.core.app.composition.cells import recheck_started_members
from mobe.core.edge.adapters.harness.agent_sdk.interface import AgentSdkDependencyFailed
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile import (
    REFUSE_RULE,
    _cell,
    _digest,
    _rows,
    _set_rules,
    _start,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    _shut_down,
)
from tests.daemon.application.actors.harness_args_lifecycle.test_restart_keeps_intent import (
    _boot,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_application import (
    _close_test_applications as _close_test_applications,
    _destroy,
    _Download,
    _download as _download,
    _stop,
    real_rig as real_rig,
)
from tests.daemon.harnesses.agent_sdk.dependency.replacement.test_apply_when_ready import (
    _set_model,
)

_DOWNLOADING = (
    "新设置还没生效，仍在使用旧设置：正在下载依赖 claude-agent-sdk，下载完成后会自动应用"
)
_FAILED = (
    "新设置未生效，仍在使用旧设置：下载依赖 claude-agent-sdk 失败（没有权限）。"
    "请处理后停止并重新启动该 Agent"
)
_TIGHT: dict[str, list[str]] = {"allow": ["Read"], "deny": []}


def _get(download: _Download) -> dict[str, Any]:
    return download.app.handle("agent.cell.get", {"name": "foo"})


def _shown(download: _Download) -> dict[str, Any]:
    return _get(download)["snapshot"]


def _own(shown: dict[str, Any]) -> dict[str, Any]:
    [member] = [item for item in shown["members"] if item["role"] == "harness"]
    return member


def _old_digest(download: _Download) -> str:
    return download.old.last_ready["authority"]["policyDigest"]


def _until_shown(
    download: _Download, reached: Callable[[dict[str, Any]], bool]
) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def tick() -> bool:
        recheck_started_members(download.app)
        seen.update(_shown(download))
        return reached(seen)

    wait_until(tick, timeout=30.0)
    return seen


def _assert_old_settings(download: _Download, revision: int, reason: str) -> None:
    shown = _until_shown(
        download, lambda seen: (seen["revision"], seen["reason"]) == (revision, reason)
    )
    before = download.cell.revision
    assert shown["effectiveRevision"] == before
    assert shown["effectiveDocumentDigest"] != shown["observedDocumentDigest"]
    assert shown["state"] == "degraded"
    assert _own(shown)["lastError"] == reason
    assert _own(shown)["policyDigest"] == _old_digest(download)
    assert _own(shown)["policyRevision"] <= before
    assert f"reason: {reason}" in render_cell_show(_get(download))


def _assert_new_settings(download: _Download, revision: int, digest: str) -> None:
    shown = _until_shown(download, lambda seen: seen["effectiveRevision"] == revision)
    assert (shown["state"], shown["reason"]) == ("active", None)
    assert shown["effectiveDocumentDigest"] == shown["observedDocumentDigest"]
    assert (_own(shown)["policyDigest"], _own(shown)["policyRevision"]) == (digest, revision)
    assert _own(shown)["lastError"] is None
    [worker] = [item[2] for item in download.launcher.launches if item[2].running]
    assert worker.last_ready["authority"]["policyDigest"] == digest
    assert "reason:" not in render_cell_show(_get(download))


def _fail_the_download(download: _Download, monkeypatch: pytest.MonkeyPatch) -> None:
    def prepare(*_: Any) -> bool:
        raise AgentSdkDependencyFailed(
            "下载依赖 claude-agent-sdk 1.2.3 失败，请手动启动：没有权限", "没有权限"
        )

    monkeypatch.setattr(download.launcher, "prepare_start", prepare)


def test_a_policy_that_waits_for_the_download_is_not_shown_as_in_effect(
    download: _Download,
) -> None:
    before = download.cell.revision
    cell = _set_rules(download.app, "foo", **_TIGHT)
    _assert_old_settings(download, cell.revision, _DOWNLOADING)
    download.assert_old_worker_runs()

    download.finished.set()
    wrong: list[dict[str, Any]] = []

    def applied(seen: dict[str, Any]) -> bool:
        if download.old.running and _shown(download)["effectiveRevision"] != before:
            wrong.append(seen)
        return seen["effectiveRevision"] == cell.revision

    _until_shown(download, applied)
    assert wrong == []
    _assert_new_settings(download, cell.revision, _digest(_TIGHT["allow"], _TIGHT["deny"]))


def test_the_text_stays_until_the_waiting_settings_are_applied(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _set_rules(download.app, "foo", **_TIGHT)
    _assert_old_settings(download, cell.revision, _DOWNLOADING)
    monkeypatch.setattr(
        download.app._cell_reconcile_effects._waiting_changes, "_recheck", lambda *_: None
    )
    download.finished.set()
    for _ in range(20):
        recheck_started_members(download.app)
        _assert_old_settings(download, cell.revision, _DOWNLOADING)


def test_the_answer_to_a_change_names_the_revision_in_effect(download: _Download) -> None:
    current = _get(download)["cell"]
    params = {**current["params"]}
    [own] = params["cell.members"]
    params["cell.members"] = {own: {**params["cell.members"][own], **_TIGHT}}
    for sentence in (
        "已提交，正在应用；用 `mobe agent cell show` 查看进度",
        "新设置还没生效，用 `mobe agent cell show` 查看进度",
    ):
        answer = download.app.handle(
            "agent.cell.update",
            {"name": "foo", "expectedRevision": current["revision"], "params": params},
        )
        assert answer["appliedRevision"] == download.cell.revision < answer["revision"]
        assert render_cell_apply(answer).splitlines()[-1] == sentence
        _assert_old_settings(download, answer["revision"], _DOWNLOADING)
        current = _get(download)["cell"]
        params["cell.members"][own]["allow"] = ["Read", "Grep"]


def test_a_failed_download_shows_its_cause_until_the_agent_was_stopped_and_started(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _set_rules(download.app, "foo", **_TIGHT)
    _assert_old_settings(download, cell.revision, _DOWNLOADING)
    _fail_the_download(download, monkeypatch)
    _assert_old_settings(download, cell.revision, _FAILED)

    monkeypatch.setattr(download.launcher, "prepare_start", lambda *_: False)
    recheck_started_members(download.app)
    _assert_old_settings(download, cell.revision, _FAILED)
    _stop(download.app)
    assert _until_shown(download, lambda seen: seen["reason"] is None)["state"] == "active"
    _start(download.app)
    _assert_new_settings(download, cell.revision, _digest(_TIGHT["allow"], _TIGHT["deny"]))


@pytest.mark.parametrize("failed", [False, True], ids=["downloading", "failed"])
def test_a_withdrawn_change_leaves_no_text(
    download: _Download, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    own = _own(_shown(download))["name"]
    before = _get(download)["cell"]["params"]["cell.members"][own]
    cell = _set_rules(download.app, "foo", **_TIGHT)
    if failed:
        _fail_the_download(download, monkeypatch)
    _assert_old_settings(download, cell.revision, _FAILED if failed else _DOWNLOADING)
    old_rules = {key: before[key] for key in ("allow", "deny") if key in before}
    withdrawn = _set_rules(download.app, "foo", **old_rules)
    _assert_new_settings(download, withdrawn.revision, _old_digest(download))
    download.assert_old_worker_runs()


@pytest.mark.parametrize("failed", [False, True], ids=["downloading", "failed"])
def test_an_ended_agent_shows_no_text(
    download: _Download, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    cell = _set_rules(download.app, "foo", **_TIGHT)
    if failed:
        _fail_the_download(download, monkeypatch)
    _assert_old_settings(download, cell.revision, _FAILED if failed else _DOWNLOADING)
    _stop(download.app)
    shown = _shown(download)
    assert (shown["state"], shown["reason"], _own(shown)["lastError"]) == ("active", None, None)
    _destroy(download.app)
    with pytest.raises(DaemonRequestError):
        _get(download)


def test_a_restart_of_the_daemon_that_brings_the_new_settings_leaves_no_text(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    cell = _set_rules(download.app, "foo", **_TIGHT)
    _fail_the_download(download, monkeypatch)
    _assert_old_settings(download, cell.revision, _FAILED)
    app, launcher, close = _boot(_shut_down(download.app), monkeypatch)
    try:
        app._restore_harnesses()
        assert _cell(app, "foo")[2].revision == cell.revision
        wait_until(
            lambda: (app.handle("agent.cell.get", {"name": "foo"})["snapshot"] or {}).get("effectiveRevision")
            == cell.revision,
            timeout=30.0,
        )
        shown = app.handle("agent.cell.get", {"name": "foo"})["snapshot"]
        assert (shown["state"], shown["reason"]) == ("active", None)
        assert _own(shown)["policyDigest"] == _digest(_TIGHT["allow"], _TIGHT["deny"])
        assert launcher.launches[-1][2].last_ready["authority"]["policyDigest"] == (
            _own(shown)["policyDigest"]
        )
    finally:
        close()


def test_a_model_that_waits_is_shown_nowhere_as_in_effect(download: _Download) -> None:
    listed = download.app.handle("agent.list", {})["agents"]
    [before] = [row.get("model") for row in listed if row["actor"] == "foo"]
    _set_model(download.app, "claude-other-model")
    _assert_reason_and_revision(download, _DOWNLOADING)
    listed = download.app.handle("agent.list", {})["agents"]
    assert [row.get("model") for row in listed if row["actor"] == "foo"] == [before]
    assert "claude-other-model" not in str(listed)
    assert "claude-other-model" not in str(download.app.handle("top.snapshot", {}))


def _assert_reason_and_revision(download: _Download, reason: str) -> None:
    shown = _until_shown(download, lambda seen: seen["reason"] == reason)
    assert shown["effectiveRevision"] == download.cell.revision
    assert shown["state"] == "degraded"


def test_a_change_that_is_being_applied_is_not_in_effect_yet(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = download.app._harnesses
    prepare = client.prepare_replacement
    reached, go_on = threading.Event(), threading.Event()

    def held(spec: Any, *, restart: bool = False) -> str | None:
        reached.set()
        assert go_on.wait(30.0)
        return prepare(spec, restart=restart)

    monkeypatch.setattr(client, "prepare_replacement", held)
    download.finished.set()
    cell = _set_rules(download.app, "foo", **_TIGHT)
    assert reached.wait(30.0)
    coordinator = download.app._cell_reconcile_coordinator
    wait_until(lambda: coordinator.snapshot(cell.cell_id).revision == cell.revision, timeout=30.0)
    shown = _shown(download)
    assert shown["effectiveRevision"] == download.cell.revision
    assert (shown["state"], shown["reason"]) == ("active", None)
    go_on.set()
    _assert_new_settings(download, cell.revision, _digest(_TIGHT["allow"], _TIGHT["deny"]))


def test_a_policy_the_worker_refuses_shows_the_ordinary_error(download: _Download) -> None:
    download.finished.set()
    cell = _set_rules(download.app, "foo", allow=["Read", REFUSE_RULE], deny=[])
    shown = _until_shown(
        download,
        lambda seen: seen["reason"] is not None and any(
            row.running for row in _rows(download.app, "foo")
        ),
    )
    assert shown["revision"] == cell.revision
    assert shown["effectiveRevision"] == download.cell.revision
    assert shown["state"] == "degraded" and _own(shown)["lastError"] == shown["reason"]
    assert "下载" not in shown["reason"] and "新设置" not in shown["reason"]
    assert _own(shown)["policyDigest"] == _old_digest(download)


def test_an_ordinary_error_is_shown_without_credentials(
    download: _Download, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any, **__: Any) -> str | None:
        raise RuntimeError("fetch https://user:secret@files.example/private failed")

    monkeypatch.setattr(download.app._harnesses, "prepare_replacement", refuse)
    _set_rules(download.app, "foo", **_TIGHT)
    shown = _until_shown(download, lambda seen: seen["reason"] is not None)
    assert shown["effectiveRevision"] == download.cell.revision
    for word in ("secret", "files.example", "user:"):
        assert word not in str(shown)
