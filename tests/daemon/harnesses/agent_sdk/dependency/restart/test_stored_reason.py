"""The reason of a start that ended ``failed`` is stored with the row (#2237)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.cells.reconcile import AppMemberEffectPort
from mobe.core.domain.cells.reconcile import DictLocalMemberFacts
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.agent.desired_state.documents import stored_start_failure
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
from tests.daemon.harnesses.agent_sdk.dependency.support import claude, states
from tests.daemon.lifecycle.lifecycle.ports.support import _request

_REASON = "下载依赖 claude-agent-sdk 1.2.3 失败，请手动启动：网络错误"


@pytest.fixture(name="store")
def _store(tmp_path: Path) -> DesiredStateStore:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    for name in ("first", "second"):
        store.upsert_harness(claude(name))
    return store


def _reason(store: DesiredStateStore, name: str) -> str | None:
    state = store.load()
    for spec in state.harnesses:
        if spec.name == name:
            failure = stored_start_failure(state, spec)
            return None if failure is None else failure[0]
    return None


def _token(store: DesiredStateStore, name: str) -> str:
    [token] = [
        resource.resource_token
        for resource in store.load().lifecycle_resources
        if resource.resource_key == f"harness:claude:{name}"
    ]
    return token


def _mark(store: DesiredStateStore, *names: str) -> tuple[tuple[str, bool] | None, ...]:
    return store.mark_harnesses_failed(tuple(("claude", name, None) for name in names), _REASON)


def _apply_ensure(store: DesiredStateStore, name: str = "first") -> None:
    projection = HarnessLaunchProjection("claude", name, True)
    request = _request("again", 0, EnsureHarnessCommand("again-payload", projection))
    provenance, _replayed = store.apply_harness_lifecycle(request)
    assert provenance.resource_token


def _confirmed_start(store: DesiredStateStore) -> None:
    projection = HarnessLaunchProjection("claude", "first", True)
    request = _request("again", 0, EnsureHarnessCommand("again-payload", projection))
    provenance, _replayed = store.apply_harness_lifecycle(request)
    assert store.confirm_harness_lifecycle(
        request.attempt_token, provenance.resource_token, claude("first")
    )


def _new_settings(store: DesiredStateStore) -> None:
    store.upsert_harness(replace(claude("first"), model="opus"))


def _created_again(store: DesiredStateStore) -> None:
    store.remove_harness("claude", "first")
    store.upsert_harness(claude("first"))
    assert store.mark_harness_failed("claude", "first")


def test_all_rows_get_status_and_reason_in_one_write(
    store: DesiredStateStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[tuple[str, str | None]]] = []
    save = store.save

    def observed(state: object) -> None:
        save(state)
        other = DesiredStateStore(tmp_path / "desired-state.json")
        seen.append([(states(other)[name], _reason(other, name)) for name in ("first", "second")])

    monkeypatch.setattr(store, "save", observed)
    before = [_token(store, name) for name in ("first", "second")]
    outcomes = _mark(store, "first", "second", "nobody")
    assert seen == [[("failed", _REASON), ("failed", _REASON)]]
    assert outcomes == ((before[0], True), (before[1], True), None)
    assert [_token(store, name) for name in ("first", "second")] == before
    assert _mark(store, "first") == ((before[0], False),)


def test_a_stopped_row_is_not_marked(store: DesiredStateStore) -> None:
    store.mark_harness_stopped("claude", "first")
    assert _mark(store, "first") == (None,)
    assert states(store)["first"] == "stopped"


def test_a_long_reason_is_cut(store: DesiredStateStore) -> None:
    store.mark_harnesses_failed((("claude", "first", None),), "x" * 5000)
    assert _reason(store, "first") == "x" * 200


@pytest.mark.parametrize(
    "change",
    [
        _apply_ensure,
        _confirmed_start,
        _new_settings,
        _created_again,
        lambda store: store.mark_harness_stopped("claude", "first"),
        lambda store: store.remove_harness("claude", "first"),
        lambda store: store.mark_harness_failed("claude", "first"),
        lambda store: store.mark_harness_running("claude", "first", None, _token(store, "first")),
    ],
    ids=[
        "start-begins", "start-succeeded", "new-settings", "created-again",
        "stopped", "removed", "another-failure", "taken-back",
    ],
)
def test_the_reason_ends_with_what_it_explained(
    store: DesiredStateStore, tmp_path: Path, change: Callable[[DesiredStateStore], object]
) -> None:
    _mark(store, "first", "second")
    change(store)
    reopened = DesiredStateStore(tmp_path / "desired-state.json")
    assert _reason(reopened, "first") is None
    assert "startFailure" not in str(
        [
            resource.payload
            for resource in reopened.load().lifecycle_resources
            if resource.resource_key == "harness:claude:first"
        ]
    )
    assert _reason(reopened, "second") == _REASON


def test_only_the_marked_row_is_taken_back(store: DesiredStateStore) -> None:
    [(token, _was_running)] = _mark(store, "first")
    assert store.mark_harness_running("claude", "first", None, token)
    assert states(store)["first"] == "running"
    assert _token(store, "first") == token
    assert not store.mark_harness_running("claude", "first", None, token)


@pytest.mark.parametrize(
    ("change", "left"),
    [
        (lambda store: store.mark_harness_stopped("claude", "first"), "stopped"),
        (lambda store: store.remove_harness("claude", "first"), None),
        (_new_settings, "failed"),
        (_created_again, "failed"),
    ],
    ids=["stopped", "removed", "new-settings", "created-again"],
)
def test_a_late_take_back_changes_nothing(
    store: DesiredStateStore, change: Callable[[DesiredStateStore], object], left: str | None
) -> None:
    [(token, _was_running)] = _mark(store, "first")
    change(store)
    before = store.load()
    assert not store.mark_harness_running("claude", "first", None, token)
    assert store.load() == before
    assert states(store).get("first") == left


@pytest.mark.parametrize(("marked", "model"), [(True, None), (False, "opus")])
def test_the_document_model_waits_until_the_mark_is_taken_back(
    store: DesiredStateStore, marked: bool, model: str | None
) -> None:
    agent = SimpleNamespace(actor="first", uri="agent:owner:mac:first", agent_id="a.first")
    app = SimpleNamespace(
        agents=SimpleNamespace(by_agent_id=lambda _agent_id: agent),
        state_db=None, desired_state=store,
    )
    intent = SimpleNamespace(
        agent_id="a.first", fence=SimpleNamespace(cell_id="c.first", member=agent.uri)
    )
    [row] = [spec for spec in store.load().harnesses if spec.name == "first"]
    if marked:
        _mark(store, "first")
    token = _token(store, "first")
    effects = AppMemberEffectPort(app, facts_port=DictLocalMemberFacts({}))
    try:
        effects._persist_document_fields(intent, row, replace(row, model="opus"))
    finally:
        effects.close()
    assert [spec.model for spec in store.load().harnesses if spec.name == "first"] == [model]
    if marked:
        assert store.mark_harness_running("claude", "first", None, token)
        assert states(store)["first"] == "running"
