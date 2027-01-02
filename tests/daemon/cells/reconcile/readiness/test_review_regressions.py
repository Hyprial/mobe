"""Native controls for ordering, completion custody, and stopped handoffs."""

from __future__ import annotations

import threading
from dataclasses import replace
from queue import SimpleQueue

import pytest

from mobe.core.domain.cells.reconcile import MemberEffectAction, MemberEffectCompletion, MemberTurnSet
from mobe.core.domain.cells.reconcile.actor import (
    INDEX_REPLAY_LIMIT, MAILBOX_CAPACITY, RECONCILE_ACTOR_GROUP, _CellReconcileHandler,
)
from mobe.core.domain.cells.reconcile.core import _CellReconcileCore
from mobe.core.domain.cells.reconcile.requests import (
    CompleteEffectCommand, FinishWorkCommand, RecheckTurnsCommand, ReconcileRequest,
)
from mobe.kernel import ActorEventKind, ActorState, AdmissionResult
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.test_recovery import _NoOpenWork, _agent_cell, _complete, _facts, _readiness_probe
from tests.daemon.cells.reconcile.test_requests import hosted_index as hosted_index


def _hold_mailbox(monkeypatch):
    marker = object()
    entered, release = threading.Event(), threading.Event()
    dispatch = _CellReconcileHandler._dispatch

    def hold(handler, command):
        if command is marker:
            entered.set()
            assert release.wait(5.0)
        return dispatch(handler, command)

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", hold)
    return marker, entered, release


def _ensure_completion(coordinator):
    (intent,) = coordinator._effects_port.intents
    assert intent.action is MemberEffectAction.ENSURE and intent.spec is not None
    return MemberEffectCompletion(
        intent.fence, intent.attempt_id, intent.action, True, reported_digest=intent.spec.config_digest,
    )


@pytest.mark.parametrize("request_kind", ["begin", "reconcile"])
def test_native_ordered_requests_cannot_pass_pending_member_removal(hosted_index, monkeypatch, request_kind):
    host, coordinator, v1, _ = hosted_index
    key = v1.cell_id
    assert coordinator.reconcile_cell(v1) is not None
    actor = host.find(RECONCILE_ACTOR_GROUP, key)
    assert actor is not None
    coordinator.complete_effect(_ensure_completion(coordinator))
    wait_until(lambda: coordinator.can_admit_work(key, "w1"))
    removed = _agent_cell(v1.binding.value, members=(), revision=2)
    marker, entered, release = _hold_mailbox(monkeypatch)
    admitted_or_returned = threading.Event()
    reply = SimpleQueue()
    tell = type(actor).tell

    def capture_tell(target, command, **options):
        admission = tell(target, command, **options)
        if target.handle == actor.handle and isinstance(command, ReconcileRequest):
            admitted_or_returned.set()
        return admission

    def request():
        if request_kind == "begin":
            result = coordinator.begin_work(key, "w1", "later-work")
        else:
            result = coordinator.reconcile_cell(replace(v1, revision=3))
        reply.put_nowait(result)
        admitted_or_returned.set()

    monkeypatch.setattr(type(actor), "tell", capture_tell)
    caller = threading.Thread(target=request, daemon=True)
    try:
        assert actor.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        assert (INDEX_REPLAY_LIMIT, MAILBOX_CAPACITY) == (64, 128)
        for _ in range(INDEX_REPLAY_LIMIT):
            coordinator.on_index([v1], recheck=("absent",))
        coordinator.on_index([removed])
        assert actor.snapshot().queued == INDEX_REPLAY_LIMIT
        caller.start()
        assert admitted_or_returned.wait(5.0)
    finally:
        release.set()
        if caller.ident is not None:
            caller.join(5.0)
    assert not caller.is_alive()
    assert reply.get_nowait() is (False if request_kind == "begin" else None)
    wait_until(lambda: coordinator._get_last_cell(key) is removed)
    actor.ask(object(), timeout=5.0)
    assert not coordinator.can_admit_work(key, "w1")
    assert [(intent.action, intent.fence.revision) for intent in coordinator._effects_port.intents] == [
        (MemberEffectAction.ENSURE, 1), (MemberEffectAction.STOP, 2),
    ]


@pytest.mark.parametrize("silent", [False, True], ids=["capacity-events", "silent-capacity"])
def test_native_full_mailbox_preserves_completion_with_correct_fence(hosted_index, monkeypatch, silent):
    host, coordinator, v1, _ = hosted_index
    make_sink = coordinator._make_event_sink

    def filter_capacity(key, *context):
        sink = make_sink(key, *context)

        def receive(event):
            if not silent or event.kind not in (ActorEventKind.COMMAND_COMPLETED, ActorEventKind.COMMAND_REJECTED):
                sink(event)

        return receive

    monkeypatch.setattr(coordinator, "_make_event_sink", filter_capacity)
    assert coordinator.reconcile_cell(v1) is not None
    actor = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
    assert actor is not None
    correct = _ensure_completion(coordinator)
    wrong = replace(correct, fence=replace(correct.fence, member="absent"))
    marker, entered, release = _hold_mailbox(monkeypatch)
    settled = []
    complete = _CellReconcileCore.complete_effect

    def track(core, completion):
        snapshot = complete(core, completion)
        settled.append((completion, snapshot is not None))
        return snapshot

    monkeypatch.setattr(_CellReconcileCore, "complete_effect", track)
    try:
        assert actor.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        for _ in range(MAILBOX_CAPACITY):
            assert actor.tell(object()) is AdmissionResult.ACCEPTED
        assert actor.snapshot().queued == MAILBOX_CAPACITY
        for completion in (wrong, correct, correct):
            coordinator.complete_effect(completion)
        assert not settled and not coordinator.can_admit_work(v1.cell_id, "w1")
    finally:
        release.set()
    wait_until(lambda: coordinator.can_admit_work(v1.cell_id, "w1"))
    actor.ask(object(), timeout=5.0)
    assert settled == [(wrong, False), (correct, True)]


def test_native_silent_capacity_retries_pending_index_and_readiness(hosted_index, monkeypatch):
    host, coordinator, v1, v2 = hosted_index
    observer = SimpleQueue()
    make_sink = coordinator._make_event_sink

    def drop_capacity(key, *context):
        sink = make_sink(key, *context)
        return lambda event: sink(event) if event.kind is not ActorEventKind.COMMAND_COMPLETED else None

    monkeypatch.setattr(coordinator, "_readiness_observer", observer)
    monkeypatch.setattr(coordinator, "_make_event_sink", drop_capacity)
    assert coordinator.reconcile_cell(v1) is not None
    actor = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
    assert actor is not None
    marker, entered, release = _hold_mailbox(monkeypatch)
    probe = _readiness_probe(v1)
    try:
        assert actor.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        for _ in range(MAILBOX_CAPACITY):
            assert actor.tell(object()) is AdmissionResult.ACCEPTED
        coordinator.on_index([v2])
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.OVERLOADED
        assert coordinator._get_last_cell(v1.cell_id) is v1 and observer.empty()
    finally:
        release.set()
    member = observer.get(timeout=5.0)
    assert member.receipt.probe == probe and member.member == "w1"
    wait_until(lambda: coordinator._get_last_cell(v1.cell_id) is v2)
    actor.ask(object(), timeout=5.0)
    assert observer.empty()


def test_native_external_stop_with_only_notice_lost_replays_index_once(hosted_index, monkeypatch):
    host, coordinator, v1, v2 = hosted_index
    make_sink = coordinator._make_event_sink
    stopped, applied = SimpleQueue(), SimpleQueue()

    def hold_first_stop(key, *context):
        sink = make_sink(key, *context)

        def receive(event):
            if event.kind is ActorEventKind.CHILD_STOPPED:
                stopped.put_nowait((sink, event))
            else:
                sink(event)

        return receive

    monkeypatch.setattr(coordinator, "_make_event_sink", hold_first_stop)
    assert coordinator.reconcile_cell(v1) is not None
    old = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
    assert old is not None
    marker, entered, release = _hold_mailbox(monkeypatch)
    apply = _CellReconcileCore.apply_document

    def record(core, cell, **options):
        result = apply(core, cell, **options)
        if cell is v2:
            applied.put_nowait((result, options.get("recheck")))
        return result

    monkeypatch.setattr(_CellReconcileCore, "apply_document", record)
    try:
        assert old.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        coordinator.on_index([v2], recheck=("w1",))
        assert old.snapshot().queued == 1 and applied.empty()
        assert not old.stop(0.0)
        assert old.supervision_status()[0] is ActorState.STOPPING
    finally:
        release.set()
    send_late, event = stopped.get(timeout=5.0)
    assert event.handle == old.handle
    snapshot, recheck = applied.get(timeout=5.0)
    assert snapshot is not None and snapshot.effective_revision == 2 and recheck == frozenset({"w1"})
    replacement = host.find(RECONCILE_ACTOR_GROUP, v1.cell_id)
    assert replacement is not None and replacement.handle != old.handle
    send_late(event)
    replacement.ask(object(), timeout=5.0)
    assert applied.empty() and coordinator._get_last_cell(v1.cell_id) is v2
    assert host.find(RECONCILE_ACTOR_GROUP, v1.cell_id).handle == replacement.handle


def test_native_explicit_restart_factory_failure_returns_no_old_snapshot(hosted_index, monkeypatch):
    host, coordinator, v1, _ = hosted_index
    key = v1.cell_id
    assert coordinator.reconcile_cell(v1) is not None
    old = host.find(RECONCILE_ACTOR_GROUP, key)
    assert old is not None
    coordinator.complete_effect(_ensure_completion(coordinator))
    wait_until(lambda: coordinator.can_admit_work(key, "w1"))
    before = coordinator.snapshot(key)
    assert before is not None and key not in coordinator._actor_restarts
    spawn = type(host).spawn
    attempts = []

    def fail_factory(target, spec):
        def fail():
            attempts.append(spec.key)
            raise RuntimeError("injected replacement factory failure")

        return spawn(target, replace(spec, handler_factory=fail))

    monkeypatch.setattr(type(host), "spawn", fail_factory)
    assert coordinator.restart_cell_actor(key) is None
    assert attempts == [key] and host.find(RECONCILE_ACTOR_GROUP, key) is None
    assert old.supervision_status()[0] is ActorState.STOPPED
    assert coordinator.snapshot(key) == before


def _stage_member_removal(coordinator, actor, v2, removed):
    assert (INDEX_REPLAY_LIMIT, MAILBOX_CAPACITY) == (64, 128)
    for _ in range(INDEX_REPLAY_LIMIT):
        coordinator.on_index([v2], recheck=("absent",))
    coordinator.on_index([removed])
    assert actor.snapshot().queued == INDEX_REPLAY_LIMIT
    with coordinator._lock:
        (pending,) = coordinator._actor_restarts[v2.cell_id].pending_index
        assert pending.cell is removed


@pytest.mark.parametrize(("full", "silent"), [(False, False), (True, False), (True, True)],
                         ids=["headroom", "full-events", "full-silent"])
def test_native_replacement_stop_completion_cannot_pass_pending_removal(hosted_index, monkeypatch, full, silent):
    host, coordinator, v1, _ = hosted_index
    key, aid = v1.cell_id, v1.binding.value
    monkeypatch.setattr(coordinator, "_facts_port", _NoOpenWork({(aid, "w1"): _facts(aid, "w1")}))
    if silent:
        make_sink = coordinator._make_event_sink

        def drop_capacity(cell_id, *context):
            sink = make_sink(cell_id, *context)
            return lambda event: sink(event) if event.kind is not ActorEventKind.COMMAND_COMPLETED else None

        monkeypatch.setattr(coordinator, "_make_event_sink", drop_capacity)
    assert coordinator.reconcile_cell(v1) is not None
    coordinator.complete_effect(_ensure_completion(coordinator))
    wait_until(lambda: coordinator.can_admit_work(key, "w1"))
    v2 = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "opus"}}, revision=2)
    removed = _agent_cell(aid, members=(), revision=3)
    assert coordinator.reconcile_cell(v2) is not None
    effects = coordinator._effects_port.intents
    restart = effects[-1]
    assert restart.action is MemberEffectAction.STOP and restart.spec is not None
    actor = host.find(RECONCILE_ACTOR_GROUP, key)
    assert actor is not None
    marker, entered, release = _hold_mailbox(monkeypatch)
    tell = type(actor).tell
    admissions = []
    applied = []
    apply = _CellReconcileCore.apply_document

    def capture(target, command, **options):
        admission = tell(target, command, **options)
        if isinstance(command, CompleteEffectCommand) and command.completion.attempt_id == restart.attempt_id:
            admissions.append(admission)
        return admission

    def record(core, cell, **options):
        result = apply(core, cell, **options)
        if cell is removed:
            applied.append(result)
        return result

    monkeypatch.setattr(type(actor), "tell", capture)
    monkeypatch.setattr(_CellReconcileCore, "apply_document", record)
    try:
        assert actor.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        _stage_member_removal(coordinator, actor, v2, removed)
        if full:
            for _ in range(MAILBOX_CAPACITY - INDEX_REPLAY_LIMIT):
                assert actor.tell(object()) is AdmissionResult.ACCEPTED
        _complete(coordinator, restart)
        assert admissions == [AdmissionResult.OVERLOADED if full else AdmissionResult.ACCEPTED]
    finally:
        release.set()
    wait_until(lambda: coordinator._get_last_cell(key) is removed and len(effects) >= 3)
    actor.ask(object(), timeout=5.0)
    assert [(intent.action, intent.spec is not None) for intent in effects] == [
        (MemberEffectAction.ENSURE, True), (MemberEffectAction.STOP, True), (MemberEffectAction.STOP, False),
    ]
    assert admissions.count(AdmissionResult.ACCEPTED) == 1
    assert len(applied) == 1 and applied[0] is not None and applied[0].effective_revision == 3
    _complete(coordinator, effects[-1])
    wait_until(lambda: not coordinator.snapshot(key).members)
    assert len(effects) == 3


def test_native_finish_releases_slot_without_applying_policy_before_pending_removal(hosted_index, monkeypatch):
    host, coordinator, v1, _ = hosted_index
    key, aid = v1.cell_id, v1.binding.value
    assert coordinator.reconcile_cell(v1) is not None
    coordinator.complete_effect(_ensure_completion(coordinator))
    wait_until(lambda: coordinator.can_admit_work(key, "w1"))
    assert coordinator.begin_work(key, "w1", "work-1")
    v2 = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "allow": ["Read"]}}, revision=2)
    removed = _agent_cell(aid, members=(), revision=3)
    interim = coordinator.reconcile_cell(v2)
    assert interim is not None and interim.members[0].in_flight_work_id == "work-1"
    effects = coordinator._effects_port.intents
    assert [intent.action for intent in effects] == [MemberEffectAction.ENSURE]
    actor = host.find(RECONCILE_ACTOR_GROUP, key)
    assert actor is not None
    marker, entered, release = _hold_mailbox(monkeypatch)
    admitted = SimpleQueue()
    tell = type(actor).tell
    replies = SimpleQueue()

    def capture(target, command, **options):
        admission = tell(target, command, **options)
        if isinstance(command, ReconcileRequest) and isinstance(command.command, FinishWorkCommand):
            admitted.put_nowait(admission)
        return admission

    monkeypatch.setattr(type(actor), "tell", capture)
    caller = threading.Thread(target=lambda: replies.put_nowait(coordinator.finish_work(key, "w1", "work-1")))
    try:
        assert actor.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        _stage_member_removal(coordinator, actor, v2, removed)
        caller.start()
        assert admitted.get(timeout=5.0) is AdmissionResult.ACCEPTED
    finally:
        release.set()
        if caller.ident is not None:
            caller.join(5.0)
    assert not caller.is_alive() and replies.get_nowait() is True
    wait_until(lambda: coordinator._get_last_cell(key) is removed and len(effects) >= 2)
    actor.ask(object(), timeout=5.0)
    (member,) = coordinator.snapshot(key).members
    assert member.in_flight_work_id is None
    assert [(intent.action, intent.fence.revision) for intent in effects] == [
        (MemberEffectAction.ENSURE, 1), (MemberEffectAction.STOP, 3),
    ]
    assert effects[-1].spec is None
    _complete(coordinator, effects[-1])
    wait_until(lambda: not coordinator.snapshot(key).members)


def _observe_removal(monkeypatch, removed):
    applied = []
    apply = _CellReconcileCore.apply_document

    def record(core, cell, **options):
        result = apply(core, cell, **options)
        if cell is removed:
            applied.append(result)
        return result

    monkeypatch.setattr(_CellReconcileCore, "apply_document", record)
    return applied


def _assert_removal_settles(coordinator, actor, removed, earlier, applied):
    key = removed.cell_id
    wait_until(lambda: coordinator._get_last_cell(key) is removed)
    actor.ask(object(), timeout=5.0)
    effects = coordinator._effects_port.intents
    expected = [*earlier, (MemberEffectAction.STOP, removed.revision, False)]
    assert [(intent.action, intent.fence.revision, intent.spec is not None) for intent in effects] == expected
    assert len(applied) == 1 and applied[0] is not None and applied[0].effective_revision == removed.revision
    stop = effects[-1]
    _complete(coordinator, stop)
    wait_until(lambda: not coordinator.snapshot(key).members)
    actor.ask(object(), timeout=5.0)
    assert len(effects) == len(expected) and len(applied) == 1
    return stop


@pytest.mark.parametrize("outcome", ["ensure-failure", "ensure-failure-full", "ensure-adopted", "policy-failure"])
def test_native_non_stop_completion_cannot_pass_pending_removal(hosted_index, monkeypatch, outcome):
    host, coordinator, v1, _ = hosted_index
    key, aid = v1.cell_id, v1.binding.value
    monkeypatch.setattr(coordinator, "_facts_port", _NoOpenWork({(aid, "w1"): _facts(aid, "w1")}))
    assert coordinator.reconcile_cell(v1) is not None
    effects = coordinator._effects_port.intents
    current = v1
    earlier = [(MemberEffectAction.ENSURE, 1, True)]
    if outcome == "policy-failure":
        coordinator.complete_effect(_ensure_completion(coordinator))
        wait_until(lambda: coordinator.can_admit_work(key, "w1"))
        current = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "allow": ["Read"]}}, revision=2)
        assert coordinator.reconcile_cell(current) is not None
        earlier.append((MemberEffectAction.POLICY_APPLY, 2, True))
    assert [(intent.action, intent.fence.revision, intent.spec is not None) for intent in effects] == earlier
    pending = effects[-1]
    assert coordinator.reconcile_cell(current, recheck=("w1",)) is not None
    assert effects[-1] is pending and len(effects) == len(earlier)

    adopted = outcome == "ensure-adopted"
    receipt = MemberEffectCompletion(
        pending.fence, pending.attempt_id, pending.action, adopted,
        adopted=adopted, reported_digest="0" * 64 if adopted else None,
    )
    removed = _agent_cell(aid, members=(), revision=current.revision + 1)
    actor = host.find(RECONCILE_ACTOR_GROUP, key)
    assert actor is not None
    marker, entered, release = _hold_mailbox(monkeypatch)
    applied = _observe_removal(monkeypatch, removed)
    tell, complete = type(actor).tell, _CellReconcileCore.complete_effect
    admissions, settled = [], []

    def capture(target, command, **options):
        admission = tell(target, command, **options)
        if isinstance(command, CompleteEffectCommand) and command.completion == receipt:
            admissions.append(admission)
        return admission

    def track(core, completion):
        result = complete(core, completion)
        settled.append((completion.attempt_id, result is not None))
        return result

    monkeypatch.setattr(type(actor), "tell", capture)
    monkeypatch.setattr(_CellReconcileCore, "complete_effect", track)
    full = outcome == "ensure-failure-full"
    try:
        assert actor.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        _stage_member_removal(coordinator, actor, current, removed)
        if full:
            for _ in range(MAILBOX_CAPACITY - INDEX_REPLAY_LIMIT):
                assert actor.tell(object()) is AdmissionResult.ACCEPTED
        coordinator.complete_effect(receipt)
        assert admissions == [AdmissionResult.OVERLOADED if full else AdmissionResult.ACCEPTED]
    finally:
        release.set()
    stop = _assert_removal_settles(coordinator, actor, removed, earlier, applied)
    assert admissions.count(AdmissionResult.ACCEPTED) == 1
    assert settled == [(receipt.attempt_id, False), (stop.attempt_id, True)]


def test_native_carrier_recheck_cannot_pass_pending_removal(hosted_index, monkeypatch):
    host, coordinator, v1, _ = hosted_index
    key, aid = v1.cell_id, v1.binding.value
    facts = _NoOpenWork({(aid, "w1"): _facts(aid, "w1")})
    turn_open = True
    timers = []
    monkeypatch.setattr(facts, "turns_for", lambda spec: MemberTurnSet(complete=not turn_open))
    monkeypatch.setattr(threading.Timer, "start", lambda timer: timers.append(timer))
    monkeypatch.setattr(coordinator, "_facts_port", facts)
    assert coordinator.reconcile_cell(v1) is not None
    coordinator.complete_effect(_ensure_completion(coordinator))
    wait_until(lambda: coordinator.can_admit_work(key, "w1"))
    v2 = _agent_cell(aid, cell_members={"w1": {"kind": "claude", "model": "opus"}}, revision=2)
    snapshot = coordinator.reconcile_cell(v2)
    assert snapshot is not None and snapshot.members[0].waiting_for_restart_turn
    (timer,) = timers
    assert len(coordinator._effects_port.intents) == 1

    removed = _agent_cell(aid, members=(), revision=3)
    actor = host.find(RECONCILE_ACTOR_GROUP, key)
    assert actor is not None
    marker, entered, release = _hold_mailbox(monkeypatch)
    applied = _observe_removal(monkeypatch, removed)
    admissions = []
    tell = type(actor).tell

    def capture(target, command, **options):
        admission = tell(target, command, **options)
        if isinstance(command, RecheckTurnsCommand):
            admissions.append(admission)
        return admission

    monkeypatch.setattr(type(actor), "tell", capture)
    try:
        assert actor.tell(marker) is AdmissionResult.ACCEPTED and entered.wait(5.0)
        _stage_member_removal(coordinator, actor, v2, removed)
        turn_open = False
        timer.function(*timer.args, **timer.kwargs)
        assert admissions == [AdmissionResult.ACCEPTED]
    finally:
        release.set()
    _assert_removal_settles(coordinator, actor, removed, [(MemberEffectAction.ENSURE, 1, True)], applied)
