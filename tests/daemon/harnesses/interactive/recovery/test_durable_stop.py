"""What is stored when the program of a terminal member ends by itself.

A delayed terminal observation cannot shelve a replacement launch.  An end is
stored as "stopped" together with a mark, in one write; the mark goes when the
daemon outlived the end long enough.  The next daemon takes back every end that
still has its mark, in the one write that also settles the receipts of the last
daemon.  A stored stop without a mark, as every older version wrote it, stays.
A failed connector resume can hand a confirmed stop back only to its own member.
"""

from dataclasses import replace

import pytest

from mobe.core.app.state_persistence import MarkHarnessStopped, StatePersistenceAuthority
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.runtime.ports import (
    EnsureHarnessCommand,
    HarnessLaunchProjection,
    RemoveHarnessCommand,
)
from mobe.kernel import DesiredStateError, HarnessLaunchSpec, LifecycleMutationRequest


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


CONNECTOR = HarnessLaunchSpec("external", "writer", False, connector_version="a" * 32, status="stopped")


def _retry(store, attempt="retry", version=CONNECTOR.connector_version):
    spec = HarnessLaunchProjection("external", "writer", False, connector_version=version)
    command = EnsureHarnessCommand("start", spec, retained_stopped=CONNECTOR)
    mutation, replay = store.apply_harness_lifecycle(LifecycleMutationRequest("start", attempt, "op", None, command))
    assert not replay and mutation.created_by_operation
    return mutation.resource_token


def _compensate(store, token):
    assert store.confirm_harness_lifecycle("retry", token, replace(CONNECTOR, status="running"))
    command = RemoveHarnessCommand("undo", "external", "writer", restore_stopped=CONNECTOR)
    mutation, _ = store.apply_harness_lifecycle(LifecycleMutationRequest("undo", "undo", "op", token, command))
    assert mutation.changed and not mutation.created_by_operation
    assert not store.load().lifecycle_resources[0].active


@pytest.mark.parametrize("stage", ["start", "compensate"])
def test_restored_connector_stop_survives_restart_and_fences_late_results(tmp_path, stage):
    path = tmp_path / "desired.json"
    store = DesiredStateStore(path)
    store.upsert_harness(CONNECTOR)
    initial = _token(store)
    token = _retry(store)
    if stage == "start":
        assert store.rollback_harness_lifecycle("retry", token)
    else:
        _compensate(store, token)
        assert store.complete_harness_lifecycle("undo", token)
    reopened = DesiredStateStore(path)
    state = reopened.load()
    assert state.harnesses == (CONNECTOR,)
    resource, = state.lifecycle_resources
    assert resource.active and resource.payload == CONNECTOR.to_json()
    assert resource.resource_token not in {token, initial}
    assert not reopened.rollback_harness_lifecycle("retry", token)
    next_token = _retry(reopened, "again")
    assert next_token != token
    assert reopened.rollback_harness_lifecycle("again", next_token)
    assert reopened.load().harnesses == (CONNECTOR,)


@pytest.mark.parametrize("stage", ["start", "compensate"])
def test_late_connector_settlement_leaves_newer_launch_untouched(tmp_path, stage):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(CONNECTOR)
    token = _retry(store)
    if stage == "compensate":
        _compensate(store, token)
    replacement = store.upsert_harness(replace(CONNECTOR, connector_version="b" * 32))
    assert _token(store) != token
    if stage == "start":
        assert not store.rollback_harness_lifecycle("retry", token)
    else:
        store.complete_harness_lifecycle("undo", token)
    assert store.load().lifecycle_resources == replacement.lifecycle_resources
    assert store.load().harnesses == replacement.harnesses


@pytest.mark.parametrize("fault", ["missing", "inactive", "mismatch", "unconfirmed", "pending", "version"])
def test_external_stop_is_checked_again_at_admission(tmp_path, fault):
    store = DesiredStateStore(tmp_path / "desired.json")
    state = store.upsert_harness(CONNECTOR)
    resource, = state.lifecycle_resources
    if fault == "pending":
        _retry(store)
    elif fault == "missing":
        store.save(replace(state, lifecycle_resources=()))
    elif fault != "version":
        if fault == "inactive":
            resource = replace(resource, active=False)
        else:
            fields = {"unconfirmedEnd": True} if fault == "unconfirmed" else {"connectorVersion": "b" * 32}
            resource = replace(resource, payload={**resource.payload, **fields})
        store.save(replace(state, lifecycle_resources=(resource,)))
    before = store.load()
    with pytest.raises(DesiredStateError):
        _retry(store, "again", "b" * 32 if fault == "version" else CONNECTOR.connector_version)
    assert store.load() == before


def test_an_unrelated_remove_does_not_reactivate_a_stopped_connector(tmp_path):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(CONNECTOR)
    token = _token(store)
    command = RemoveHarnessCommand("stop", "external", "writer", keep_intent=True)
    mutation, _ = store.apply_harness_lifecycle(LifecycleMutationRequest("stop", "stop", "op", token, command))
    assert mutation.changed and store.complete_harness_lifecycle("stop", token)
    assert not store.load().lifecycle_resources[0].active


@pytest.mark.parametrize("stage", ["start", "compensate"])
@pytest.mark.parametrize("fault", ["row", "running", "resource", "unconfirmed", "missing"])
def test_connector_settlement_never_reconstructs_a_damaged_stop(tmp_path, stage, fault):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(CONNECTOR)
    token = _retry(store)
    if stage == "compensate":
        _compensate(store, token)
    state = store.load()
    resource, = state.lifecycle_resources
    if fault == "row":
        state = replace(state, harnesses=(replace(CONNECTOR, session_ref="later"),))
    elif fault == "running":
        state = replace(state, harnesses=(replace(CONNECTOR, status="running"),))
    elif fault == "missing":
        state = replace(state, lifecycle_resources=())
    else:
        fields = {"unconfirmedEnd": True} if fault == "unconfirmed" else {"connectorVersion": "b" * 32}
        state = replace(state, lifecycle_resources=(replace(resource, payload={**resource.payload, **fields}),))
    store.save(state)
    if stage == "compensate":
        store.complete_harness_lifecycle("undo", token)
    else:
        store.rollback_harness_lifecycle("retry", token)
    after = store.load()
    assert after.harnesses == state.harnesses
    assert not any(r.active and r.payload == after.harnesses[0].to_json() for r in after.lifecycle_resources)
    with pytest.raises(DesiredStateError):
        _retry(store, "again")


@pytest.mark.parametrize("stage", ["start", "compensate"])
def test_inactive_connector_stop_needs_a_confirmed_inverse(tmp_path, stage):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(CONNECTOR)
    token = _retry(store)
    if stage == "compensate":
        _compensate(store, token)
        store.expire_interrupted_lifecycle_receipts()
    else:
        state = store.load()
        resource, = state.lifecycle_resources
        store.save(replace(state, lifecycle_resources=(replace(resource, active=False),)))
        store.rollback_harness_lifecycle("retry", token)
    assert not store.load().lifecycle_resources[0].active
    with pytest.raises(DesiredStateError):
        _retry(store, "again")


@pytest.mark.parametrize("fault", ["wrong-version", "no-fence", "unconfirmed"])
def test_compensation_needs_the_confirmed_launch_it_will_stop(tmp_path, fault):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(CONNECTOR)
    token = _retry(store)
    if fault != "unconfirmed":
        assert store.confirm_harness_lifecycle("retry", token, replace(CONNECTOR, status="running"))
    stopped = replace(CONNECTOR, connector_version="b" * 32) if fault == "wrong-version" else CONNECTOR
    command = RemoveHarnessCommand("undo", "external", "writer", restore_stopped=stopped)
    before = store.load()
    with pytest.raises(DesiredStateError):
        store.apply_harness_lifecycle(LifecycleMutationRequest(
            "undo", "undo", "op", None if fault == "no-fence" else token, command,
        ))
    assert store.load() == before


@pytest.mark.parametrize("stage", ["start", "compensate"])
def test_expiry_without_journal_evidence_does_not_release_a_provisional_stop(tmp_path, stage):
    path = tmp_path / "desired.json"
    store = DesiredStateStore(path)
    store.upsert_harness(CONNECTOR)
    token = _retry(store)
    if stage == "compensate":
        _compensate(store, token)
    before = store.load().lifecycle_resources
    store.expire_interrupted_lifecycle_receipts()
    reopened = DesiredStateStore(path)
    assert not reopened.load().lifecycle_receipts
    assert reopened.load().lifecycle_resources == before
    assert reopened.load().connector_stop_pending("writer")
    with pytest.raises(DesiredStateError):
        _retry(reopened, "again")


@pytest.mark.parametrize("fault", ["wrong-operation", "wrong-launch", "wrong-compensation", "no-proof"])
def test_restart_requires_the_original_resume_and_its_inverse(tmp_path, fault):
    store = DesiredStateStore(tmp_path / "desired.json")
    store.upsert_harness(CONNECTOR)
    token = _retry(store, "first:forward:1")
    state = replace(store.load(), lifecycle_receipts=())
    store.save(state)
    source = "second:forward:1" if fault == "wrong-launch" else "first:forward:1"
    operation = "second" if fault == "wrong-operation" else "first"
    inverse = "first:compensation:2" if fault == "wrong-compensation" else "first:compensation:1"
    command = RemoveHarnessCommand(
        "undo", "external", "writer", restore_stopped=CONNECTOR,
        expected_launch_attempt=source, terminal_absent=fault != "no-proof",
    )
    with pytest.raises(DesiredStateError):
        store.apply_harness_lifecycle(LifecycleMutationRequest("undo", inverse, operation, token, command))
    assert store.load() == state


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
