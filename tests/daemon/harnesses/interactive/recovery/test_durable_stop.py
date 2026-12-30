"""What is stored when the program of a terminal member ends by itself.

A delayed terminal observation cannot shelve a replacement launch.  An end is
stored as "stopped" together with a mark, in one write; the mark goes when the
daemon outlived the end long enough.  The next daemon takes back every end that
still has its mark, in the one write that also settles the receipts of the last
daemon.  A stored stop without a mark, as every older version wrote it, stays.
"""

from dataclasses import replace

import pytest

from mobe.core.app.state_persistence import MarkHarnessStopped, StatePersistenceAuthority
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
from mobe.kernel import HarnessLaunchSpec, LifecycleMutationRequest


def test_terminal_stop_requires_current_live_launch_resource(tmp_path, actor_host):
    path = tmp_path / "desired.json"
    authority = StatePersistenceAuthority(DesiredStateStore(path), actor_host=actor_host)
    desired = authority.desired
    row = HarnessLaunchSpec("claude", "writer", False, member="editor", session_ref="original")
    sibling = replace(row, member="reviewer", session_ref="other")
    try:
        first = desired.upsert_harness(row).lifecycle_resources[0].resource_token
        desired.upsert_harness(sibling)
        desired.remove_harness("claude", "writer", "editor")
        assert not desired.shelve_terminal_launch(row, first)
        state = desired.upsert_harness(row)
        second = next(r.resource_token for r in state.lifecycle_resources if r.resource_key == "harness:claude:editor")
        assert first != second
        assert not desired.shelve_terminal_launch(row, first)
        assert not desired.shelve_terminal_launch(replace(row, session_ref="stale"), second)
        assert desired.shelve_terminal_launch(row, second)
        assert set(desired.load().harnesses) == {replace(row, status="stopped"), sibling}
    finally:
        assert authority.close()
    assert DesiredStateStore(path).load().harnesses == (replace(row, status="stopped"), sibling)


ROW = HarnessLaunchSpec("claude", "writer", False, member="editor", session_ref="original")


def _token(store):
    resource, = store.load().lifecycle_resources
    return resource.resource_token


def _status(store):
    row, = store.load().harnesses
    return row.status


def _ended(path):
    store = DesiredStateStore(path)
    store.upsert_harness(ROW)
    assert store.shelve_terminal_launch(ROW, _token(store))
    assert _status(store) == "stopped"
    return store


def test_an_unconfirmed_end_is_taken_back_by_the_next_daemon_in_one_write(tmp_path, monkeypatch):
    _ended(tmp_path / "desired.json")
    store = DesiredStateStore(tmp_path / "desired.json")
    assert _status(store) == "stopped"
    save, saves = store.save, []
    monkeypatch.setattr(store, "save", lambda state: (saves.append(state), save(state))[1])
    store.expire_interrupted_lifecycle_receipts()
    assert len(saves) == 1
    assert DesiredStateStore(tmp_path / "desired.json").load().harnesses == (ROW,)
    store.expire_interrupted_lifecycle_receipts()
    assert len(saves) == 1


def test_a_write_that_fails_leaves_the_end_and_its_mark(tmp_path, monkeypatch):
    path = tmp_path / "desired.json"
    store = _ended(path)
    with monkeypatch.context() as patch:
        patch.setattr(store._sqlite_shadow, "write_document", lambda *_a, **_k: (_ for _ in ()).throw(OSError("power cut")))
        with pytest.raises(OSError):
            store.expire_interrupted_lifecycle_receipts()
    again = DesiredStateStore(path)
    assert _status(again) == "stopped"
    again.expire_interrupted_lifecycle_receipts()
    assert _status(again) == "running"


def test_a_confirmed_end_stays(tmp_path, actor_host):
    path = tmp_path / "desired.json"
    authority = StatePersistenceAuthority(DesiredStateStore(path), actor_host=actor_host)
    desired = authority.desired
    try:
        desired.upsert_harness(ROW)
        assert desired.shelve_terminal_launch(ROW, _token(desired))
        token = _token(desired)
        assert not desired.confirm_terminal_end("another launch")
        assert desired.confirm_terminal_end(token)
        assert not desired.confirm_terminal_end(token)
        assert _token(desired) == token
        desired.expire_interrupted_lifecycle_receipts()
        assert _status(desired) == "stopped"
    finally:
        assert authority.close()
    assert _status(DesiredStateStore(path)) == "stopped"


def test_a_new_start_ends_the_mark(tmp_path):
    """The row says "running" only once the start is confirmed."""
    store = _ended(tmp_path / "desired.json")
    old = _token(store)
    stopped, = store.load().harnesses
    store.apply_harness_lifecycle(LifecycleMutationRequest(
        "start", "attempt", "operation", None,
        EnsureHarnessCommand("start", HarnessLaunchProjection(
            "claude", "writer", False, member="editor", session_ref="original"), retained_stopped=stopped)))
    assert not store.confirm_terminal_end(old)
    assert not store.confirm_terminal_end(_token(store))
    store.expire_interrupted_lifecycle_receipts()
    assert _status(store) == "stopped"


def test_an_end_keeps_its_mark_when_the_saved_launch_is_changed(tmp_path):
    store = _ended(tmp_path / "desired.json")
    changed = replace(ROW, model="another-model")
    store.upsert_harness(changed)
    assert _status(store) == "stopped"
    store.expire_interrupted_lifecycle_receipts()
    assert store.load().harnesses == (changed,)


def test_an_end_whose_saved_launch_was_changed_still_becomes_final(tmp_path):
    """The clock that began at the end knows the launch by the token it had then."""
    store = _ended(tmp_path / "desired.json")
    token = _token(store)
    store.upsert_harness(replace(ROW, model="another-model"))
    assert store.confirm_terminal_end(token)
    store.expire_interrupted_lifecycle_receipts()
    assert _status(store) == "stopped"


def test_a_stop_without_a_mark_gets_none_when_the_saved_launch_is_changed(tmp_path):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(ROW)
    assert store.mark_harness_stopped("claude", "writer", "editor")
    store.upsert_harness(replace(ROW, model="another-model"))
    store.expire_interrupted_lifecycle_receipts()
    assert _status(store) == "stopped"


def test_a_removed_agent_is_not_brought_back(tmp_path):
    store = _ended(tmp_path / "desired.json")
    store.remove_harness("claude", "writer", "editor")
    store.expire_interrupted_lifecycle_receipts()
    assert store.load().harnesses == ()


def test_a_stop_stored_by_an_older_version_stays(tmp_path):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(replace(ROW, status="stopped"))
    store.expire_interrupted_lifecycle_receipts()
    assert _status(store) == "stopped"


def test_mark_harness_stopped_persists_and_publishes_through_state_persistence(tmp_path, actor_host):
    path = tmp_path / "desired.json"
    authority = StatePersistenceAuthority(DesiredStateStore(path), actor_host=actor_host)
    desired = authority.desired
    sibling = replace(ROW, member="reviewer", session_ref="other")
    stopped = replace(ROW, status="stopped")
    try:
        assert desired.mark_harness_stopped("claude", "writer", "editor") is False
        desired.upsert_harness(ROW)
        desired.upsert_harness(sibling)
        assert desired.mark_harness_stopped("claude", "writer", "editor") is True
        assert set(authority.projection().desired.harnesses) == {stopped, sibling}
        assert set(desired.load().harnesses) == {stopped, sibling}
        assert authority.call_settled(
            MarkHarnessStopped("state-harness-stopped-repeat", "claude", "writer", "editor")
        ) is True
        desired.expire_interrupted_lifecycle_receipts()
        assert set(desired.load().harnesses) == {stopped, sibling}
    finally:
        assert authority.close()
    assert DesiredStateStore(path).load().harnesses == (stopped, sibling)
