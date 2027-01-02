"""Native reconcile handoffs across quarantine, supervision, and recovery failures."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import replace
from queue import SimpleQueue
from unittest.mock import Mock

import pytest

from mobe.core.domain.cells.reconcile import (
    CellReconcileCoordinator, DictLocalMemberFacts, MemberEffectAction, MemberEffectCompletion,
)
from mobe.core.domain.cells.reconcile.actor import MAILBOX_CAPACITY, RECONCILE_ACTOR_GROUP, _CellReconcileHandler
from mobe.core.domain.cells.reconcile.core import _CellReconcileCore
from mobe.core.domain.cells.reconcile.requests import (
    CompleteEffectCommand, RebuildCommand, RecheckTurnsCommand, ReconcileDocCommand,
)
from mobe.kernel import ActorEventKind, ActorSpawnRefused, ActorState, AdmissionResult, create_actor_host
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.test_recovery import (
    _agent_cell, _agent_id, _facts, _readiness_probe, _RecordingEffects,
)
from tests.daemon.cells.reconcile.test_requests import hosted_index as hosted_index


@contextmanager
def _queued_handoff(host, coordinator, initial, queued, monkeypatch, *, tail=None):
    assert coordinator.reconcile_cell(initial) is not None
    old = host.find(RECONCILE_ACTOR_GROUP, initial.cell_id)
    assert old is not None
    stop = type(old).stop
    stopping, release_stop = threading.Event(), threading.Event()
    rebuilding, fail_rebuild = threading.Event(), threading.Event()
    applied = SimpleQueue()
    dispatch = _CellReconcileHandler._dispatch

    def hold_old_stop(actor, timeout=1.0):
        if actor.handle == old.handle:
            stopping.set()
            assert release_stop.wait(5.0)
        return stop(actor, timeout)

    def fail_first_rebuild(handler, command):
        if isinstance(command, RebuildCommand) and not rebuilding.is_set():
            rebuilding.set()
            assert fail_rebuild.wait(5.0)
            raise RuntimeError("fail before restoring the replacement handler")
        result = dispatch(handler, command)
        if isinstance(command, ReconcileDocCommand):
            applied.put_nowait((command.cell, command.recheck, handler.epoch))
        return result

    monkeypatch.setattr(type(old), "stop", hold_old_stop)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", fail_first_rebuild)
    worker = threading.Thread(target=coordinator.restart_cell_actor, args=(initial.cell_id,))
    worker.start()
    try:
        assert stopping.wait(5.0)
        coordinator.on_index([queued], recheck=("w1",))
        if tail is not None:
            coordinator.on_index([tail], recheck=("w2",))
        release_stop.set()
        assert rebuilding.wait(5.0)
        middle = host.find(RECONCILE_ACTOR_GROUP, initial.cell_id)
        assert middle is not None and middle.handle != old.handle
        wait_until(lambda: middle.snapshot().queued == (1 if tail is None else 2))
        yield worker, middle, fail_rebuild, applied
    finally:
        release_stop.set()
        fail_rebuild.set()
        worker.join(5.0)
        assert not worker.is_alive()


def test_supervised_handler_restores_revision_before_retained_index(hosted_index, monkeypatch):
    host, coordinator, v1, _ = hosted_index
    aid = v1.binding.value
    current = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "opus"}}, revision=2)
    stale = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "haiku"}}, revision=1)
    rejected = replace(current, revision=3, params={"cell.members": {"missing": {}}})
    restore = _CellReconcileHandler._rebuild
    restores = []

    def record_restore(handler):
        restores.append(handler.epoch)
        return restore(handler)

    monkeypatch.setattr(_CellReconcileHandler, "_rebuild", record_restore)
    assert coordinator.reconcile_cell(current) is not None
    overlay = coordinator.reconcile_cell(rejected)
    assert overlay is not None and overlay.effective_revision == 2 and overlay.revision == 3
    effects = coordinator._effects_port.intents
    assert [(intent.fence.revision, intent.spec.model) for intent in effects] == [(2, "opus")]
    restores.clear()
    with _queued_handoff(host, coordinator, current, stale, monkeypatch) as (_, middle, fail, applied):
        fail.set()
        document, recheck, epoch = applied.get(timeout=5.0)
        assert document is stale and recheck == frozenset({"w1"})
        middle.ask(object(), timeout=5.0)
        snapshot = coordinator.snapshot(current.cell_id)
        assert snapshot is not None and snapshot.epoch == epoch and epoch != overlay.epoch
        assert snapshot.effective_revision == 2 and snapshot.revision == 3
        assert snapshot.reason == overlay.reason and restores == [epoch]
        assert [(intent.fence.revision, intent.spec.model) for intent in effects] == [(2, "opus"), (2, "opus")]
        assert coordinator._get_last_cell(current.cell_id) is current and applied.empty()


@pytest.mark.parametrize("source", [
    "event", "snapshot", "undelivered", "stopped-actor", "reset", "reset-without-notice", "reset-without-restarted",
])
def test_discarded_index_survives_stop_or_reset(hosted_index, monkeypatch, source):
    host, coordinator, v1, v2 = hosted_index
    observer, quarantined, dead = SimpleQueue(), SimpleQueue(), SimpleQueue()
    monkeypatch.setattr(coordinator, "_readiness_observer", observer)
    authorized = threading.Event()
    spawn = type(host).spawn
    spawned = []

    def observe_spawn(target, spec):
        factory, event_sink, undelivered_sink = spec.handler_factory, spec.event_sink, spec.undelivered_sink
        first = True

        def build():
            nonlocal first
            if not first and not authorized.is_set():
                raise RuntimeError("exhaust the native supervision budget")
            first = False
            return factory()

        def event(event):
            if event.kind is ActorEventKind.RESTART_SCHEDULED and source == "reset-without-notice" and authorized.is_set():
                raise RuntimeError("drop the reset scheduling notice")
            if event.kind is ActorEventKind.CHILD_FAILED:
                return
            if event.kind is ActorEventKind.CHILD_RESTARTED and source == "reset-without-restarted":
                return
            if event.kind is ActorEventKind.CHILD_QUARANTINED:
                if source == "event":
                    event_sink(event)
                quarantined.put_nowait((event, event_sink))
                return
            event_sink(event)

        def undelivered(command, reason):
            if reason == "quarantined" and (source == "undelivered" or source.startswith("reset")) and undelivered_sink is not None:
                undelivered_sink(command, reason)
            if reason == "quarantined":
                dead.put_nowait(command)

        actor = spawn(target, replace(spec, handler_factory=build, event_sink=event, undelivered_sink=undelivered))
        spawned.append(actor.handle)
        return actor

    monkeypatch.setattr(type(host), "spawn", observe_spawn)
    with _queued_handoff(host, coordinator, v1, v2, monkeypatch) as (worker, middle, fail, applied):
        fail.set()
        old_event, old_sink = quarantined.get(timeout=5.0)
        assert old_event.handle == middle.handle
        assert dead.get(timeout=5.0).cell is v2
        worker.join(5.0)
        assert not worker.is_alive() and middle.snapshot().state is ActorState.QUARANTINED
        probe = _readiness_probe(v1)
        if source == "snapshot":
            assert coordinator._probe_actor_readiness(probe) is AdmissionResult.CLOSED
        if source.startswith("reset"):
            authorized.set()
            assert middle.reset()
            assert applied.get(timeout=5.0)[:2] == (v2, frozenset({"w1"}))
            wait_until(lambda: coordinator._stop_recovery_thread is None)
            tail = replace(v2, revision=3)
            coordinator.on_index([tail], recheck=("w2",))
            assert applied.get(timeout=5.0)[:2] == (tail, frozenset({"w2"}))
            assert middle.ask(object(), timeout=5.0).effective_revision == 3
            assert applied.empty() and v1.cell_id not in coordinator._actor_restarts
            assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
            assert observer.get(timeout=5.0).receipt.actor_epoch == coordinator.snapshot(v1.cell_id).epoch
            return
        effects = list(coordinator._effects_port.intents)
        assert middle.stop(5.0) and not middle.reset()
        other = _agent_cell(_agent_id("b"), cell_members={"w1": {}})
        other_initial = coordinator.reconcile_cell(other)
        assert other_initial is not None and other_initial.effective_revision == 1
        assert applied.get(timeout=5.0) == (other, frozenset(), other_initial.epoch)
        actors = list(spawned)
        tail = replace(v2, revision=3, params={**v2.params, "ext.flag": True})
        for revision in range(2, 12):
            other = replace(other, revision=revision)
            coordinator.on_index([replace(tail), other])
            assert applied.get(timeout=5.0)[:2] == (other, frozenset())
        handoff = coordinator._actor_restarts[v1.cell_id]
        retained = [command.cell for command in handoff.pending_index]
        assert retained == [v2, tail] and retained[1] is not tail
        assert not handoff.admitted_index
        conflict = replace(tail, params={**tail.params, "ext.flag": 1})
        coordinator.on_index([conflict, tail])
        retained = [command.cell for command in handoff.pending_index]
        assert len(retained) == 4 and retained[2] is conflict and retained[3] is tail
        coordinator.on_index([tail], recheck=("w1",))
        coordinator.on_index([tail], recheck=("w2",))
        coordinator.on_index([conflict])
        assert coordinator._ensure_actor(v1.cell_id) is None
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.CLOSED
        assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id) is None
        assert spawned == actors and coordinator._effects_port.intents == effects
        assert applied.empty() and observer.empty()
        authorized.set()
        assert coordinator.restart_cell_actor(v1.cell_id) is not None
        records = [applied.get(timeout=5.0)[:2] for _ in range(7)]
        assert records == [
            (v2, frozenset({"w1"})), (tail, frozenset()), (conflict, frozenset()),
            (tail, frozenset()), (tail, frozenset({"w1"})), (tail, frozenset({"w2"})), (conflict, frozenset()),
        ]
        assert records[2][0] is records[6][0] is conflict
        replacement = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
        assert replacement is not None and replacement.handle not in actors
        old_sink(old_event)
        old_sink(replace(old_event, kind=ActorEventKind.CHILD_STOPPED))
        replacement.ask(object(), timeout=5.0)
        current = coordinator._ensure_actor(v1.cell_id)
        assert current is not None and current.handle == replacement.handle
        assert len(spawned) == len(actors) + 1 and applied.empty()
        assert coordinator._get_last_cell(v1.cell_id) == tail
        latest_effects = coordinator._effects_port.intents[len(effects):]
        assert [intent.action for intent in latest_effects] == [MemberEffectAction.ENSURE]
        intent = latest_effects[0]
        assert intent.spec is not None
        coordinator.complete_effect(MemberEffectCompletion(
            intent.fence, intent.attempt_id, intent.action, True, reported_digest=intent.spec.config_digest,
        ))
        replacement.ask(object(), timeout=5.0)
        snapshot = coordinator.snapshot(v1.cell_id)
        assert snapshot is not None and snapshot.reason == "revision-conflict"
        assert snapshot.revision == snapshot.effective_revision == 3
        assert not coordinator.can_admit_work(v1.cell_id, "w1")
        assert v1.cell_id not in coordinator._actor_restarts


@pytest.mark.parametrize("external_stop", [True, False], ids=["external-stop", "normal-supervision"])
def test_accepted_handoff_progresses_without_observer(hosted_index, monkeypatch, external_stop):
    host, coordinator, v1, v2 = hosted_index
    make_factory = coordinator._make_factory
    constructing, release_factory = threading.Event(), threading.Event()
    built = []

    def wrap_factory(key, incarnation):
        build = make_factory(key, incarnation)
        first = True

        def factory():
            nonlocal first
            if not first:
                constructing.set()
                assert release_factory.wait(5.0)
            first = False
            handler = build()
            built.append(handler.epoch)
            return handler

        return factory

    monkeypatch.setattr(coordinator, "_make_factory", wrap_factory)
    with _queued_handoff(host, coordinator, v1, v2, monkeypatch) as (worker, middle, fail, applied):
        try:
            fail.set()
            assert constructing.wait(5.0)
            worker.join(5.0)
            assert not worker.is_alive()
            assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id).handle == middle.handle
            assert len(built) == 2 and applied.empty()
            if external_stop:
                assert not middle.stop(0.0) and middle.snapshot().state is ActorState.STOPPING
            else:
                assert middle.snapshot().state is ActorState.RESTART_PENDING
            release_factory.set()
            document, recheck, epoch = applied.get(timeout=5.0)
            current = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
            assert current is not None and (current.handle != middle.handle) is external_stop
            assert len(built) == (4 if external_stop else 3) and epoch == built[-1]
            assert document is v2 and recheck == frozenset({"w1"})
            current.ask(object(), timeout=5.0)
            assert applied.empty() and coordinator._get_last_cell(v1.cell_id) is v2
            wait_until(lambda: coordinator._stop_recovery_thread is None)
        finally:
            release_factory.set()


@pytest.mark.parametrize("with_tail", [False, True], ids=["single-publication", "native-fifo-tail"])
def test_second_restore_failure_resumes_the_dequeued_index_first(hosted_index, monkeypatch, with_tail):
    host, coordinator, v1, v2 = hosted_index
    v3 = replace(v2, revision=3)
    cell_id = v1.cell_id
    applied, admitted, restarted = SimpleQueue(), [], SimpleQueue()
    apply = _CellReconcileCore.apply_document
    make_sink = coordinator._make_event_sink

    def record_apply(core, cell, *, recheck=frozenset()):
        result = apply(core, cell, recheck=recheck)
        if recheck:
            applied.put_nowait((cell.revision, recheck, core.epoch))
        return result

    def record_restarts(key, incarnation):
        sink = make_sink(key, incarnation)

        def on_event(event):
            sink(event)
            if event.kind is ActorEventKind.CHILD_RESTARTED:
                restarted.put_nowait(incarnation.epoch)

        return on_event

    initial = coordinator.reconcile_cell(v1)
    assert initial is not None
    old = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert old is not None
    tell = type(old).tell

    def record_tell(actor, command, **options):
        admission = tell(actor, command, **options)
        if isinstance(command, ReconcileDocCommand) and admission is AdmissionResult.ACCEPTED:
            admitted.append(command.cell.revision)
        return admission

    monkeypatch.setattr(_CellReconcileCore, "apply_document", record_apply)
    monkeypatch.setattr(coordinator, "_make_event_sink", record_restarts)
    monkeypatch.setattr(type(old), "tell", record_tell)
    with _queued_handoff(host, coordinator, v1, v2, monkeypatch, tail=v3 if with_tail else None) as (
        worker, middle, release, _,
    ):
        replacement_epoch = coordinator._incarnations[cell_id].epoch
        assert replacement_epoch is not None and replacement_epoch != initial.epoch
        facts = coordinator._facts_port
        facts_for = facts.facts_for
        failed = SimpleQueue()
        first_restore = True

        def fail_facts_once(agent_id, member):
            nonlocal first_restore
            if first_restore:
                first_restore = False
                failed.put_nowait((agent_id, member, middle.snapshot().queued))
                raise RuntimeError("fail restoring V1 after native dequeue")
            return facts_for(agent_id, member)

        monkeypatch.setattr(facts, "facts_for", fail_facts_once)
        release.set()
        second_epoch = restarted.get(timeout=5.0)
        agent_id, member, queued = failed.get(timeout=5.0)
        assert (agent_id, member) == (v1.binding.value, "w1")
        assert queued == (2 if with_tail else 1)
        third_epoch = restarted.get(timeout=5.0)
        assert len({replacement_epoch, second_epoch, third_epoch}) == 3
        worker.join(5.0)
        assert not worker.is_alive()
        assert applied.get(timeout=5.0) == (2, frozenset({"w1"}), third_epoch)
        if not with_tail:
            coordinator.on_index([v3], recheck=("w2",))
        assert applied.get(timeout=5.0) == (3, frozenset({"w2"}), third_epoch)
        middle.ask(object(), timeout=5.0)
        assert cell_id not in coordinator._actor_restarts
        assert middle.snapshot().queued == 0 and coordinator._get_last_cell(cell_id) is v3
        assert admitted == [2, 3] and applied.empty() and restarted.empty()

    assert middle.stop(5.0)
    assert coordinator.restart_cell_actor(cell_id) is not None
    latest = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert latest is not None and latest.handle != middle.handle
    latest.ask(object(), timeout=5.0)
    assert admitted == [2, 3] and applied.empty() and latest.snapshot().queued == 0


@pytest.mark.parametrize("publish_before_failure", [True, False], ids=["running", "restart-pending"])
@pytest.mark.parametrize("with_tail", [False, True], ids=["single-publication", "native-fifo-tail"])
def test_normal_supervision_retains_an_index_after_restore_fails(
    hosted_index, monkeypatch, publish_before_failure, with_tail,
):
    host, coordinator, v1, v2 = hosted_index
    cell_id = v1.cell_id
    v3 = replace(v2, revision=3)
    poison = object()
    entered, release_turn = threading.Event(), threading.Event()
    constructing, release_factory = threading.Event(), threading.Event()
    applied, restore_depth = SimpleQueue(), SimpleQueue()
    built, admitted = [], []
    make_factory = coordinator._make_factory
    dispatch, apply = _CellReconcileHandler._dispatch, _CellReconcileCore.apply_document

    def wrap_factory(key, incarnation):
        build = make_factory(key, incarnation)

        def factory():
            if len(built) == 1:
                constructing.set()
                assert release_factory.wait(5.0)
            handler = build()
            built.append(handler.epoch)
            return handler

        return factory

    def fail_turn(handler, command):
        if command is poison:
            entered.set()
            assert release_turn.wait(5.0)
            raise RuntimeError("fail the turn ahead of the index")
        return dispatch(handler, command)

    def record_apply(core, cell, *, recheck=frozenset()):
        snapshot = apply(core, cell, recheck=recheck)
        if recheck:
            applied.put_nowait((cell.revision, recheck, core.epoch))
        return snapshot

    monkeypatch.setattr(coordinator, "_make_factory", wrap_factory)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", fail_turn)
    monkeypatch.setattr(_CellReconcileCore, "apply_document", record_apply)
    initial = coordinator.reconcile_cell(v1)
    assert initial is not None and built == [initial.epoch]
    actor = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert actor is not None
    tell, facts_for = type(actor).tell, coordinator._facts_port.facts_for

    def record_tell(target, command, **options):
        admission = tell(target, command, **options)
        if isinstance(command, ReconcileDocCommand) and admission is AdmissionResult.ACCEPTED:
            admitted.append((target.handle, command.cell.revision, command.recheck))
        return admission

    def fail_first_restore(agent_id, member):
        if len(built) == 2:
            assert (agent_id, member) == (v1.binding.value, "w1")
            restore_depth.put_nowait(actor.snapshot().queued)
            raise RuntimeError("fail restoring V1 after the index leaves the mailbox")
        return facts_for(agent_id, member)

    def publish_index():
        coordinator.on_index([v2], recheck=("w1",))
        if with_tail:
            coordinator.on_index([v3], recheck=("w2",))

    monkeypatch.setattr(type(actor), "tell", record_tell)
    monkeypatch.setattr(coordinator._facts_port, "facts_for", fail_first_restore)
    expected = [(2, frozenset({"w1"}))] + ([(3, frozenset({"w2"}))] if with_tail else [])
    first_admissions = [(actor.handle, revision, recheck) for revision, recheck in expected]
    try:
        assert actor.tell(poison) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        if publish_before_failure:
            assert actor.snapshot().state is ActorState.RUNNING
            publish_index()
        release_turn.set()
        assert constructing.wait(5.0) and actor.snapshot().state is ActorState.RESTART_PENDING
        if not publish_before_failure:
            publish_index()
        assert admitted == first_admissions and actor.snapshot().queued == len(expected) and applied.empty()
    finally:
        release_turn.set()
        release_factory.set()

    assert restore_depth.get(timeout=5.0) == len(expected)
    recorded = [applied.get(timeout=5.0) for _ in expected]
    assert len(built) == len(set(built)) == 3 and recorded == [(*item, built[-1]) for item in expected]
    actor.ask(object(), timeout=5.0)
    assert coordinator._get_last_cell(cell_id) is (v3 if with_tail else v2)
    assert cell_id not in coordinator._actor_restarts and applied.empty()
    assert actor.stop(5.0) and coordinator.restart_cell_actor(cell_id) is not None
    replacement = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert replacement is not None and replacement.handle != actor.handle
    replacement.ask(object(), timeout=5.0)
    assert admitted == first_admissions and applied.empty() and restore_depth.empty()


@pytest.mark.parametrize("overflow", [False, True], ids=["duplicates-and-waterline", "native-overload"])
def test_replacement_preserves_index_handoff_until_applied(hosted_index, monkeypatch, overflow):
    host, coordinator, v1, v2 = hosted_index
    cell_id = v1.cell_id
    v3 = replace(v2, revision=3)
    assert coordinator.reconcile_cell(v1) is not None
    old = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert old is not None and old.stop(5.0)
    rebuilding, release = threading.Event(), threading.Event()
    applied = SimpleQueue()
    attempts = []
    dispatch, tell = _CellReconcileHandler._dispatch, type(old).tell

    def hold_rebuild(handler, command):
        if isinstance(command, RebuildCommand) and not rebuilding.is_set():
            rebuilding.set()
            assert release.wait(5.0)
        result = dispatch(handler, command)
        if isinstance(command, ReconcileDocCommand):
            applied.put_nowait((command.cell.revision, command.recheck, handler.epoch))
        return result

    def fill_mailbox(actor, limit):
        for _ in range(limit - actor.snapshot().queued):
            assert tell(actor, object()) is AdmissionResult.ACCEPTED
        assert actor.snapshot().queued == limit

    def record_tell(actor, command, **options):
        if isinstance(command, ReconcileDocCommand) and command.cell is v3 and overflow and len(attempts) == 1:
            fill_mailbox(actor, MAILBOX_CAPACITY)
        admission = tell(actor, command, **options)
        if isinstance(command, ReconcileDocCommand):
            attempts.append((command.cell, admission))
        return admission

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", hold_rebuild)
    monkeypatch.setattr(type(old), "tell", record_tell)
    coordinator.on_index([v2], recheck=("w1",))
    try:
        assert rebuilding.wait(5.0)
        middle = host.find(RECONCILE_ACTOR_GROUP, cell_id)
        assert middle is not None and middle.handle != old.handle
        with coordinator._lock:
            assert middle.snapshot().queued == 1 and applied.empty()
            handoff = coordinator._actor_restarts.get(cell_id)
            assert handoff is not None and not (handoff.active or handoff.old_actor or handoff.pending_index)
            (admitted,) = handoff.admitted_index
            assert admitted.cell is v2 and not handoff.restoring_index
            if not overflow:
                for _ in range(MAILBOX_CAPACITY - 1):
                    coordinator.on_index([replace(v2)])
                assert middle.snapshot().queued == 1 and attempts == [(v2, AdmissionResult.ACCEPTED)]
                fill_mailbox(middle, MAILBOX_CAPACITY // 2)
            coordinator.on_index([v3], recheck=("w2",))
            prefix = [(v2, AdmissionResult.ACCEPTED)]
            if overflow:
                prefix.append((v3, AdmissionResult.OVERLOADED))
            assert attempts == prefix
            (retained,) = handoff.pending_index
            assert retained.cell is v3 and retained.recheck == frozenset({"w2"})
    finally:
        release.set()

    rev2, rev3 = (applied.get(timeout=5.0) for _ in range(2))
    epoch = rev2[2]
    assert [rev2, rev3] == [(2, frozenset({"w1"}), epoch), (3, frozenset({"w2"}), epoch)]
    wait_until(lambda: middle.snapshot().queued == 0)
    middle.ask(object(), timeout=5.0)
    assert cell_id not in coordinator._actor_restarts and coordinator._get_last_cell(cell_id) is v3
    assert middle.stop(5.0) and coordinator.restart_cell_actor(cell_id) is not None
    replacement = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert replacement is not None and replacement.handle != middle.handle
    replacement.ask(object(), timeout=5.0)
    assert attempts == [*prefix, (v3, AdmissionResult.ACCEPTED)] and applied.empty()
    assert cell_id not in coordinator._actor_restarts and cell_id not in coordinator._stop_recoveries


@pytest.mark.parametrize("lose_epoch", [False, True], ids=["retry-current", "discard-old-epoch"])
def test_full_mailbox_reserves_effect_completion_before_index_replay(hosted_index, monkeypatch, lose_epoch):
    host, coordinator, v1, _ = hosted_index
    cell_id = v1.cell_id
    assert coordinator.reconcile_cell(v1) is not None
    old = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert old is not None
    stop, tell = type(old).stop, type(old).tell
    rebuild, complete = _CellReconcileHandler._rebuild, _CellReconcileCore.complete_effect
    stopping, release_stop = threading.Event(), threading.Event()
    rebuilding, release_rebuild = threading.Event(), threading.Event()
    admissions, attempts, settled = [], [], []

    def hold_stop(actor, timeout=1.0):
        if actor.handle == old.handle:
            stopping.set()
            assert release_stop.wait(5.0)
        return stop(actor, timeout)

    def hold_rebuild(handler):
        snapshot = rebuild(handler)
        if not rebuilding.is_set():
            rebuilding.set()
            assert release_rebuild.wait(5.0)
            if lose_epoch:
                raise RuntimeError("retire the epoch while its completion is held")
        return snapshot

    def observe_tell(actor, command, **options):
        admission = tell(actor, command, **options)
        if isinstance(command, CompleteEffectCommand):
            attempts.append((command.completion.attempt_id, admission))
        if isinstance(command, (CompleteEffectCommand, ReconcileDocCommand)) and admission is AdmissionResult.ACCEPTED:
            admissions.append(command)
        return admission

    def observe_completion(core, completion):
        snapshot = complete(core, completion)
        settled.append((completion.attempt_id, snapshot is not None))
        return snapshot

    def completion_for(intent):
        assert intent.spec is not None
        return MemberEffectCompletion(
            intent.fence, intent.attempt_id, intent.action, True, reported_digest=intent.spec.config_digest,
        )

    monkeypatch.setattr(type(old), "stop", hold_stop)
    monkeypatch.setattr(type(old), "tell", observe_tell)
    monkeypatch.setattr(_CellReconcileHandler, "_rebuild", hold_rebuild)
    monkeypatch.setattr(_CellReconcileCore, "complete_effect", observe_completion)
    worker = threading.Thread(target=coordinator.restart_cell_actor, args=(cell_id,))
    worker.start()
    try:
        assert stopping.wait(5.0)
        for sequence in range(MAILBOX_CAPACITY + 2):
            coordinator.on_index([v1], recheck=(f"absent-{sequence}",))
        release_stop.set()
        assert rebuilding.wait(5.0)
        middle = host.find(RECONCILE_ACTOR_GROUP, cell_id)
        assert middle is not None and middle.handle != old.handle
        effects = coordinator._effects_port.intents
        rejected = completion_for(effects[-1])
        assert rejected.fence.epoch != effects[0].fence.epoch
        with coordinator._lock:
            staged = middle.snapshot().queued
            pending = len(coordinator._actor_restarts[cell_id].pending_index)
            for _ in range(MAILBOX_CAPACITY - staged):
                assert middle.tell(object()) is AdmissionResult.ACCEPTED
            assert middle.snapshot().queued == MAILBOX_CAPACITY
            coordinator.complete_effect(rejected)
            assert attempts == [(rejected.attempt_id, AdmissionResult.OVERLOADED)]
            coordinator.complete_effect(rejected)
            assert attempts == [(rejected.attempt_id, AdmissionResult.OVERLOADED)]
            admissions.clear()
        assert settled == [] and not coordinator.can_admit_work(cell_id, "w1")
        release_rebuild.set()
        if lose_epoch:
            wait_until(lambda: effects[-1].fence.epoch != rejected.fence.epoch)
            wait_until(lambda: cell_id not in coordinator._actor_restarts and middle.snapshot().queued == 0)
            assert attempts == [(rejected.attempt_id, AdmissionResult.OVERLOADED)]
            assert settled == [] and not coordinator.can_admit_work(cell_id, "w1")
            accepted = completion_for(effects[-1])
            coordinator.complete_effect(accepted)
        else:
            accepted = rejected
        wait_until(lambda: coordinator.can_admit_work(cell_id, "w1"))
        wait_until(lambda: cell_id not in coordinator._actor_restarts and middle.snapshot().queued == 0)
        middle.ask(object(), timeout=5.0)
        assert 0 < staged < MAILBOX_CAPACITY and pending > 0
        assert settled == [(accepted.attempt_id, True)]
        assert attempts.count((accepted.attempt_id, AdmissionResult.ACCEPTED)) == 1
        if not lose_epoch:
            assert admissions[0] == CompleteEffectCommand(accepted)
            assert any(isinstance(command, ReconcileDocCommand) for command in admissions[1:])
    finally:
        release_stop.set()
        release_rebuild.set()
        worker.join(5.0)
        assert not worker.is_alive()


@pytest.mark.parametrize("failure", ["factory", "refused"])
def test_failed_replacement_retries_after_another_key_advances(hosted_index, monkeypatch, failure):
    host, coordinator, v1, v2 = hosted_index
    other = _agent_cell(_agent_id("b"), cell_members={"w1": {}})
    other_v2 = replace(other, revision=2)
    for cell in (v1, other):
        assert coordinator.reconcile_cell(cell) is not None
        actor = host.find(RECONCILE_ACTOR_GROUP, cell.cell_id)
        assert actor is not None and actor.stop(5.0)
    spawn = type(host).spawn
    dispatch = _CellReconcileHandler._dispatch
    attempted, allow_a = threading.Event(), threading.Event()
    applied = SimpleQueue()
    refused = []

    def fail_spawn(target, spec):
        if spec.key != v1.cell_id or allow_a.is_set():
            return spawn(target, spec)
        attempted.set()
        refused.append(spec.key)
        if failure == "refused":
            raise ActorSpawnRefused("temporary refusal")

        def fail():
            raise RuntimeError("temporary replacement factory failure")

        return spawn(target, replace(spec, handler_factory=fail))

    def record(handler, command):
        result = dispatch(handler, command)
        if isinstance(command, ReconcileDocCommand):
            applied.put_nowait((command.cell, command.recheck))
        return result

    monkeypatch.setattr(type(host), "spawn", fail_spawn)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", record)
    coordinator.on_index([v2], recheck=("w1",))
    assert attempted.wait(5.0) and refused and applied.empty()
    coordinator.on_index([other_v2])
    assert applied.get(timeout=5.0) == (other_v2, frozenset())
    assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id) is None
    allow_a.set()
    assert applied.get(timeout=5.0) == (v2, frozenset({"w1"}))
    current = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
    assert current is not None
    current.ask(object(), timeout=5.0)
    assert applied.empty() and coordinator._get_last_cell(v1.cell_id) is v2
    wait_until(lambda: coordinator._stop_recovery_thread is None)


@pytest.mark.parametrize("shutdown", [True, False], ids=["silent-host-shutdown", "replacement-rechecks"])
def test_stop_cancels_only_the_old_turn_recheck(hosted_index, monkeypatch, shutdown):
    host, coordinator, v1, v2 = hosted_index
    cell_id = v1.cell_id
    snapshot = coordinator.reconcile_cell(v1)
    old = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert old is not None and snapshot is not None and len(snapshot.members) == 1
    started = []
    monkeypatch.setattr(threading.Timer, "start", lambda timer: started.append(timer))

    def publish_waiting(snapshot):
        waiting = replace(snapshot, members=(replace(snapshot.members[0], waiting_for_restart_turn=True),))
        coordinator._publish_snapshot(cell_id, waiting)

    publish_waiting(snapshot)
    (old_timer,) = started
    assert coordinator._turn_rechecks[cell_id] is old_timer and not old_timer.finished.is_set()
    assert (host.shutdown() if shutdown else old.stop(5.0))
    assert old_timer.finished.is_set() and not coordinator._turn_rechecks
    old_timer.function(*old_timer.args, **old_timer.kwargs)
    assert started == [old_timer] and not coordinator._turn_rechecks

    if shutdown:
        spawn = type(host).spawn
        attempts = SimpleQueue()

        def record_spawn(target, spec):
            attempts.put_nowait(spec.key)
            return spawn(target, spec)

        monkeypatch.setattr(type(host), "spawn", record_spawn)
        coordinator.on_index([v2])
        assert attempts.get(timeout=5.0) == cell_id
        wait_until(lambda: coordinator._stop_recovery_thread is None)
        coordinator.on_index([replace(v2, revision=3)])
        publish_waiting(snapshot)
        assert attempts.empty() and coordinator._get_last_cell(cell_id) is v1
        assert started == [old_timer] and not coordinator._turn_rechecks
        return

    rebuilt = coordinator.restart_cell_actor(cell_id)
    current = host.find(RECONCILE_ACTOR_GROUP, cell_id)
    assert rebuilt is not None and rebuilt.epoch != snapshot.epoch
    assert current is not None and current.handle != old.handle
    dispatch, rechecked = _CellReconcileHandler._dispatch, SimpleQueue()

    def record_recheck(handler, command):
        result = dispatch(handler, command)
        if isinstance(command, RecheckTurnsCommand):
            rechecked.put_nowait((handler.epoch, command.epoch))
        return result

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", record_recheck)
    publish_waiting(rebuilt)
    assert len(started) == 2
    current_timer = started[1]
    old_timer.function(*old_timer.args, **old_timer.kwargs)
    assert coordinator._turn_rechecks[cell_id] is current_timer and not current_timer.finished.is_set()
    current_timer.function(*current_timer.args, **current_timer.kwargs)
    assert rechecked.get(timeout=5.0) == (rebuilt.epoch, rebuilt.epoch)
    current.ask(object(), timeout=5.0)
    assert len(started) == 2 and not coordinator._turn_rechecks and rechecked.empty()


@pytest.mark.parametrize("close_first", [False, True], ids=["resume-with-next-key", "close-without-worker"])
def test_first_recovery_thread_start_failure(hosted_index, monkeypatch, close_first):
    host, coordinator, v1, v2 = hosted_index
    other = _agent_cell(_agent_id("b"), cell_members={"w1": {}})
    other_v2 = replace(other, revision=2)
    for cell in (v1, other):
        assert coordinator.reconcile_cell(cell) is not None
        actor = host.find(RECONCILE_ACTOR_GROUP, cell.cell_id)
        assert actor is not None and actor.stop(5.0)
    start, join = threading.Thread.start, threading.Thread.join
    rejected, joined = [], []

    def reject_once(worker):
        if worker.name == "cell-reconcile-recovery" and not rejected:
            rejected.append(worker)
            raise RuntimeError("injected thread start failure")
        return start(worker)

    def record_join(worker, timeout=None):
        joined.append(worker)
        return join(worker, timeout)

    monkeypatch.setattr(threading.Thread, "start", reject_once)
    monkeypatch.setattr(threading.Thread, "join", record_join)
    coordinator.on_index([v2])
    assert len(rejected) == 1 and coordinator._stop_recovery_thread is None
    if not close_first:
        coordinator.on_index([other_v2])
        wait_until(lambda: coordinator._get_last_cell(v1.cell_id) is v2)
        wait_until(lambda: coordinator._get_last_cell(other.cell_id) is other_v2)
        wait_until(lambda: coordinator._stop_recovery_thread is None)
    coordinator.close()
    assert rejected[0].ident is None and rejected[0] not in joined


def test_abnormal_recovery_exit_leaves_handoff_to_successor(hosted_index, monkeypatch):
    host, coordinator, v1, v2 = hosted_index
    assert coordinator.reconcile_cell(v1) is not None
    old = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
    assert old is not None and old.stop(5.0)
    attempts, exited = [], SimpleQueue()
    spawn = type(host).spawn

    def abort_once(target, spec):
        if not attempts:
            attempts.append(threading.current_thread())
            raise SystemExit("injected abnormal recovery exit")
        return spawn(target, spec)

    monkeypatch.setattr(type(host), "spawn", abort_once)
    monkeypatch.setattr(threading, "excepthook", exited.put_nowait)
    coordinator.on_index([v2])
    error = exited.get(timeout=5.0)
    assert error.exc_type is SystemExit and error.thread is attempts[0]
    error.thread.join(5.0)
    assert not error.thread.is_alive()
    wait_until(lambda: coordinator._get_last_cell(v1.cell_id) is v2)
    wait_until(lambda: coordinator._stop_recovery_thread is None)


@pytest.mark.parametrize("cross_thread", [False, True], ids=["main-thread", "cross-thread"])
def test_close_cancels_backoff_and_recovery_thread_exits(hosted_index, monkeypatch, cross_thread):
    host, coordinator, v1, v2 = hosted_index
    assert coordinator.reconcile_cell(v1) is not None
    old = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
    assert old is not None and old.stop(5.0)
    spawn = type(host).spawn
    cancel = coordinator._stop_recovery_cancel
    entered = threading.Event()
    wait = cancel.wait

    def backoff(_timeout):
        entered.set()
        return wait(5.0)

    def fail_spawn(target, spec):
        if spec.key == v1.cell_id:
            raise ActorSpawnRefused("park recovery in retry backoff")
        return spawn(target, spec)

    monkeypatch.setattr(cancel, "wait", backoff)
    monkeypatch.setattr(type(host), "spawn", fail_spawn)
    coordinator.on_index([v2])
    assert entered.wait(5.0)
    recovery = coordinator._stop_recovery_thread
    assert recovery is not None and recovery.is_alive()
    if cross_thread:
        closer = threading.Thread(target=coordinator.close)
        closer.start()
        closer.join(5.0)
        assert not closer.is_alive()
    else:
        coordinator.close()
        assert not recovery.is_alive()
    recovery.join(5.0)
    assert cancel.is_set() and not recovery.is_alive() and coordinator._stop_recovery_thread is None
    assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id) is None
    assert coordinator._get_last_cell(v1.cell_id) is v1


@pytest.mark.parametrize("first_admission", [*AdmissionResult, pytest.param(None, id="close")])
def test_native_readiness_replays_index_and_recheck_after_reserved_stop(
    monkeypatch: pytest.MonkeyPatch, first_admission: AdmissionResult | None
) -> None:
    aid = _agent_id()
    v1 = _agent_cell(aid, cell_members={"w1": {}})
    v2 = _agent_cell(
        aid, members=(("w1", "harness"), ("w2", "harness")), cell_members={"w1": {}, "w2": {}}, revision=2,
    )
    host = create_actor_host()
    coordinator = CellReconcileCoordinator(
        facts_port=DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")}),
        effects_port=_RecordingEffects(), actor_host=host,
    )
    stopping = threading.Event()
    release_stop = threading.Event()
    rebuilt = SimpleQueue()
    admissions = SimpleQueue()
    applied = SimpleQueue()
    attempts = []
    dispatch = _CellReconcileHandler._dispatch
    worker = threading.Thread(target=lambda: rebuilt.put_nowait(coordinator.restart_cell_actor(v1.cell_id)))

    def watch_dispatch(handler, command):
        result = dispatch(handler, command)
        if isinstance(command, ReconcileDocCommand) and command.cell is v2:
            applied.put_nowait((handler.epoch, command.recheck))
        return result

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", watch_dispatch)
    try:
        initial = coordinator.reconcile_cell(v1)
        assert initial is not None and initial.effective_revision == 1
        actor = host.find("cell-reconcile", v1.cell_id)
        assert actor is not None
        stop, tell = type(actor).stop, type(actor).tell

        def pause_stop(target, timeout=1.0):
            if target.handle == actor.handle:
                stopping.set()
                assert release_stop.wait(5.0)
            return stop(target, timeout)

        def watch_index(target, command, **options):
            if not isinstance(command, ReconcileDocCommand):
                return tell(target, command, **options)
            attempts.append((target.handle, command))
            admission = first_admission if len(attempts) == 1 else AdmissionResult.ACCEPTED
            if admission in (None, AdmissionResult.ACCEPTED):
                admission = tell(target, command, **options)
            admissions.put_nowait(admission)
            return admission

        monkeypatch.setattr(type(actor), "stop", pause_stop)
        monkeypatch.setattr(type(actor), "tell", watch_index)
        worker.start()
        assert stopping.wait(5.0)
        coordinator.on_index([v2], recheck=("w1",))
        assert not attempts and coordinator._get_last_cell(v1.cell_id) is v1
        if first_admission is None:
            coordinator.close()
        release_stop.set()
        restart_snapshot = rebuilt.get(timeout=5.0)
        if first_admission is None:
            assert host.find("cell-reconcile", v1.cell_id) is None
            assert not attempts and applied.empty() and coordinator._get_last_cell(v1.cell_id) is v1
            return
        assert restart_snapshot is not None and restart_snapshot.effective_revision == 1
        assert admissions.get(timeout=5.0) is first_admission
        if first_admission is not AdmissionResult.ACCEPTED:
            assert admissions.get(timeout=5.0) is AdmissionResult.ACCEPTED
        assert applied.get(timeout=5.0) == (restart_snapshot.epoch, frozenset({"w1"}))
        snapshot = coordinator.snapshot(v1.cell_id)
        assert snapshot is not None and snapshot.effective_revision == 2
        assert snapshot.epoch == restart_snapshot.epoch != initial.epoch
        replacement = host.find("cell-reconcile", v1.cell_id)
        assert replacement is not None and replacement.handle != actor.handle
        assert attempts == [(replacement.handle, ReconcileDocCommand(v2, frozenset({"w1"})))] * (
            1 if first_admission is AdmissionResult.ACCEPTED else 2
        )
    finally:
        release_stop.set()
        if worker.ident is not None:
            worker.join(5.0)
            assert not worker.is_alive()
        coordinator.close()
        assert host.shutdown()


def test_native_readiness_reprobe_of_stopped_business_actor_has_no_effects(
    hosted_index, monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    host, coordinator, v1, _ = hosted_index
    monkeypatch.chdir(tmp_path)
    connect = Mock(side_effect=AssertionError("readiness reached SQLite"))
    monkeypatch.setattr(sqlite3, "connect", connect)
    facts = Mock(wraps=coordinator._facts_port)
    monkeypatch.setattr(coordinator, "_facts_port", facts)
    observer, receipts = SimpleQueue(), SimpleQueue()
    accept = coordinator._accept_actor_readiness
    monkeypatch.setattr(coordinator, "_readiness_observer", observer)
    monkeypatch.setattr(coordinator, "_accept_actor_readiness", receipts.put_nowait)

    initial = coordinator.reconcile_cell(v1)
    assert initial is not None and initial.effective_revision == 1
    effects = coordinator._effects_port.intents
    assert facts.facts_for.called and [intent.action for intent in effects] == [MemberEffectAction.ENSURE]
    facts.reset_mock()
    old = host.find("cell-reconcile", v1.cell_id)
    assert old is not None and old.stop(5.0)

    probe = _readiness_probe(v1)
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    receipt = receipts.get(timeout=5.0)
    assert receipt.probe == probe and receipt.actor_epoch != initial.epoch and observer.empty()
    for confirmed in (False, True):
        if confirmed:
            accept(receipt)
            assert observer.get_nowait().receipt == receipt and observer.empty()
        assert facts.mock_calls == [] and len(effects) == 1
        connect.assert_not_called()
        assert list(tmp_path.iterdir()) == []

    rebuilt = coordinator.restart_cell_actor(v1.cell_id)
    assert rebuilt is not None and rebuilt.effective_revision == 1
    assert rebuilt.epoch not in (initial.epoch, receipt.actor_epoch)
    assert facts.facts_for.called and len(effects) == 2
    assert effects[-1].action is MemberEffectAction.ENSURE and effects[-1].fence.epoch == rebuilt.epoch
