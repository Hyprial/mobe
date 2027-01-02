"""The hosted reconcile coordinator never blocks on an actor that cannot answer (I6-2)."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import replace
from queue import SimpleQueue
from typing import Any, cast

import pytest

from mobe.core.domain.cells.model import Cell, CellBinding, CellMember, CellScope
from mobe.core.domain.cells.reconcile import (
    CellReconcileCoordinator,
    DictLocalMemberFacts,
    MemberEffectIntent,
)
from mobe.core.domain.cells.reconcile.requests import (
    BeginWorkCommand,
    FinishWorkCommand,
    ReconcileReply,
    ReconcileRequest,
    ReconcileRequestRefused,
    settle_request,
)
from mobe.core.engine import ActorSnapshot
from mobe.kernel import (
    ActorEvent,
    ActorEventKind,
    ActorHandle,
    ActorSpec,
    ActorState,
    AdmissionResult,
    create_actor_host,
    subject_cell_id,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.test_recovery import (
    _agent_cell,
    _agent_id,
    _assert_new_readiness,
    _facts,
    _readiness_probe,
    readiness_only as readiness_only,
)
from tests.daemon.cells.runtime.cell_runtime_support import authority_for

STALL_S = 3.0
PROMPT_S = 1.0


class _Effects:
    def __init__(self) -> None:
        self.intents: list[MemberEffectIntent] = []

    def submit(self, intent: MemberEffectIntent) -> None:
        self.intents.append(intent)


class _StalledActor:
    """Script admission and model overload as a full mailbox of parked commands."""

    def __init__(self, admission: AdmissionResult) -> None:
        self.handle = ActorHandle("readiness-test", "stalled-actor")
        self.mailbox_capacity: int
        self.admission = admission
        self.told: list[object] = []
        self._queued = 0
        self.asked = threading.Event()

    def tell(self, command: object, *, require_retained_mailbox: bool = False) -> AdmissionResult:
        self.told.append(command)
        admission = self.admission
        if admission is AdmissionResult.ACCEPTED:
            self._queued += 1
        return admission

    def ask(self, _command: object, *, timeout: float = 5.0) -> object:
        self.asked.set()
        threading.Event().wait(timeout)
        raise TimeoutError("stalled actor")

    def snapshot(self) -> ActorSnapshot:
        return ActorSnapshot(
            handle=self.handle,
            state=ActorState.RUNNING,
            generation=1,
            queued=self.mailbox_capacity if self.admission is AdmissionResult.OVERLOADED else self._queued,
            in_flight=0,
            failures_in_window=0,
        )

    def supervision_status(self) -> tuple[ActorState, int, int | None]:
        return ActorState.RUNNING, 1, None

    def stop(self, _timeout: float = 1.0) -> bool:
        return True


class _Host:
    def __init__(self, actor: _StalledActor) -> None:
        self.actor = actor

    def require_retained_mailbox_support(self) -> None:
        self.actor.supervision_status()

    def find(self, _group: str, _key: str) -> None:
        return None

    def spawn(self, spec: ActorSpec) -> _StalledActor:
        self.actor.mailbox_capacity = spec.mailbox_capacity
        self.handler = spec.handler_factory()
        self.event_sink = spec.event_sink
        return self.actor


def _cell() -> Cell:
    agent_id = f"a.{uuid.uuid4().hex[:24]}a"
    return Cell(
        cell_id=subject_cell_id("agent", agent_id),
        kind="agent",
        authority=authority_for("user:owner1"),
        scope=CellScope.of_org(),
        binding=CellBinding.subject(agent_id),
        name="worker",
        members=(CellMember("w1", "harness"),),
        revision=1,
    )


def _coordinator(actor: _StalledActor) -> tuple[CellReconcileCoordinator, Cell]:
    coordinator = CellReconcileCoordinator(
        facts_port=DictLocalMemberFacts({}),
        effects_port=_Effects(),
        actor_host=_Host(actor),  # type: ignore[arg-type]
        request_timeout_s=STALL_S,
    )
    cell = _cell()
    coordinator.on_index([cell])
    return coordinator, cell


def test_refused_admission_answers_at_once_without_a_blocking_ask() -> None:
    actor = _StalledActor(AdmissionResult.OVERLOADED)
    coordinator, cell = _coordinator(actor)
    try:
        started = time.monotonic()
        assert coordinator.begin_work(cell.cell_id, "w1", "work-1") is False
        assert coordinator.finish_work(cell.cell_id, "w1", "work-1") is False
        assert time.monotonic() - started < PROMPT_S
        assert not actor.asked.is_set()
    finally:
        coordinator.close()


def test_close_releases_a_caller_waiting_for_an_accepted_request() -> None:
    actor = _StalledActor(AdmissionResult.ACCEPTED)
    coordinator, cell = _coordinator(actor)
    told_before = len(actor.told)
    results: list[bool] = []
    caller = threading.Thread(
        target=lambda: results.append(coordinator.begin_work(cell.cell_id, "w1", "work-1")),
        daemon=True,
    )
    caller.start()
    try:
        wait_until(lambda: len(actor.told) > told_before or actor.asked.is_set())
        started = time.monotonic()
        coordinator.close()
        caller.join(PROMPT_S)
        assert not caller.is_alive()
        assert time.monotonic() - started < PROMPT_S
        assert results == [False]
        assert not actor.asked.is_set()
    finally:
        coordinator.close()
        caller.join(STALL_S + 1)


def test_a_handler_interrupt_reaches_the_caller_as_a_refusal_not_the_raw_error() -> None:
    request = ReconcileRequest(FinishWorkCommand("w1", "work-1"), ReconcileReply())

    def interrupted(_command: object) -> object:
        raise KeyboardInterrupt("handler interrupted")

    with pytest.raises(KeyboardInterrupt):
        settle_request(request, interrupted)
    with pytest.raises(ReconcileRequestRefused, match="KeyboardInterrupt"):
        request.reply.wait(PROMPT_S)


def test_begin_work_whose_caller_gave_up_never_claims_a_slot() -> None:
    reply = ReconcileReply()
    with pytest.raises(TimeoutError):
        reply.wait(0.0)
    dispatched: list[object] = []

    def dispatch(command: object) -> object:
        dispatched.append(command)
        return True

    assert settle_request(ReconcileRequest(BeginWorkCommand("w1", "work-1"), reply), dispatch) is False
    assert dispatched == []
    late_finish = ReconcileRequest(FinishWorkCommand("w1", "work-1"), ReconcileReply())
    late_finish.reply.fail(TimeoutError("caller gave up"))
    assert settle_request(late_finish, dispatch) is True
    assert dispatched == [late_finish.command]


@pytest.mark.parametrize("refusal", [AdmissionResult.OVERLOADED, AdmissionResult.CLOSED])
def test_readiness_probe_keeps_refused_members_and_deduplicates_current_request(
    refusal: AdmissionResult,
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler
    from mobe.core.domain.cells.reconcile.requests import ActorReadinessProbe, ActorReadinessReceipt

    observer = SimpleQueue()
    actor = _StalledActor(refusal)
    host = _Host(actor)
    effects = _Effects()
    coordinator = CellReconcileCoordinator(
        facts_port=DictLocalMemberFacts({}),
        effects_port=effects,
        actor_host=host,  # type: ignore[arg-type]
        readiness_observer=observer,
    )
    cell = _cell()
    probe = ActorReadinessProbe(
        cell_id=cell.cell_id,
        agent_id=cell.binding.value,
        entity_token="entity-1",
        route_epoch=1,
        request_id="request-1",
        held_digest="held-1",
        members=frozenset({"w1"}),
    )
    try:
        assert coordinator._probe_actor_readiness(probe) is refusal
        assert len(actor.told) == 1
        assert coordinator._actor_readiness_receipt(cell.cell_id) is None
        assert observer.empty()

        assert coordinator._probe_actor_readiness(
            replace(probe, held_digest="conflict")
        ) is AdmissionResult.CLOSED
        assert len(actor.told) == 1
        handler = cast(_CellReconcileHandler, host.handler)
        coordinator._accept_actor_readiness(ActorReadinessReceipt(probe, handler.epoch))
        assert coordinator._actor_readiness_receipt(cell.cell_id) is None
        assert observer.empty()

        actor.admission = AdmissionResult.ACCEPTED
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        assert len(actor.told) == 2
        assert coordinator._actor_readiness_receipt(cell.cell_id) is None
        assert observer.empty()

        observed = []
        accept = handler._accept_readiness
        assert accept is not None

        def capture(receipt):
            observed.append((handler._loaded_registration, handler.epoch, receipt))
            accept(receipt)

        handler._accept_readiness = capture
        handler(actor.told[1])
        receipt = coordinator._actor_readiness_receipt(cell.cell_id)
        assert receipt is not None and receipt.probe == probe
        assert observed == [(probe, receipt.actor_epoch, receipt)]
        notice = observer.get_nowait()
        assert (notice.receipt, notice.member) == (receipt, "w1")
        host.handler(actor.told[1])
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        assert len(actor.told) == 2
        assert observer.empty()
        assert coordinator.snapshot(cell.cell_id) is None
        assert not coordinator.can_admit_work(cell.cell_id, "w1")
        assert not actor.asked.is_set()
        assert effects.intents == []

        assert host.event_sink is not None
        host.event_sink(ActorEvent(ActorEventKind.CHILD_FAILED, actor.handle, 1))
        assert coordinator._actor_readiness_receipt(cell.cell_id) is None
        for invalid_epoch in (None, ""):
            coordinator._accept_actor_readiness(ActorReadinessReceipt(probe, cast(Any, invalid_epoch)))
            assert coordinator._actor_readiness_receipt(cell.cell_id) is None
            assert observer.empty()
    finally:
        coordinator.close()


def test_readiness_overload_retries_only_the_current_route_until_close() -> None:
    from mobe.core.domain.cells.reconcile.requests import ActorReadinessCommand, ActorReadinessProbe

    actor = _StalledActor(AdmissionResult.OVERLOADED)
    host = _Host(actor)
    observer = SimpleQueue()
    coordinator = CellReconcileCoordinator(
        facts_port=DictLocalMemberFacts({}), effects_port=_Effects(),
        actor_host=host,  # type: ignore[arg-type]
        readiness_observer=observer,
    )
    cell = _cell()
    original = ActorReadinessProbe(
        cell.cell_id, cell.binding.value, "entity-1", 1, "request-1", "held-1", frozenset({"w1"}),
    )
    replacement = replace(original, route_epoch=2, request_id="request-2")
    try:
        assert coordinator._probe_actor_readiness(original) is AdmissionResult.OVERLOADED
        assert coordinator._probe_actor_readiness(replacement) is AdmissionResult.OVERLOADED
        assert host.event_sink is not None
        progress = ActorEvent(ActorEventKind.COMMAND_COMPLETED, actor.handle, 1)
        with coordinator._lock:
            actor.admission = AdmissionResult.ACCEPTED
            host.event_sink(replace(progress, handle=ActorHandle("other", "stalled-actor")))
            assert len(actor.told) == 2
            host.event_sink(progress)
            host.event_sink(progress)
            assert len(actor.told) == 3
        retried = actor.told[-1]
        assert isinstance(retried, ActorReadinessCommand) and retried.probe == replacement
        assert observer.empty()
        host.handler(retried)
        assert observer.get_nowait().receipt.probe == replacement

        actor.admission = AdmissionResult.OVERLOADED
        latest = replace(replacement, route_epoch=3, request_id="request-3")
        assert coordinator._probe_actor_readiness(latest) is AdmissionResult.OVERLOADED
        coordinator.close()
        actor.admission = AdmissionResult.ACCEPTED
        host.event_sink(progress)
        assert len(actor.told) == 4 and observer.empty()
    finally:
        coordinator.close()


def test_native_readiness_waits_for_processing_and_does_not_wait_for_siblings(
    readiness_only, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler

    host, coordinator, observer = readiness_only
    a = _agent_cell(_agent_id("a"), members=(("w1", "harness"), ("w2", "harness")))
    b = _agent_cell(_agent_id("b"))
    park = object()
    parked = threading.Event()
    park_failed = threading.Event()
    parked_epochs = SimpleQueue()
    release_probe = threading.Event()
    effect_entered = threading.Event()
    release_effect = threading.Event()
    held_effect = SimpleQueue()
    dispatch = _CellReconcileHandler._dispatch

    def controlled_dispatch(handler, command):
        if command is park:
            parked_epochs.put_nowait(handler.epoch)
            parked.set()
            try:
                assert release_probe.wait(5.0)
            except BaseException:
                park_failed.set()
                raise
            return None
        return dispatch(handler, command)

    def simulate_member_effect() -> None:
        try:
            held_effect.put_nowait(observer.get(timeout=5.0))
        finally:
            effect_entered.set()
        release_effect.wait(5.0)

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", controlled_dispatch)
    actor = coordinator._ensure_actor(a.cell_id)
    assert actor is not None and actor.tell(park) is AdmissionResult.ACCEPTED
    worker = threading.Thread(target=simulate_member_effect, daemon=True)
    try:
        assert parked.wait(5.0)
        a_epoch = parked_epochs.get_nowait()
        a_generation = actor.snapshot().generation
        assert coordinator._probe_actor_readiness(_readiness_probe(a)) is AdmissionResult.ACCEPTED
        assert actor.snapshot().queued == 1
        assert coordinator._actor_readiness_receipt(a.cell_id) is None
        assert observer.empty()
        assert host.find("cell-reconcile", a.cell_id) is not None

        assert coordinator._probe_actor_readiness(_readiness_probe(b)) is AdmissionResult.ACCEPTED
        b_notice = observer.get(timeout=5.0)
        assert b_notice.receipt.probe == _readiness_probe(b) and b_notice.member == "w1"
        assert coordinator._actor_readiness_receipt(b.cell_id) == b_notice.receipt
        assert not release_probe.is_set() and not park_failed.is_set() and observer.empty()
        a_snapshot = actor.snapshot()
        assert a_snapshot.generation == a_generation and a_snapshot.queued == 1
        assert coordinator._actor_readiness_receipt(a.cell_id) is None
        assert coordinator.snapshot(a.cell_id) is None and coordinator.snapshot(b.cell_id) is None

        worker.start()
        release_probe.set()
        assert effect_entered.wait(5.0)
        first = held_effect.get_nowait()
        sibling = observer.get(timeout=5.0)
        assert worker.is_alive() and not release_effect.is_set()
        assert first.receipt == sibling.receipt == coordinator._actor_readiness_receipt(a.cell_id)
        assert first.receipt.probe == _readiness_probe(a)
        assert first.receipt.actor_epoch == a_epoch and not park_failed.is_set()
        assert (first.member, sibling.member) == ("w1", "w2")
        assert observer.empty()
        assert coordinator.snapshot(a.cell_id) is None and coordinator.snapshot(b.cell_id) is None
        assert not any(coordinator.can_admit_work(a.cell_id, member) for member in ("w1", "w2"))
    finally:
        release_probe.set()
        release_effect.set()
        if worker.ident is not None:
            worker.join(5.0)
            assert not worker.is_alive()


@pytest.mark.parametrize("queued", [127, 128])
def test_native_readiness_resumes_after_supervised_restart_with_a_busy_mailbox(
    readiness_only, monkeypatch: pytest.MonkeyPatch, queued: int
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler
    from mobe.core.domain.cells.reconcile.requests import ActorReadinessCommand, RebuildCommand

    _, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=(("w1", "harness"), ("w2", "harness")))
    probe = _readiness_probe(cell)
    poison, filler = object(), object()
    parked = SimpleQueue()
    release_turn = threading.Event()
    admissions = SimpleQueue()
    dispatch = _CellReconcileHandler._dispatch

    def hold_failure(handler, command):
        if command is poison:
            parked.put_nowait(handler.epoch)
            assert release_turn.wait(5.0)
            raise RuntimeError("restart the readiness handler with queued commands")
        return dispatch(handler, command)

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", hold_failure)
    actor = coordinator._ensure_actor(cell.cell_id)
    assert actor is not None
    tell = type(actor).tell

    def capture_admission(target, command):
        result = tell(target, command)
        if isinstance(command, (RebuildCommand, ActorReadinessCommand)):
            admissions.put_nowait((command, result))
        return result

    monkeypatch.setattr(type(actor), "tell", capture_admission)
    try:
        assert actor.tell(poison) is AdmissionResult.ACCEPTED
        old_epoch = parked.get(timeout=5.0)
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        assert actor.snapshot().queued == 1
        old_command, admission = admissions.get_nowait()
        assert old_command == ActorReadinessCommand(probe, old_epoch)
        assert admission is AdmissionResult.ACCEPTED
        for _ in range(queued - 1):
            assert actor.tell(filler) is AdmissionResult.ACCEPTED
        assert actor.snapshot().queued == queued and observer.empty()
        old_generation = actor.snapshot().generation
        release_turn.set()
        new_command, admission = admissions.get(timeout=5.0)
        assert isinstance(new_command, ActorReadinessCommand) and new_command.probe == probe
        if queued == 128:
            assert admission is AdmissionResult.OVERLOADED
            assert admissions.get(timeout=5.0) == (new_command, AdmissionResult.ACCEPTED)
        else:
            assert admission is AdmissionResult.ACCEPTED
        receipt = _assert_new_readiness(coordinator, observer, probe, old_epoch)
        assert receipt.actor_epoch == new_command.actor_epoch
        assert actor.snapshot().generation == old_generation + 1
    finally:
        release_turn.set()


def test_native_readiness_retries_refused_explicit_reprobe(
    readiness_only, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.reconcile.requests import ActorReadinessCommand

    _, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=(("w1", "harness"), ("w2", "harness")))
    probe = _readiness_probe(cell)
    actor = coordinator._ensure_actor(cell.cell_id)
    assert actor is not None
    tell = type(actor).tell
    attempts = SimpleQueue()
    refused = threading.Event()
    assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
    old = observer.get(timeout=5.0).receipt
    assert observer.get(timeout=5.0).receipt == old

    def refuse_first_reprobe(target, command):
        if target.handle != actor.handle and isinstance(command, ActorReadinessCommand):
            attempts.put_nowait(command)
            if not refused.is_set():
                refused.set()
                assert tell(target, object()) is AdmissionResult.ACCEPTED
                return AdmissionResult.OVERLOADED
        return tell(target, command)

    monkeypatch.setattr(type(actor), "tell", refuse_first_reprobe)
    assert coordinator.restart_cell_actor(cell.cell_id) is not None
    current = attempts.get(timeout=5.0)
    assert attempts.get(timeout=5.0) == current
    wait_until(lambda: coordinator._actor_readiness_receipt(cell.cell_id) is not None)
    receipt = coordinator._actor_readiness_receipt(cell.cell_id)
    assert receipt.probe == probe and receipt.actor_epoch == current.actor_epoch != old.actor_epoch
    assert observer.empty() and attempts.empty()


@pytest.mark.parametrize("already_confirmed", [False, True])
def test_native_readiness_external_stop_fences_an_in_flight_probe(
    readiness_only, monkeypatch: pytest.MonkeyPatch, already_confirmed: bool
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler

    host, coordinator, observer = readiness_only
    cell = _agent_cell(_agent_id(), members=(("w1", "harness"), ("w2", "harness")))
    probe = _readiness_probe(cell)
    entered = SimpleQueue()
    release = threading.Event()
    confirm = _CellReconcileHandler._confirm_readiness

    def pause_confirmation(handler, command):
        if already_confirmed:
            confirm(handler, command)
        if not release.is_set():
            entered.put_nowait(handler.epoch)
            assert release.wait(5.0)
        if not already_confirmed:
            confirm(handler, command)

    monkeypatch.setattr(_CellReconcileHandler, "_confirm_readiness", pause_confirmation)
    try:
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        old_epoch = entered.get(timeout=5.0)
        actor = host.find("cell-reconcile", cell.cell_id)
        assert actor is not None and actor.snapshot().queued == 0
        if already_confirmed:
            first, second = observer.get_nowait(), observer.get_nowait()
            assert (first.member, second.member) == ("w1", "w2")
            assert first.receipt == second.receipt == coordinator._actor_readiness_receipt(cell.cell_id)
            assert first.receipt.actor_epoch == old_epoch
        assert observer.empty()
        assert actor.stop(0.0) is False
        assert actor.snapshot().state.value == "stopping"
        assert actor.tell(object()) is AdmissionResult.CLOSED
        if already_confirmed:
            assert coordinator._actor_readiness_receipt(cell.cell_id) is None
        release.set()
        wait_until(lambda: actor.snapshot().state.value == "stopped")
        assert observer.empty()
        expected = frozenset() if already_confirmed else probe.members
        assert coordinator._readiness[cell.cell_id].pending_members == expected
        assert coordinator._probe_actor_readiness(probe) is AdmissionResult.ACCEPTED
        if already_confirmed:
            wait_until(lambda: coordinator._actor_readiness_receipt(cell.cell_id) is not None)
            current = coordinator._actor_readiness_receipt(cell.cell_id)
            assert current is not None and current.probe == probe and current.actor_epoch != old_epoch
        else:
            _assert_new_readiness(coordinator, observer, probe, old_epoch)
        replacement = host.find("cell-reconcile", cell.cell_id)
        assert replacement is not None and replacement.handle != actor.handle and observer.empty()
    finally:
        release.set()


@pytest.fixture
def hosted_index():
    aid = _agent_id()
    v1 = _agent_cell(aid, cell_members={"w1": {}})
    v2 = _agent_cell(
        aid, members=(("w1", "harness"), ("w2", "harness")), cell_members={"w1": {}, "w2": {}}, revision=2,
    )
    host = create_actor_host()
    coordinator = CellReconcileCoordinator(
        facts_port=DictLocalMemberFacts({(aid, "w1"): _facts(aid, "w1")}),
        effects_port=_Effects(), actor_host=host,
    )
    try:
        yield host, coordinator, v1, v2
    finally:
        coordinator.close()
        assert host.shutdown()


@pytest.mark.parametrize("v2_processed", [False, True], ids=["undelivered", "processed"])
@pytest.mark.parametrize("deliver_stop", [True, False], ids=["stop-delivered", "stop-dropped"])
def test_native_index_replays_only_undelivered_revision_after_two_rebuilds(
    hosted_index, monkeypatch: pytest.MonkeyPatch, v2_processed: bool, deliver_stop: bool,
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler
    from mobe.core.domain.cells.reconcile.requests import ReconcileDocCommand

    host, coordinator, v1, v2 = hosted_index
    cell_id = v1.cell_id
    first_stop = threading.Event()
    release_first = threading.Event()
    release_completion = threading.Event()
    completed = SimpleQueue()
    applied = SimpleQueue()
    rebuilt = SimpleQueue()
    dispatch = _CellReconcileHandler._dispatch
    make_sink = coordinator._make_event_sink
    held_command = "ReconcileDocCommand" if v2_processed else "ReconcileRequest"

    def record_document(handler, command):
        result = dispatch(handler, command)
        if isinstance(command, ReconcileDocCommand) and command.cell is v2:
            applied.put_nowait((handler.epoch, command.recheck))
        return result

    def hold_rebuild_completion(key, *context):
        sink = make_sink(key, *context)

        def on_event(event):
            if (
                event.kind is ActorEventKind.COMMAND_COMPLETED
                and event.command_type == held_command
                and not release_completion.is_set()
            ):
                completed.put_nowait(event.handle)
                assert release_completion.wait(5.0)
            if deliver_stop or event.kind is not ActorEventKind.CHILD_STOPPED:
                sink(event)

        return on_event

    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", record_document)
    initial = coordinator.reconcile_cell(v1)
    assert initial is not None and initial.effective_revision == 1
    old = host.find("cell-reconcile", cell_id)
    assert old is not None
    stop = type(old).stop

    def pause_first_stop(target, timeout=1.0):
        if target.handle == old.handle:
            first_stop.set()
            assert release_first.wait(5.0)
        return stop(target, max(timeout, 5.0))

    monkeypatch.setattr(type(old), "stop", pause_first_stop)
    monkeypatch.setattr(coordinator, "_make_event_sink", hold_rebuild_completion)
    first, second = (
        threading.Thread(target=lambda: rebuilt.put_nowait(coordinator.restart_cell_actor(cell_id)), daemon=True)
        for _ in range(2)
    )
    try:
        first.start()
        assert first_stop.wait(5.0)
        coordinator.on_index([v2], recheck=("w1",))
        assert coordinator._get_last_cell(cell_id) is v1 and applied.empty()
        release_first.set()
        middle_handle = completed.get(timeout=5.0)
        middle_snapshot = rebuilt.get(timeout=5.0)
        assert middle_snapshot is not None and middle_snapshot.effective_revision == 1
        middle = host.find("cell-reconcile", cell_id)
        assert middle is not None and middle.handle == middle_handle != old.handle
        assert middle.snapshot().queued == (0 if v2_processed else 1)
        if v2_processed:
            assert applied.get(timeout=5.0) == (middle_snapshot.epoch, frozenset({"w1"}))
        second.start()
        wait_until(lambda: middle.snapshot().state.value == "stopping")
        assert coordinator._get_last_cell(cell_id) is (v2 if v2_processed else v1) and applied.empty()
        release_completion.set()
        latest = rebuilt.get(timeout=5.0)
        assert latest is not None and latest.effective_revision == (2 if v2_processed else 1)
        assert len({initial.epoch, middle_snapshot.epoch, latest.epoch}) == 3
        if not v2_processed:
            assert applied.get(timeout=5.0) == (latest.epoch, frozenset({"w1"}))
        replacement = host.find("cell-reconcile", cell_id)
        assert replacement is not None and replacement.handle != middle.handle
        replacement.ask(object(), timeout=5.0)
        assert applied.empty() and coordinator._get_last_cell(cell_id) is v2
        snapshot = coordinator.snapshot(cell_id)
        assert snapshot is not None and snapshot.effective_revision == 2 and snapshot.epoch == latest.epoch
    finally:
        release_first.set()
        release_completion.set()
        for worker in (first, second):
            if worker.ident is not None:
                worker.join(5.0)
                assert not worker.is_alive()


@pytest.mark.parametrize("publish", ["before-timeout", "after-timeout", "close-during-retry", "fair-retry"])
def test_native_index_rebuild_resumes_after_stop_times_out_inside_supervision_factory(
    hosted_index, monkeypatch: pytest.MonkeyPatch, publish: str,
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler
    from mobe.core.domain.cells.reconcile.requests import ReconcileDocCommand

    host, coordinator, v1, v2 = hosted_index
    cell_id = v1.cell_id
    poison = object()
    factory_entered = threading.Event()
    release_factory = threading.Event()
    stopping = threading.Event()
    allow_stop = threading.Event()
    retrying = threading.Event()
    applied = SimpleQueue()
    restart_results = SimpleQueue()
    make_factory = coordinator._make_factory
    dispatch = _CellReconcileHandler._dispatch

    def wrap_factory(key, incarnation):
        build = make_factory(key, incarnation)
        first = True

        def factory():
            nonlocal first
            if not first and key == cell_id:
                factory_entered.set()
                assert release_factory.wait(5.0)
            first = False
            return build()

        return factory

    def record_document(handler, command):
        if command is poison:
            raise RuntimeError("enter the supervision factory")
        result = dispatch(handler, command)
        if isinstance(command, ReconcileDocCommand) and command.cell is v2:
            applied.put_nowait((handler.epoch, command.recheck))
        return result

    monkeypatch.setattr(coordinator, "_make_factory", wrap_factory)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", record_document)
    initial = coordinator.reconcile_cell(v1)
    assert initial is not None and initial.effective_revision == 1
    old = host.find("cell-reconcile", cell_id)
    assert old is not None
    stop = type(old).stop

    def time_out_first_stop(target, timeout=1.0):
        if target.handle != old.handle:
            return stop(target, timeout)
        if stopping.is_set():
            retrying.set()
            return stop(target, timeout)
        stopping.set()
        assert allow_stop.wait(5.0)
        assert stop(target, 0.0) is False
        return False

    monkeypatch.setattr(type(old), "stop", time_out_first_stop)
    worker = threading.Thread(target=lambda: restart_results.put_nowait(coordinator.restart_cell_actor(cell_id)))
    try:
        assert old.tell(poison) is AdmissionResult.ACCEPTED and factory_entered.wait(5.0)
        worker.start()
        assert stopping.wait(5.0)
        if publish == "before-timeout":
            coordinator.on_index([v2], recheck=("w1",))
        allow_stop.set()
        assert restart_results.get(timeout=5.0) is None and old.snapshot().state is ActorState.STOPPING
        if publish != "before-timeout":
            assert getattr(coordinator, "_stop_recovery_thread", None) is None
            coordinator.on_index([v2], recheck=("w1",))
        assert retrying.wait(2.0)
        recovery = coordinator._stop_recovery_thread
        assert recovery is not None and recovery.is_alive()
        assert applied.empty() and coordinator._get_last_cell(cell_id) is v1
        if publish == "close-during-retry":
            coordinator.close()
            assert not recovery.is_alive()
            assert old.snapshot().state is ActorState.STOPPING and applied.empty()
            return
        if publish == "fair-retry":
            other = _agent_cell(_agent_id("b"), cell_members={"w1": {}})
            assert coordinator.reconcile_cell(other) is not None
            other_actor = host.find("cell-reconcile", other.cell_id)
            assert other_actor is not None and other_actor.stop(5.0)
            other_v2 = replace(other, revision=2)
            coordinator.on_index([other_v2])
            wait_until(lambda: coordinator._get_last_cell(other.cell_id) is other_v2)
            assert old.snapshot().state is ActorState.STOPPING and applied.empty()
        release_factory.set()
        new_epoch, recheck = applied.get(timeout=5.0)
        assert new_epoch != initial.epoch and recheck == frozenset({"w1"})
        assert old.snapshot().state is ActorState.STOPPED
        replacement = host.find("cell-reconcile", cell_id)
        assert replacement is not None and replacement.handle != old.handle
        replacement.ask(object(), timeout=5.0)
        snapshot = coordinator.snapshot(cell_id)
        assert snapshot is not None and snapshot.epoch == new_epoch and snapshot.effective_revision == 2
        assert applied.empty()
        recovery.join(5.0)
        assert not recovery.is_alive()
    finally:
        allow_stop.set()
        release_factory.set()
        if worker.ident is not None:
            worker.join(5.0)
            assert not worker.is_alive()


@pytest.mark.parametrize("processed", [False, True], ids=["unprocessed", "processed"])
@pytest.mark.parametrize("restore", ["reset", "rebuild"])
def test_native_quarantine_keeps_only_unprocessed_index_handoffs(
    hosted_index, monkeypatch: pytest.MonkeyPatch, processed: bool, restore: str,
) -> None:
    from mobe.core.domain.cells.reconcile.actor import _CellReconcileHandler
    from mobe.core.domain.cells.reconcile.requests import RebuildCommand, ReconcileDocCommand

    host, coordinator, v1, v2 = hosted_index
    cell_id = v1.cell_id
    v3 = replace(v2, revision=3)
    first_stop, release_stop = threading.Event(), threading.Event()
    rebuilding, release_rebuild = threading.Event(), threading.Event()
    backoff, release_backoff, allow_quarantine = (threading.Event() for _ in range(3))
    authorized = threading.Event()
    quarantined, applied = SimpleQueue(), SimpleQueue()
    built = []

    def hold_backoff(_timeout):
        backoff.set()
        assert release_backoff.wait(5.0)
        return coordinator._stop_recovery_cancel.is_set()

    monkeypatch.setattr(coordinator._stop_recovery_cancel, "wait", hold_backoff)
    poison = object()
    dispatch, make_factory, make_sink = (
        _CellReconcileHandler._dispatch, coordinator._make_factory, coordinator._make_event_sink,
    )
    assert coordinator.reconcile_cell(v1) is not None
    old = host.find("cell-reconcile", cell_id)
    assert old is not None
    stop = type(old).stop

    def pause_stop(target, timeout=1.0):
        if target.handle == old.handle:
            first_stop.set()
            assert release_stop.wait(5.0)
        return stop(target, timeout)

    def wrap_factory(key, incarnation):
        build = make_factory(key, incarnation)
        first = True

        def factory():
            nonlocal first
            if not first and not authorized.is_set():
                if not processed:
                    assert allow_quarantine.wait(5.0)
                raise RuntimeError("exhaust the restart budget")
            first = False
            handler = build()
            built.append(handler.epoch)
            return handler

        return factory

    def wrap_sink(key, *context):
        sink = make_sink(key, *context)

        def on_event(event):
            sink(event)
            if event.kind is ActorEventKind.CHILD_QUARANTINED:
                quarantined.put_nowait(event.handle)

        return on_event

    def record_document(handler, command):
        if isinstance(command, RebuildCommand) and not processed and not authorized.is_set():
            rebuilding.set()
            assert release_rebuild.wait(5.0)
            raise RuntimeError("quarantine with the mailbox still queued")
        if command is poison:
            raise RuntimeError("quarantine after both documents were processed")
        result = dispatch(handler, command)
        if isinstance(command, ReconcileDocCommand):
            applied.put_nowait((command.cell.revision, command.recheck, handler.epoch))
        return result

    monkeypatch.setattr(type(old), "stop", pause_stop)
    monkeypatch.setattr(coordinator, "_make_factory", wrap_factory)
    monkeypatch.setattr(coordinator, "_make_event_sink", wrap_sink)
    monkeypatch.setattr(_CellReconcileHandler, "_dispatch", record_document)
    worker = threading.Thread(target=coordinator.restart_cell_actor, args=(cell_id,))
    try:
        worker.start()
        assert first_stop.wait(5.0)
        coordinator.on_index([v2], recheck=("w1",))
        coordinator.on_index([v3], recheck=("w2",))
        release_stop.set()
        if not processed:
            assert rebuilding.wait(5.0)
        else:
            assert applied.get(timeout=5.0)[:2] == (2, frozenset({"w1"}))
            assert applied.get(timeout=5.0)[:2] == (3, frozenset({"w2"}))
        middle = host.find("cell-reconcile", cell_id)
        assert middle is not None and middle.handle != old.handle
        recovery = None
        before_quarantine = (list(built), list(coordinator._effects_port.intents))
        if processed:
            assert middle.tell(poison) is AdmissionResult.ACCEPTED
        else:
            assert middle.snapshot().queued == 2
            release_rebuild.set()
            assert backoff.wait(5.0)
            recovery = coordinator._stop_recovery_thread
            assert recovery is not None and recovery.is_alive()
            allow_quarantine.set()
        assert quarantined.get(timeout=5.0) == middle.handle
        worker.join(5.0)
        assert not worker.is_alive()
        assert middle.snapshot().state is ActorState.QUARANTINED
        assert middle.snapshot().queued == 0 and middle.tell(object()) is AdmissionResult.CLOSED
        last = coordinator.snapshot(cell_id)
        assert last is not None
        assert applied.empty() and coordinator._get_last_cell(cell_id) is (v3 if processed else v1)
        target = v3 if processed else replace(v3, revision=4)
        if not processed:
            coordinator.on_index([target])
        def still_quarantined():
            found = host.find("cell-reconcile", cell_id)
            assert found is not None and found.handle == middle.handle
            assert middle.snapshot().state is ActorState.QUARANTINED and applied.empty()
            assert (built, coordinator._effects_port.intents) == before_quarantine
            return coordinator._stop_recovery_thread is None

        still_quarantined()
        release_backoff.set()
        wait_until(still_quarantined)
        if recovery is not None:
            recovery.join(5.0)
            assert not recovery.is_alive()
        assert still_quarantined()
        authorized.set()
        if restore == "reset":
            assert middle.reset()
        else:
            assert coordinator.restart_cell_actor(cell_id) is not None
        current = host.find("cell-reconcile", cell_id)
        assert current is not None and (current.handle == middle.handle) is (restore == "reset")
        if not processed:
            assert applied.get(timeout=5.0)[:2] == (2, frozenset({"w1"}))
            assert applied.get(timeout=5.0)[:2] == (3, frozenset({"w2"}))
            assert applied.get(timeout=5.0)[:2] == (4, frozenset())

        def restored():
            snapshot = coordinator.snapshot(cell_id)
            return snapshot is not None and snapshot.epoch != last.epoch and snapshot.effective_revision == target.revision

        wait_until(restored)
        current.ask(object(), timeout=5.0)
        assert coordinator._get_last_cell(cell_id) is target and applied.empty()
    finally:
        release_stop.set()
        release_rebuild.set()
        allow_quarantine.set()
        release_backoff.set()
        worker.join(5.0)
        assert not worker.is_alive()
