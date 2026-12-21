"""Design §A.3 input table: each writer reports through ``AgentDirectoryNotice`` (#1543).

Each test wires the real writer to a real revision owner and hub, performs the write
and asserts exactly one ``agents`` frame; an unchanged write sends none.
"""

from __future__ import annotations

import threading
from functools import partial
from types import SimpleNamespace

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.processes.process_owner import own_process
from mobe.core.domain.cells.actor import CellActorSnapshot, CellActorSnapshotStore
from mobe.core.domain.cells import new_run_ledger
from mobe.core.domain.cells.kinds.agent.state.worker_state import RestorePolicyAuthority
from mobe.core.domain.pac.routine.storage.store import RoutineRow, RoutineStore
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness.actor.contracts import HarnessProjection, _Record
from mobe.core.runtime.harness.turn_delivery.turn.turn_ports import CloseTurnPumpCommand
from mobe.core.runtime.harness.turn_delivery.turn.turn_runtime import TurnRuntime
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.agent_directory.support import chain
from tests.daemon.cells.observability.mount.test_mount import Process as HarnessProcess
from tests.daemon.turns.test_turn_actor_runtime import _enqueue, _wait_until


def test_a_newer_cell_snapshot_sends_one_frame_and_a_stale_one_none():
    store = CellActorSnapshotStore()
    store.publish("c", CellActorSnapshot("c", "epoch-1", 1))
    with chain(lambda: {"a": {"sequence": store.get("c").sequence}}) as (notice, count):
        store.directory_notice = notice
        assert store.publish("c", CellActorSnapshot("c", "epoch-1", 2))
        assert count() == 1
        assert not store.publish("c", CellActorSnapshot("c", "epoch-1", 1))
        assert count() == 0


def test_changed_process_facts_send_one_frame_and_a_repeated_poll_none(actor_host):
    class Process:
        pid = None
        running = True

        def stop(self):
            self.running = False

    raw, owners = Process(), []
    with chain(lambda: {"a": {"running": owners[0]._facts.running if owners else True}}) as (notice, count):
        owner = own_process(raw, actor_host=actor_host, actor="a", directory_notice=notice)
        owners.append(owner)
        owner.observe_facts()
        count()
        raw.running = False
        owner.observe_facts()
        assert count() == 1
        owner.observe_facts()
        assert count() == 0


def test_a_started_turn_sends_one_frame():
    runtime = TurnRuntime(name="dir-test", io_submit=lambda *args: None,
                          io_interrupt=lambda *args: None, io_close=lambda *args: None,
                          io_abort=lambda *args: None, io_failure_decision=lambda *args: None,
                          actor_host_fallback=standalone_actor_host_registry)
    try:
        with chain(lambda: {"a": {"busy": runtime.read_in_flight() is not None}}) as (notice, count):
            runtime.bind_directory_notice(partial(notice, "a"))
            runtime.submit(_enqueue("one"))
            _wait_until(lambda: runtime.read_in_flight() is not None)
            assert count() == 1
    finally:
        runtime.submit(CloseTurnPumpCommand("close-dir-test", deadline_ms=100))


def test_a_terminal_run_receipt_sends_one_frame_and_a_repeated_one_none():
    ledger = new_run_ledger()
    with chain(lambda: {"a": {"open": sorted(ledger.open_runs())}}) as (notice, count):
        ledger.directory_notice = partial(notice, "a")
        ledger.record("e", "r1", "start", at_ms=1, monotonic_ms=1)
        assert count() == 1
        ledger.record("e", "r1", "start", at_ms=2, monotonic_ms=2)
        assert count() == 0
        ledger.record("e", "r1", "end", at_ms=3, monotonic_ms=3)
        assert count() == 1


def test_a_harness_projection_change_sends_one_frame_and_a_republish_none():
    process, projection = HarnessProcess(), HarnessProjection()
    record = _Record(HarnessLaunchSpec("pi", "a", True), process=process,
                     observation_entity_token="token", observation_binding_revision=1)
    try:
        projection.publish({"pi:a": record}, 1)
        with chain(lambda: {"a": {"running": projection.read_harness("pi:a").running}}) as (notice, count):
            projection.directory_notice = notice
            process.running = False
            projection.publish({"pi:a": record}, 2)
            assert count() == 1
            projection.publish({"pi:a": record}, 3)
            assert count() == 0
    finally:
        projection.lifecycle_observations.close()


def test_a_changed_restore_policy_sends_one_frame_and_an_unchanged_one_none(tmp_path, actor_host):
    authority = RestorePolicyAuthority(tmp_path / "policy.json", normalize=lambda actor: actor, actor_host=actor_host)
    try:
        with chain(lambda: {"a": {"policy": authority.projection().policy.policy_for("a")}}) as (notice, count):
            authority.directory_notice = notice
            authority.set_agent("a", "always")
            assert count() == 1
            authority.set_agent("a", "always")
            assert count() == 0
    finally:
        authority.close()


def test_a_desired_state_write_sends_one_frame_and_an_unchanged_save_none(tmp_path):
    store = DesiredStateStore(tmp_path / "desired-state.json")
    spec = HarnessLaunchSpec("claude", "a", True)
    with chain(lambda: {"a": {"harnesses": [h.name for h in store.load().harnesses]}}) as (notice, count):
        store.directory_notice = notice
        store.upsert_harness(spec)
        assert count() == 1
        store.save(store.load())
        assert count() == 0
        store.remove_harness("claude", "a")
        assert count() == 1


def test_a_model_binding_write_reports_through_its_desired_state_owner(tmp_path):
    store = DesiredStateStore(tmp_path / "desired-state.json")
    notices = []
    store.directory_notice = lambda actor=None: notices.append(actor)
    store.model_binding_store.clear_agent_bindings("a")
    assert notices == [None]


def test_a_routine_definition_sends_one_frame_and_scheduling_bookkeeping_none(tmp_path):
    store = RoutineStore(tmp_path / "routines.sqlite3")
    row = RoutineRow("r", "agent: a\n", "user:o", True, 0, 0, "[]", 0, 1)
    try:
        with chain(lambda: {"": {"routines": [r.name for r in store.list_routines()]}}) as (notice, count):
            store.directory_notice = notice
            store.apply(routine=row)
            assert count() == 1
            store.apply(status_polled_at_ms=5)
            assert count() == 0
            store.apply(remove_routine="r")
            assert count() == 1
    finally:
        store.close()


def test_a_settled_lifecycle_completion_reports_and_admission_does_not():
    from mobe.core.app.lifecycle.lifecycle_coordinator import BeginOperation, Recovered, _Mailbox

    notices = []
    owner = SimpleNamespace(
        _condition=threading.Condition(), _closing=True, _incoming={"r": "digest"},
        _answer_locked=lambda *args: None, _dispatch_locked=lambda: None,
        directory_notice=lambda: notices.append(None),
    )
    mailbox = _Mailbox(owner)
    mailbox(BeginOperation(None, "r"))
    assert notices == []
    mailbox(Recovered(()))
    assert notices == [None]
