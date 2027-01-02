"""Native reset admission and coordinator cleanup at the optional ABI boundary."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from queue import SimpleQueue

import pytest

from mobe.core.domain.cells.reconcile import (
    CellReconcileCoordinator, DictLocalMemberFacts, MemberEffectAction, MemberEffectCompletion, MemberTurnSet,
)
from mobe.core.domain.cells.reconcile.actor import MAILBOX_CAPACITY, RECONCILE_ACTOR_GROUP, _CellReconcileHandler
from mobe.core.domain.cells.reconcile.requests import CompleteEffectCommand, ReconcileDocCommand
from mobe.core.engine import STATE_AUTHORITY, SupervisionPolicy
from mobe.core.engine.port import ActorEngineConfig
from mobe.core.engine.port.config import ActorBackendUnavailableError
from mobe.kernel import ActorEventKind, ActorState, AdmissionResult, create_actor_host
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.test_recovery import _facts, _readiness_probe, _RecordingEffects
from tests.daemon.cells.reconcile.test_requests import hosted_index as hosted_index


@pytest.mark.parametrize("queued_before_failure", [False, True], ids=["direct", "backlog"])
def test_native_reset_keeps_index_order_across_admission_race(hosted_index, monkeypatch, queued_before_failure):
    _, _, v1, v2 = hosted_index
    v3 = replace(v2, revision=3)
    aid = v1.binding.value
    observer = SimpleQueue()
    host = create_actor_host(ActorEngineConfig(policies={
        STATE_AUTHORITY: SupervisionPolicy(0, 10.0, 0.0, 0.0, 0.0),
    }))
    coordinator = CellReconcileCoordinator(
        facts_port=DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")}),
        effects_port=_RecordingEffects(), actor_host=host, readiness_observer=observer,
    )
    failing, fail = threading.Event(), threading.Event()
    admitting, admit = threading.Event(), threading.Event()
    failure_reported, reset_scheduled = threading.Event(), threading.Event()
    applied = SimpleQueue()
    fault = object()
    dispatch = _CellReconcileHandler._dispatch
    apply_document = _CellReconcileHandler._apply_document
    spawn = type(host).spawn

    def fail_in_handler(handler, command):
        if command is fault:
            failing.set()
            assert fail.wait(5.0)
            raise RuntimeError("force isolation before index admission")
        return dispatch(handler, command)

    def record_application(handler, command):
        result = apply_document(handler, command)
        if command.cell is v2 or command.cell is v3:
            applied.put_nowait((command.cell, command.recheck, handler.epoch))
        return result

    def record_events(target, spec):
        sink = spec.event_sink

        def event(event):
            if event.kind is ActorEventKind.CHILD_FAILED:
                failure_reported.set()
            if event.kind is ActorEventKind.RESTART_SCHEDULED:
                reset_scheduled.set()
            sink(event)

        return spawn(target, replace(spec, event_sink=event))

    def pause_admission(target, command, **options):
        if isinstance(command, ReconcileDocCommand) and command.cell is v3 and not admitting.is_set():
            admitting.set()
            assert admit.wait(5.0)
        return tell(target, command, **options)

    monkeypatch.setattr(type(host), "spawn", record_events)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", fail_in_handler)
    monkeypatch.setattr(_CellReconcileHandler, "_apply_document", record_application)
    try:
        assert coordinator.reconcile_cell(v1) is not None
        actor = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
        assert actor is not None
        old_generation = actor.snapshot().generation
        probe = _readiness_probe(v1)
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        previous = observer.get(timeout=5.0).receipt
        tell = type(actor).tell
        monkeypatch.setattr(type(actor), "tell", pause_admission)
        assert actor.tell(fault) is AdmissionResult.ACCEPTED
        assert failing.wait(5.0)
        expected = []
        if queued_before_failure:
            coordinator.on_index([v2], recheck=("w1",))
            expected.append((v2, frozenset({"w1"})))
        assert actor.snapshot().queued == len(expected)
        expected.append((v3, frozenset({"w2"})))
        with ThreadPoolExecutor(max_workers=2) as workers:
            try:
                publish = workers.submit(coordinator.on_index, [v3], recheck=("w2",))
                assert admitting.wait(5.0)
                fail.set()
                assert failure_reported.wait(5.0)
                assert actor.snapshot().state is ActorState.QUARANTINED
                reset = workers.submit(actor.reset)
                assert reset_scheduled.wait(5.0)
                assert actor.snapshot().state is ActorState.RESTART_PENDING
                admit.set()
                publish.result(5.0)
                assert reset.result(5.0)
            finally:
                fail.set()
                admit.set()
        wait_until(lambda: actor.snapshot().generation == old_generation + 1)
        records = [applied.get(timeout=5.0) for _ in expected]
        assert [record[:2] for record in records] == expected
        epoch = records[-1][2]
        assert epoch != previous.actor_epoch and all(record[2] == epoch for record in records)
        assert actor.ask(object(), timeout=5.0).effective_revision == 3
        assert applied.empty() and v1.cell_id not in coordinator._actor_restarts
        wait_until(lambda: coordinator._actor_readiness_receipt(v1.cell_id) is not None)
        assert coordinator._actor_readiness_receipt(v1.cell_id).actor_epoch == epoch
        assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id).handle == actor.handle
    finally:
        fail.set()
        admit.set()
        coordinator.close()
        assert host.shutdown()


@pytest.mark.parametrize("dropped", [None, ActorEventKind.RESTART_SCHEDULED, ActorEventKind.CHILD_RESTARTED], ids=[
    "notices-delivered", "schedule-dropped", "restarted-dropped",
])
def test_native_restarted_actor_never_returns_previous_readiness(hosted_index, monkeypatch, dropped):
    host, coordinator, v1, v2 = hosted_index
    v3 = replace(v2, revision=3)
    probe = _readiness_probe(v1)
    restoring, restore = threading.Event(), threading.Event()
    observer, observed_before_restart, applied = SimpleQueue(), SimpleQueue(), SimpleQueue()
    admitted = []
    failing, fail = threading.Event(), threading.Event()
    fault = object()
    spawn = type(host).spawn
    dispatch = _CellReconcileHandler._dispatch
    apply_document = _CellReconcileHandler._apply_document

    def observe_spawn(target, spec):
        sink = spec.event_sink

        def event(event):
            if event.kind is ActorEventKind.CHILD_FAILED:
                return
            if event.kind is ActorEventKind.CHILD_RESTARTED:
                observed_before_restart.put_nowait((event.generation, coordinator._actor_readiness_receipt(v1.cell_id)))
            if event.kind is not dropped:
                sink(event)

        return spawn(target, replace(spec, event_sink=event))

    def fail_in_handler(handler, command):
        if command is fault:
            failing.set()
            assert fail.wait(5.0)
            raise RuntimeError("restart before the queued index is applied")
        return dispatch(handler, command)

    def record_application(handler, command):
        if command.cell is v2:
            restoring.set()
            assert restore.wait(5.0)
        result = apply_document(handler, command)
        if command.cell is v2 or command.cell is v3:
            applied.put_nowait((command.cell, command.recheck, handler.epoch))
        return result

    monkeypatch.setattr(coordinator, "_readiness_observer", observer)
    monkeypatch.setattr(type(host), "spawn", observe_spawn)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", fail_in_handler)
    monkeypatch.setattr(_CellReconcileHandler, "_apply_document", record_application)
    try:
        assert coordinator.reconcile_cell(v1) is not None
        actor = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
        assert actor is not None
        generation = actor.snapshot().generation
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        previous = observer.get(timeout=5.0).receipt
        assert coordinator._actor_readiness_receipt(v1.cell_id) == previous
        tell = type(actor).tell

        def record_admission(target, command, **options):
            admission = tell(target, command, **options)
            if isinstance(command, ReconcileDocCommand) and admission is AdmissionResult.ACCEPTED:
                admitted.append((command.cell, command.recheck))
            return admission

        monkeypatch.setattr(type(actor), "tell", record_admission)
        assert actor.tell(fault) is AdmissionResult.ACCEPTED
        assert failing.wait(5.0)
        coordinator.on_index([v2], recheck=("w1",))
        assert actor.snapshot().queued == 1
        fail.set()
        assert observed_before_restart.get(timeout=5.0) == (generation + 1, None)
        assert restoring.wait(5.0)
        coordinator.on_index([v3], recheck=("w2",))
        restore.set()
        first, second = applied.get(timeout=5.0), applied.get(timeout=5.0)
        expected = [(v2, frozenset({"w1"})), (v3, frozenset({"w2"}))]
        assert [first[:2], second[:2]] == expected
        assert first[2] == second[2] != previous.actor_epoch
        wait_until(lambda: coordinator._actor_readiness_receipt(v1.cell_id) is not None)
        assert coordinator._actor_readiness_receipt(v1.cell_id).actor_epoch == second[2]
        assert actor.ask(object(), timeout=5.0).effective_revision == 3
        wait_until(lambda: coordinator._stop_recovery_thread is None)
        assert admitted == expected
        assert applied.empty() and observer.empty() and v1.cell_id not in coordinator._actor_restarts
    finally:
        fail.set()
        restore.set()


@pytest.mark.parametrize("overload", [True, False], ids=["completion-overloaded", "turn-recheck"])
def test_native_new_handler_recovers_before_effect_progress(hosted_index, monkeypatch, overload):
    host, coordinator, cell, _ = hosted_index
    cell_id = cell.cell_id
    failing, fail = threading.Event(), threading.Event()
    recovering, recover = threading.Event(), threading.Event()
    rebuilding, rebuild_done = threading.Event(), threading.Event()
    turn_ended = threading.Event()
    fault = object()
    dispatch, rebuild = _CellReconcileHandler._dispatch, _CellReconcileHandler._rebuild
    make_sink = coordinator._make_event_sink
    recover_actor = coordinator._recover_stopped_actor
    effects = coordinator._effects_port.intents
    admitted = []

    def event_sink(key, incarnation):
        sink = make_sink(key, incarnation)
        return lambda event: sink(event) if event.kind is not ActorEventKind.CHILD_RESTARTED else None

    def hold_recovery(key, restart):
        recovering.set()
        assert recover.wait(10.0)
        return recover_actor(key, restart)

    def dispatch_fault(handler, command):
        if command is fault:
            failing.set()
            assert fail.wait(5.0)
            raise RuntimeError("restart with an in-flight effect and queued index")
        return dispatch(handler, command)

    def hold_rebuild(handler):
        snapshot = rebuild(handler)
        if len(effects) > 1 and overload:
            rebuilding.set()
            assert rebuild_done.wait(5.0)
        return snapshot

    monkeypatch.setattr(coordinator, "_make_event_sink", event_sink)
    monkeypatch.setattr(coordinator, "_recover_stopped_actor", hold_recovery)
    monkeypatch.setattr(coordinator._facts_port, "turns_for", lambda spec: MemberTurnSet(complete=turn_ended.is_set()))
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", dispatch_fault)
    monkeypatch.setattr(_CellReconcileHandler, "_rebuild", hold_rebuild)
    try:
        initial = coordinator.reconcile_cell(cell)
        assert initial is not None and len(effects) == 1
        actor = host.find(RECONCILE_ACTOR_GROUP, cell_id)
        assert actor is not None
        tell = type(actor).tell

        def record_tell(target, command, **options):
            admission = tell(target, command, **options)
            if isinstance(command, CompleteEffectCommand):
                admitted.append(admission)
            return admission

        monkeypatch.setattr(type(actor), "tell", record_tell)
        assert actor.tell(fault) is AdmissionResult.ACCEPTED
        assert failing.wait(5.0)
        coordinator.on_index([cell])
        assert actor.snapshot().queued == 1
        fail.set()
        assert recovering.wait(5.0)
        if overload:
            assert rebuilding.wait(5.0)
            for _ in range(MAILBOX_CAPACITY - actor.snapshot().queued):
                assert actor.tell(object()) is AdmissionResult.ACCEPTED
            assert actor.snapshot().queued == MAILBOX_CAPACITY
        else:
            actor.ask(object(), timeout=5.0)
        current = effects[-1]
        assert len(effects) == 2 and current.fence.epoch != initial.epoch and current.spec is not None
        coordinator.complete_effect(MemberEffectCompletion(
            current.fence, current.attempt_id, current.action, True,
            reported_digest=current.spec.config_digest if overload else "0" * 64, adopted=not overload,
        ))
        if overload:
            assert admitted == [AdmissionResult.OVERLOADED]
            rebuild_done.set()
            wait_until(lambda: coordinator.can_admit_work(cell_id, "w1"))
            assert admitted.count(AdmissionResult.ACCEPTED) == 1
        else:
            actor.ask(object(), timeout=5.0)
            assert coordinator.snapshot(cell_id).members[0].waiting_for_restart_turn
            turn_ended.set()
            wait_until(lambda: len(effects) == 3)
            assert effects[-1].action is MemberEffectAction.STOP and admitted == [AdmissionResult.ACCEPTED]
        assert not recover.is_set()
    finally:
        fail.set()
        rebuild_done.set()
        recover.set()


def test_native_empty_generation_recovery_does_not_replace_stopped_actor(hosted_index, monkeypatch):
    host, coordinator, cell, _ = hosted_index
    cell_id = cell.cell_id
    building, built = threading.Event(), threading.Event()
    recovering, recover = threading.Event(), threading.Event()
    fault = object()
    make_factory = coordinator._make_factory
    recover_actor = coordinator._recover_stopped_actor
    dispatch = _CellReconcileHandler._dispatch

    def pause_restart_factory(key, incarnation):
        factory = make_factory(key, incarnation)

        def build():
            handler = factory()
            if incarnation.actor is not None:
                building.set()
                assert built.wait(5.0)
            return handler

        return build

    def pause_recovery(key, restart):
        recovering.set()
        assert recover.wait(10.0)
        return recover_actor(key, restart)

    def dispatch_fault(handler, command):
        if command is fault:
            raise RuntimeError("restart an actor with no pending index")
        return dispatch(handler, command)

    monkeypatch.setattr(coordinator, "_make_factory", pause_restart_factory)
    monkeypatch.setattr(coordinator, "_recover_stopped_actor", pause_recovery)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", dispatch_fault)
    try:
        assert coordinator.reconcile_cell(cell) is not None
        actor = host.find(RECONCILE_ACTOR_GROUP, cell_id)
        assert actor is not None
        generation = actor.snapshot().generation
        assert actor.tell(fault) is AdmissionResult.ACCEPTED
        assert building.wait(5.0) and recovering.wait(5.0)
        with ThreadPoolExecutor(max_workers=1) as workers:
            stopped = workers.submit(actor.stop, 5.0)
            try:
                wait_until(lambda: actor.snapshot().state is ActorState.STOPPING)
            finally:
                built.set()
            assert stopped.result(5.0)
        assert actor.snapshot().generation == generation
        assert host.find(RECONCILE_ACTOR_GROUP, cell_id) is None
        recover.set()
        wait_until(lambda: coordinator._stop_recovery_thread is None)
        assert host.find(RECONCILE_ACTOR_GROUP, cell_id) is None
    finally:
        built.set()
        recover.set()


@pytest.mark.parametrize("missing_method", ["supervision_status", "tell_to_retained_mailbox"])
def test_native_reconcile_does_not_reserve_actor_on_older_abi(hosted_index, monkeypatch, missing_method):
    host, coordinator, v1, _ = hosted_index
    native = host.engine._native

    class OlderAbi:
        def __getattr__(self, name):
            if name == missing_method:
                raise AttributeError(name)
            return getattr(native, name)

    monkeypatch.setattr(host.engine, "_native", OlderAbi())
    for invoke in (lambda: coordinator.reconcile_cell(v1), lambda: coordinator.restart_cell_actor(v1.cell_id)):
        with pytest.raises(ActorBackendUnavailableError, match=missing_method):
            invoke()
        assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id) is None
        assert v1.cell_id not in coordinator._actor_restarts
    coordinator.close()
    assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id) is None
