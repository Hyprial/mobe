"""Document-revision-driven cell reconcile actor and coordinator (I6-2).

The coordinator retains index publications until handler entry. A reserved key
keeps the FIFO handoff across stop confirmation, supervision and quarantine.
Only business commands restore the document and its revision fence. Readiness
is an independent mailbox receipt and never establishes document ownership.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from queue import SimpleQueue
from typing import TYPE_CHECKING, cast

from mobe.core.domain.cells.model import Cell
from mobe.kernel import (
    STATE_AUTHORITY,
    ActorCell,
    ActorEvent,
    ActorEventKind,
    ActorHandle,
    ActorSpec,
    ActorSpawnRefused,
    ActorState,
    AdmissionResult,
    release_off_turn,
    subject_cell_id,
)

if TYPE_CHECKING:
    from mobe.kernel import ActorHost

from .core import CellReconcileSnapshot, ReconcileMemberSnapshot, _CellReconcileCore, _mint_epoch, _RejectedOverlay
from .effects import LocalMemberFactsPort, MemberEffectCompletion, MemberEffectPort
from .planner import CellReconcileState
from .requests import (
    ActorMemberReady,
    ActorReadinessCommand,
    ActorReadinessProbe,
    ActorReadinessReceipt,
    BeginWorkCommand,
    CompleteEffectCommand,
    FinishWorkCommand,
    RebuildCommand,
    RecheckTurnsCommand,
    ReconcileDocCommand,
    ReconcileRequest,
    ReconcileRequests,
    _ActorIncarnation,
    _ActorRestart,
    _ReadinessRegistration,
    drain_index_boundary,
    settle_request,
    submit_ordered_request,
)

RECONCILE_ACTOR_GROUP = "cell-reconcile"
MAILBOX_CAPACITY = 128
INDEX_REPLAY_LIMIT = MAILBOX_CAPACITY // 2
STOP_TIMEOUT_S = 1.0
STOP_RETRY_S = 0.05
_HOST_SPAWN_CLOSED = "engine-wide drain in progress or completed: spawn is refused"
_LOGGER = logging.getLogger("mobe.core.domain.cells.reconcile")


class _CellReconcileHandler:
    def __init__(
        self,
        cell_id: str,
        *,
        facts_port: LocalMemberFactsPort,
        effects_port: MemberEffectPort,
        get_last_cell: Callable[[str], Cell | None],
        dequeue_documents: Callable[[ReconcileDocCommand | None, int], tuple[ReconcileDocCommand, ...]],
        begin_document: Callable[[ReconcileDocCommand], bool],
        owns_document: Callable[[], bool],
        permits_handoff_work: Callable[[str], bool],
        publish: Callable[[str, CellReconcileSnapshot], None],
        remember_cell: Callable[[Cell], None],
        get_rejected: Callable[[str], _RejectedOverlay | None],
        set_rejected: Callable[[str, _RejectedOverlay | None], None],
        accept_readiness: Callable[[ActorReadinessReceipt], None] | None = None,
    ) -> None:
        self._core = _CellReconcileCore(
            cell_id=cell_id,
            agent_id="",
            epoch=_mint_epoch(),
            facts_port=facts_port,
            effects_port=effects_port,
        )
        self._get_last_cell = get_last_cell
        self._dequeue_documents = dequeue_documents
        self._begin_document = begin_document
        self._owns_document = owns_document
        self._permits_handoff_work = permits_handoff_work
        self._document_restored = False
        self._publish_cell_reconcile_snapshot = publish
        self._remember_cell = remember_cell
        self._get_rejected = get_rejected
        self._set_rejected = set_rejected
        self._accept_readiness = accept_readiness
        self._loaded_registration: ActorReadinessProbe | None = None

    @property
    def epoch(self) -> str:
        return self._core.epoch

    def __call__(self, command: object) -> object:
        if not isinstance(command, ReconcileRequest):
            return self._dispatch(command)
        return settle_request(command, self._dispatch)

    def _dispatch(self, command: object) -> object:
        if isinstance(command, ActorReadinessCommand):
            self._confirm_readiness(command)
            return None
        if not self._permits_handoff_work(self.epoch):
            return None
        if isinstance(command, (RebuildCommand, ReconcileDocCommand)) or (
            isinstance(command, (CompleteEffectCommand, RecheckTurnsCommand, BeginWorkCommand, FinishWorkCommand))
            and self._owns_document()
        ):
            previous = self._dequeue_documents(
                command if isinstance(command, ReconcileDocCommand) else None, drain_index_boundary(command, self.epoch),
            )
            self._restore_document()
            for document in previous:
                self._apply_document(document)
        if isinstance(command, ReconcileDocCommand):
            return self._apply_document(command)
        if isinstance(command, CompleteEffectCommand):
            snap = self._core.complete_effect(command.completion)
            self._publish_cell_reconcile_snapshot(self._core.cell_id, snap or self._core.snapshot())
            return snap
        if isinstance(command, RecheckTurnsCommand) and command.epoch == self._core.epoch:
            self._publish_cell_reconcile_snapshot(self._core.cell_id, self._core.recheck_turns())
            return None
        if isinstance(command, BeginWorkCommand):
            accepted = self._core.begin_work(command.member, command.work_id)
            self._publish_cell_reconcile_snapshot(self._core.cell_id, self._core.snapshot())
            return accepted
        if isinstance(command, FinishWorkCommand):
            finished = self._core.finish_work(command.member, command.work_id)
            self._publish_cell_reconcile_snapshot(self._core.cell_id, self._core.snapshot())
            return finished
        return self._core.snapshot()

    def _apply_document(self, command: ReconcileDocCommand) -> CellReconcileSnapshot | None:
        if not self._begin_document(command):
            return None
        snap = self._core.apply_document(command.cell, recheck=command.recheck)
        if snap is not None:
            if self._core.last_cell is command.cell:
                self._remember_cell(command.cell)
            self._set_rejected(self._core.cell_id, self._core.last_rejected)
            self._publish_cell_reconcile_snapshot(self._core.cell_id, snap)
        return snap

    def _restore_document(self) -> None:
        if not self._document_restored:
            self._rebuild()
            self._document_restored = True

    def _rebuild(self) -> CellReconcileSnapshot:
        cell = self._get_last_cell(self._core.cell_id)
        overlay = self._get_rejected(self._core.cell_id)
        if cell is None and overlay is None:
            return self._core.snapshot()
        if cell is not None:
            self._core.apply_document(cell)
        self._core.apply_rejected_overlay(overlay)
        snap = self._core.snapshot()
        self._publish_cell_reconcile_snapshot(self._core.cell_id, snap)
        return snap

    def _confirm_readiness(self, command: ActorReadinessCommand) -> None:
        probe = command.probe
        if (
            self._accept_readiness is None
            or command.actor_epoch != self.epoch
            or probe.cell_id != self._core.cell_id
        ):
            return
        previous = self._loaded_registration
        if previous is not None and probe != previous and probe.route_epoch <= previous.route_epoch:
            return
        self._loaded_registration = probe
        self._accept_readiness(ActorReadinessReceipt(probe, self.epoch))


class CellReconcileCoordinator:
    """Process-wide coordinator of per-agent-cell member reconcile state."""

    def __init__(
        self,
        *,
        facts_port: LocalMemberFactsPort,
        effects_port: MemberEffectPort,
        actor_host: ActorHost | None = None,
        request_timeout_s: float = 5.0,
        readiness_observer: SimpleQueue[ActorMemberReady] | None = None,
    ) -> None:
        self._facts_port = facts_port
        self._effects_port = effects_port
        self._host = actor_host
        self._requests = ReconcileRequests(request_timeout_s)
        self._lock = threading.RLock()
        self._cores: dict[str, _CellReconcileCore] = {}
        self._last_cells: dict[str, Cell] = {}
        self._rejected: dict[str, _RejectedOverlay] = {}
        self._snapshots: dict[str, CellReconcileSnapshot] = {}
        self._actors: dict[str, ActorCell] = {}
        self._turn_rechecks: dict[str, threading.Timer] = {}
        self._readiness_observer = readiness_observer
        self._readiness: dict[str, _ReadinessRegistration] = {}
        self._incarnations: dict[str, _ActorIncarnation] = {}
        self._actor_restarts: dict[str, _ActorRestart] = {}
        self._index_order = 0
        self._held_handoffs: dict[str, ActorHandle] = {}
        self._host_closed = False
        self._stop_recoveries: dict[str, _ActorRestart] = {}
        self._stop_recovery_cancel = threading.Event()
        self._stop_recovery_thread: threading.Thread | None = None
        self._closed = False

    def _probe_actor_readiness(self, probe: ActorReadinessProbe) -> AdmissionResult:
        if (
            self._host is None
            or self._readiness_observer is None
            or not probe.agent_id
            or probe.cell_id != subject_cell_id("agent", probe.agent_id)
        ):
            return AdmissionResult.CLOSED
        cell_id = probe.cell_id
        with self._lock:
            if self._closed or self._host_closed:
                return AdmissionResult.CLOSED
            current = self._readiness.get(cell_id)
            if current is None or probe.route_epoch > current.probe.route_epoch:
                self._readiness[cell_id] = _ReadinessRegistration(probe, probe.members)
            elif current.probe != probe:
                return AdmissionResult.CLOSED
            state = self._actor_state(cell_id)
            if state is ActorState.QUARANTINED:
                return AdmissionResult.CLOSED
            restart = self._actor_restarts.get(cell_id)
            if restart is None or restart.active or (stopping := restart.old_actor) is None:
                return self._resume_actor(cell_id)
            found = self._host.find(RECONCILE_ACTOR_GROUP, cell_id)
            if found is None:
                return self._resume_actor(cell_id)
            if found.handle != stopping.handle:
                return AdmissionResult.CLOSED
            if state is ActorState.STOPPED:
                return self._resume_actor(cell_id)
            if state is not ActorState.STOPPING:
                return AdmissionResult.CLOSED
            restart.active = True

        return self._finish_actor_stop(cell_id, restart, stopping, probe=probe)

    def _actor_state(self, cell_id: str) -> ActorState | None:
        restart = self._actor_restarts.get(cell_id)
        actor = self._actors.get(cell_id) or (restart.old_actor if restart is not None else None)
        if actor is not None:
            return self._apply_supervision_status(cell_id, actor, actor.supervision_status())
        return ActorState.QUARANTINED if cell_id in self._held_handoffs else None

    def _apply_supervision_status(
        self, cell_id: str, actor: ActorCell, status: tuple[ActorState, int, int | None],
    ) -> ActorState:
        state, generation, isolated_generation = status
        restart = self._actor_restarts.get(cell_id)
        authorized = restart is not None and restart.old_actor is actor and restart.replacement_authorized
        if isolated_generation == generation and not authorized:
            self._held_handoffs[cell_id] = actor.handle
            if restart is None:
                restart = self._actor_restarts[cell_id] = _ActorRestart(None)
            restart.recover_index()
            registration = self._readiness.get(cell_id)
            if registration is not None:
                registration.invalidate()
        elif self._held_handoffs.get(cell_id) == actor.handle:
            del self._held_handoffs[cell_id]
        if self._actors.get(cell_id) is actor and state in (ActorState.STOPPING, ActorState.STOPPED):
            restart = self._reserve_actor_stop(cell_id, actor)
        if state is ActorState.STOPPED and restart is not None and restart.old_actor is actor:
            restart.recover_index()
        incarnation = self._incarnations.get(cell_id)
        if incarnation is not None and incarnation.actor is actor:
            if state is ActorState.QUARANTINED:
                incarnation.expected_generation = None
            if state is ActorState.RUNNING and incarnation.expected_generation == generation:
                incarnation.expected_generation = None
                incarnation.epoch = incarnation.built_epoch
                incarnation.rebuild_pending = incarnation.owns_document or bool(restart and restart.restoring_index)
                self._resume_actor_mailbox(cell_id)
        return ActorState.QUARANTINED if cell_id in self._held_handoffs else state

    def _resume_actor(self, cell_id: str) -> AdmissionResult:
        try:
            actor = self._ensure_actor(cell_id)
        except ActorSpawnRefused:
            actor = None
        return self._resume_actor_mailbox(cell_id) if actor is not None else AdmissionResult.CLOSED

    def _resume_actor_mailbox(self, cell_id: str, *, restart_pending: bool = False) -> AdmissionResult:
        registration = self._readiness.get(cell_id)
        incarnation = self._incarnations.get(cell_id)
        actor = self._actors.get(cell_id)
        if cell_id in self._held_handoffs or incarnation is None or actor is None:
            return AdmissionResult.CLOSED
        if (epoch := incarnation.epoch) is None:
            restart = self._actor_restarts.get(cell_id)
            if restart_pending and restart is not None and not (restart.active or restart.old_actor):
                return restart.send_index(actor, queue_limit=INDEX_REPLAY_LIMIT)
            return AdmissionResult.CLOSED
        admission = incarnation.retry_completions(actor)
        if admission is not AdmissionResult.ACCEPTED:
            return admission
        if incarnation.rebuild_pending:
            admission = incarnation.send_rebuild(actor, RebuildCommand())
            if admission is not AdmissionResult.ACCEPTED:
                self._queue_stop_recovery(cell_id)
                return admission
        restart = self._actor_restarts.get(cell_id)
        if restart is not None:
            admission = restart.send_index(actor, queue_limit=INDEX_REPLAY_LIMIT)
            if admission is not AdmissionResult.ACCEPTED:
                return admission
            self._retire_empty_restart(cell_id, restart)
        if registration is None:
            return AdmissionResult.ACCEPTED
        admission = registration.send_probe(actor, epoch)
        if registration.retry_probe:
            self._queue_stop_recovery(cell_id)
        return admission

    def _accept_actor_readiness(self, receipt: ActorReadinessReceipt) -> None:
        cell_id = receipt.probe.cell_id
        with self._lock:
            observer = self._readiness_observer
            registration = self._readiness.get(cell_id)
            incarnation = self._incarnations.get(cell_id)
            if (
                self._closed
                or not receipt.actor_epoch
                or observer is None
                or registration is None
                or registration.receipt is not None
                or registration.probe != receipt.probe
                or registration.sent_epoch != receipt.actor_epoch
                or incarnation is None
                or incarnation.epoch != receipt.actor_epoch
                or self._actor_state(cell_id) is not ActorState.RUNNING
            ):
                return
            registration.receipt = receipt
            for member in sorted(registration.pending_members):
                observer.put_nowait(ActorMemberReady(receipt, member))
            registration.pending_members = frozenset()

    def _actor_readiness_receipt(self, cell_id: str) -> ActorReadinessReceipt | None:
        with self._lock:
            registration = self._readiness.get(cell_id)
            incarnation = self._incarnations.get(cell_id)
            if registration is None or incarnation is None or registration.receipt is None:
                return None
            if (
                registration.receipt.actor_epoch != incarnation.epoch
                or self._actor_state(cell_id) is not ActorState.RUNNING
            ):
                return None
            return registration.receipt

    def reconcile_cell(
        self, cell: Cell, *, recheck: Iterable[str] = ()
    ) -> CellReconcileSnapshot | None:
        """Apply one cell document revision; ignores non-agent cells.

        *recheck* names members to plan again even when the revision is one
        already applied (an operator relaunched them).
        """

        if cell.kind != "agent":
            return None
        if self._host is not None:
            actor = self._ensure_actor(cell.cell_id)
            reply = self._request_after_index(cell.cell_id, actor, ReconcileDocCommand(cell, frozenset(recheck)))
            return cast(CellReconcileSnapshot | None, reply)
        with self._lock:
            if self._closed:
                return None
            core = self._cores.get(cell.cell_id)
            if core is None:
                core = _CellReconcileCore(
                    cell_id=cell.cell_id,
                    agent_id=cell.binding.value if cell.binding.type == "subject" else "",
                    epoch=_mint_epoch(),
                    facts_port=self._facts_port,
                    effects_port=self._effects_port,
                )
                self._cores[cell.cell_id] = core
            snap = core.apply_document(cell, recheck=frozenset(recheck))
            if snap is not None:
                if core.last_cell is cell:
                    self._remember_cell(cell)
                self._set_rejected(cell.cell_id, core.last_rejected)
                self._publish_snapshot(cell.cell_id, snap)
            return snap

    def _request_after_index(self, cell_id: str, actor: ActorCell | None, command: object) -> object:
        if actor is None:
            return None

        def submit(request: ReconcileRequest) -> AdmissionResult:
            with self._lock:
                if self._actors.get(cell_id) is not actor or self._closed or self._host_closed:
                    return AdmissionResult.CLOSED
                restart = self._actor_restarts.get(cell_id)
                return submit_ordered_request(actor, request, restart.pending_boundary if restart is not None else 0)

        _, reply = self._requests.try_request(submit, command)
        return reply

    def on_index(self, cells: Iterable[Cell], *, recheck: Iterable[str] = ()) -> None:
        """Reconcile every ``kind == "agent"`` cell in the published index."""

        names = frozenset(recheck)
        for cell in cells:
            if cell.kind != "agent":
                continue
            if self._host is None:
                self.reconcile_cell(cell, recheck=names)
                continue
            cell_id = cell.cell_id
            with self._lock:
                if self._closed or self._host_closed:
                    continue
                self._index_order += 1
                command = ReconcileDocCommand(cell, names, self._index_order)
                state = self._actor_state(cell_id)
                restart = self._actor_restarts.get(cell_id)
                actor = self._actors.get(cell_id)
                if restart is None:
                    actor = self._ensure_actor(cell_id)
                    restart = self._actor_restarts.get(cell_id)
                if actor is not None and restart is None and cell_id not in self._held_handoffs:
                    admission = actor.tell(command, require_retained_mailbox=True)
                    if admission is AdmissionResult.CLOSED:
                        self._actor_state(cell_id)
                        restart = self._actor_restarts.get(cell_id)
                    else:
                        restart = self._actor_restarts[cell_id] = _ActorRestart(None)
                        if admission is AdmissionResult.ACCEPTED:
                            restart.admitted_index.append(command)
                            self._queue_stop_recovery(cell_id, restart)
                            continue
                if restart is None:
                    continue
                restart.append_index(command)
                if cell_id in self._actors and self._resume_actor_mailbox(
                    cell_id, restart_pending=state is ActorState.RESTART_PENDING,
                ) is AdmissionResult.CLOSED:
                    self._actor_state(cell_id)
                self._queue_stop_recovery(cell_id, restart)

    def complete_effect(
        self, completion: MemberEffectCompletion
    ) -> CellReconcileSnapshot | None:
        cell_id = completion.fence.cell_id
        if self._host is not None:
            with self._lock:
                actor = self._actors.get(cell_id)
                if self._closed or self._host_closed or actor is None:
                    return None
                incarnation = self._incarnations.get(cell_id)
                if incarnation is None:
                    actor.tell(CompleteEffectCommand(completion))
                else:
                    restart = self._actor_restarts.get(cell_id)
                    incarnation.send_completion(actor, completion, restart.pending_boundary if restart is not None else 0)
                    if incarnation.pending_completions:
                        self._queue_stop_recovery(cell_id)
            return self.snapshot(cell_id)
        with self._lock:
            if self._closed:
                return None
            core = self._cores.get(cell_id)
            if core is None:
                return None
            snap = core.complete_effect(completion)
            if snap is not None:
                self._publish_snapshot(cell_id, snap)
            return snap

    def can_admit_work(self, cell_id: str, member: str) -> bool:
        """Whether *member* in *cell_id* is allowed to start new work."""

        with self._lock:
            snap = self._snapshots.get(cell_id)
            if snap is None:
                return False
            return snap.state is CellReconcileState.ACTIVE and member in snap.admitting_members

    def begin_work(self, cell_id: str, member: str, work_id: str) -> bool:
        """Claim an in-flight work slot on *member* if admission is open."""

        if self._host is not None:
            with self._lock:
                actor = self._actors.get(cell_id)
            return bool(self._request_after_index(cell_id, actor, BeginWorkCommand(member, work_id)))
        with self._lock:
            if self._closed:
                return False
            core = self._cores.get(cell_id)
            if core is None:
                return False
            accepted = core.begin_work(member, work_id)
            self._publish_snapshot(cell_id, core.snapshot())
            return accepted

    def finish_work(self, cell_id: str, member: str, work_id: str) -> bool:
        """Settle in-flight *work_id* on *member*, resuming deferred stop/restart."""

        if self._host is not None:
            with self._lock:
                actor = self._actors.get(cell_id)
            return bool(self._request_after_index(cell_id, actor, FinishWorkCommand(member, work_id)))
        with self._lock:
            if self._closed:
                return False
            core = self._cores.get(cell_id)
            if core is None:
                return False
            finished = core.finish_work(member, work_id)
            self._publish_snapshot(cell_id, core.snapshot())
            return finished

    def snapshot(self, cell_id: str) -> CellReconcileSnapshot | None:
        with self._lock:
            return self._snapshots.get(cell_id)

    def restart_cell_actor(self, cell_id: str) -> CellReconcileSnapshot | None:
        """Restart a cell's reconcile actor under a fresh epoch and rebuild."""

        if self._host is None:
            with self._lock:
                last_cell = self._last_cells.get(cell_id)
                if last_cell is None:
                    return None
                core = _CellReconcileCore(
                    cell_id=cell_id,
                    agent_id=last_cell.binding.value if last_cell.binding.type == "subject" else "",
                    epoch=_mint_epoch(),
                    facts_port=self._facts_port,
                    effects_port=self._effects_port,
                )
                self._cores[cell_id] = core
                core.apply_document(last_cell)
                core.apply_rejected_overlay(self._get_rejected(cell_id))
                snap = core.snapshot()
                self._publish_snapshot(cell_id, snap)
                return snap
        with self._lock:
            restart = self._actor_restarts.get(cell_id)
            if self._closed or self._host_closed or (restart is not None and restart.active):
                return None
            self._host.require_retained_mailbox_support()
            if restart is None or cell_id in self._actors:
                old_actor = self._actors.get(cell_id) or self._host.find(RECONCILE_ACTOR_GROUP, cell_id)
                restart = self._reserve_actor_stop(cell_id, old_actor)
            self._actor_state(cell_id)
            restart.active = True

        def submit(request: ReconcileRequest) -> AdmissionResult:
            with self._lock:
                if self._closed or self._host_closed or self._actor_restarts.get(cell_id) is not restart:
                    return AdmissionResult.CLOSED
                restart.replacement_authorized = True
                self._held_handoffs.pop(cell_id, None)
                actor = self._ensure_actor(cell_id, owner=restart)
                if actor is None:
                    return AdmissionResult.CLOSED
                admission = self._incarnations[cell_id].send_rebuild(actor, request)
                if admission is AdmissionResult.ACCEPTED:
                    self._resume_actor_mailbox(cell_id)
                return admission

        try:
            if restart.old_actor is not None and not restart.old_actor.stop(STOP_TIMEOUT_S):
                return None
            _, reply = self._requests.try_request(submit, RebuildCommand())
            return cast(CellReconcileSnapshot | None, reply)
        finally:
            with self._lock:
                restart.active = False
                if self._actor_restarts.get(cell_id) is restart:
                    self._retire_empty_restart(cell_id, restart)
                    self._queue_stop_recovery(cell_id, restart)

    def _reserve_actor_stop(self, cell_id: str, actor: ActorCell | None) -> _ActorRestart:
        self._actors.pop(cell_id, None)
        self._incarnations.pop(cell_id, None)
        self._cancel_turn_recheck(cell_id)
        registration = self._readiness.get(cell_id)
        if registration is not None:
            registration.invalidate()
        restart = self._actor_restarts.get(cell_id)
        if restart is None:
            restart = _ActorRestart(actor)
            self._actor_restarts[cell_id] = restart
        else:
            if restart.old_actor is not actor:
                restart.replacement_authorized = False
            restart.old_actor = actor
        return restart

    def _retire_empty_restart(self, cell_id: str, restart: _ActorRestart) -> None:
        incarnation = self._incarnations.get(cell_id)
        if not (restart.active or restart.old_actor or restart.has_index or self._mailbox_retry_pending(cell_id)) and (
            incarnation is None or incarnation.expected_generation is None
        ):
            del self._actor_restarts[cell_id]
            self._stop_recoveries.pop(cell_id, None)

    def _finish_actor_stop(
        self, cell_id: str, restart: _ActorRestart, actor: ActorCell, *,
        probe: ActorReadinessProbe | None = None, timeout: float = STOP_TIMEOUT_S,
    ) -> AdmissionResult:
        try:
            stopped = actor.stop(timeout)
        except BaseException:
            with self._lock:
                restart.active = False
                self._queue_stop_recovery(cell_id, restart)
            raise
        with self._lock:
            restart.active = False
            registration = self._readiness.get(cell_id)
            resume = restart.has_index if probe is None else registration is not None and registration.probe == probe
            try:
                if stopped and resume and self._actor_restarts.get(cell_id) is restart and restart.old_actor is actor:
                    return self._resume_actor(cell_id)
                return AdmissionResult.CLOSED
            finally:
                self._queue_stop_recovery(cell_id, restart)

    def _mailbox_retry_pending(self, cell_id: str) -> bool:
        incarnation = self._incarnations.get(cell_id)
        registration = self._readiness.get(cell_id)
        return bool(incarnation is not None and incarnation.epoch is not None and (
            incarnation.rebuild_pending or incarnation.pending_completions or (registration and registration.retry_probe)
        ))

    def _queue_stop_recovery(self, cell_id: str, restart: _ActorRestart | None = None) -> None:
        current = self._actor_restarts.get(cell_id)
        if self._closed or self._host_closed or (restart is not None and restart is not current):
            return
        retry_mailbox = self._mailbox_retry_pending(cell_id)
        if current is None:
            if not retry_mailbox:
                return
            current = self._actor_restarts[cell_id] = _ActorRestart(None)
        incarnation = self._incarnations.get(cell_id)
        awaiting_generation = incarnation is not None and incarnation.expected_generation is not None
        if current.active or (cell_id in self._held_handoffs and not awaiting_generation):
            return
        if awaiting_generation or current.has_index or retry_mailbox:
            self._stop_recoveries[cell_id] = current
            self._start_stop_recovery()
        else:
            self._retire_empty_restart(cell_id, current)

    def _start_stop_recovery(self) -> None:
        if self._stop_recovery_thread is not None or not self._stop_recoveries:
            return
        worker = threading.Thread(target=self._recover_stopped_actors, name="cell-reconcile-recovery", daemon=True)
        try:
            worker.start()
        except RuntimeError:
            _LOGGER.warning("cell reconcile stop recovery worker could not start", exc_info=True)
        else:
            self._stop_recovery_thread = worker

    def _recover_stopped_actors(self) -> None:
        try:
            while not self._stop_recovery_cancel.is_set():
                with self._lock:
                    if not self._stop_recoveries:
                        return
                    cell_id = next(iter(self._stop_recoveries))
                    restart = self._stop_recoveries.pop(cell_id)
                try:
                    self._recover_stopped_actor(cell_id, restart)
                except Exception:
                    _LOGGER.warning("cell reconcile stop recovery failed", exc_info=True)
                finally:
                    with self._lock:
                        self._queue_stop_recovery(cell_id, restart)
                        retry = cell_id in self._stop_recoveries
                if retry:
                    self._stop_recovery_cancel.wait(STOP_RETRY_S)
        finally:
            with self._lock:
                if self._stop_recovery_thread is threading.current_thread():
                    self._stop_recovery_thread = None
                    self._start_stop_recovery()

    def _recover_stopped_actor(self, cell_id: str, restart: _ActorRestart) -> None:
        with self._lock:
            if restart.active or self._actor_restarts.get(cell_id) is not restart:
                return
            state = self._actor_state(cell_id)
            actor = self._actors.get(cell_id)
            if actor is not None and state in (ActorState.RUNNING, ActorState.RESTART_PENDING):
                if (restart.pending_index or self._mailbox_retry_pending(cell_id)) and actor.snapshot().queued < MAILBOX_CAPACITY:
                    self._resume_actor_mailbox(cell_id, restart_pending=state is ActorState.RESTART_PENDING)
                return
            if not restart.has_index:
                return
            if state in (None, ActorState.STOPPED):
                self._resume_actor(cell_id)
            if state is not ActorState.STOPPING or (actor := restart.old_actor) is None:
                return
            restart.active = True
        self._finish_actor_stop(cell_id, restart, actor, timeout=STOP_RETRY_S)

    def close(self) -> None:
        """Stop hosted actors from lifecycle orchestration and cancel handoff recovery."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._cancel_turn_rechecks()
            actors = list(self._actors.values())
            actors.extend(
                restart.old_actor for restart in self._actor_restarts.values()
                if not restart.active and restart.old_actor is not None
            )
            self._actors.clear()
            self._readiness.clear()
            self._incarnations.clear()
            self._actor_restarts.clear()
            self._held_handoffs.clear()
            self._stop_recoveries.clear()
            recovery = self._stop_recovery_thread
            self._stop_recovery_cancel.set()
        self._requests.close()
        if recovery is not None and recovery is not threading.current_thread():
            release_off_turn(recovery.join)
        for actor in actors:
            actor.stop(STOP_TIMEOUT_S)

    def _ensure_actor(self, cell_id: str, *, owner: _ActorRestart | None = None) -> ActorCell | None:
        assert self._host is not None
        with self._lock:
            restart = self._actor_restarts.get(cell_id)
            if self._closed or self._host_closed or (owner is not None and owner is not restart):
                return None
            if self._actor_state(cell_id) is ActorState.QUARANTINED:
                return None
            restart = self._actor_restarts.get(cell_id)
            existing = self._actors.get(cell_id)
            if existing is not None:
                return existing
            if restart is not None and restart.active and restart is not owner:
                return None
            self._host.require_retained_mailbox_support()
            found = self._host.find(RECONCILE_ACTOR_GROUP, cell_id)
            if found is not None:
                if restart is not None:
                    return None
                self._actors[cell_id] = found
                return found if self._actor_state(cell_id) is ActorState.RUNNING else None
            incarnation = _ActorIncarnation(rebuild_pending=bool(restart and restart.has_index))
            spec = ActorSpec(
                name=f"{RECONCILE_ACTOR_GROUP}-{cell_id}",
                handler_factory=self._make_factory(cell_id, incarnation),
                mailbox_capacity=MAILBOX_CAPACITY,
                supervision_profile=STATE_AUTHORITY,
                event_sink=self._make_event_sink(cell_id, incarnation),
                group=RECONCILE_ACTOR_GROUP,
                key=cell_id,
            )
            try:
                actor = self._host.spawn(spec)
            except ActorSpawnRefused as error:
                if str(error) != _HOST_SPAWN_CLOSED:
                    raise
                self._host_closed = True
                self._cancel_turn_rechecks()
                self._stop_recoveries.clear()
                self._stop_recovery_cancel.set()
                _LOGGER.warning("cell reconcile handoff recovery ended: %s", error)
                return None
            self._actors[cell_id] = actor
            incarnation.actor = actor
            incarnation.epoch = incarnation.built_epoch
            self._incarnations[cell_id] = incarnation
            if restart is not None:
                restart.old_actor = None
                restart.replacement_authorized = False
                if not restart.active:
                    self._resume_actor_mailbox(cell_id)
            return actor

    def _make_factory(
        self, cell_id: str, incarnation: _ActorIncarnation
    ) -> Callable[[], _CellReconcileHandler]:
        def current_handoff() -> _ActorRestart | None:
            restart = self._actor_restarts.get(cell_id)
            if restart is not None and (
                self._incarnations.get(cell_id) is incarnation or restart.old_actor is incarnation.actor
            ):
                return restart
            return None

        def dequeue_documents(command: ReconcileDocCommand | None, through: int) -> tuple[ReconcileDocCommand, ...]:
            with self._lock:
                restart = current_handoff()
                return restart.dequeue_index(command, through) if restart is not None else ()

        def begin_document(command: ReconcileDocCommand) -> bool:
            with self._lock:
                restart = current_handoff()
                entered = incarnation.enter_document(restart, command)
                if entered and restart is not None:
                    self._retire_empty_restart(cell_id, restart)
                return entered

        def permits_handoff_work(epoch: str) -> bool:
            with self._lock:
                if (
                    incarnation.expected_generation is not None
                    and incarnation.built_epoch == epoch
                    and self._incarnations.get(cell_id) is incarnation
                    and (actor := incarnation.actor) is not None
                    and self._actors.get(cell_id) is actor
                ):
                    status = actor.supervision_status()
                    if status[0] is ActorState.RUNNING:
                        self._apply_supervision_status(cell_id, actor, status)
                return cell_id not in self._held_handoffs

        def factory() -> _CellReconcileHandler:
            handler = _CellReconcileHandler(
                cell_id,
                facts_port=self._facts_port,
                effects_port=self._effects_port,
                get_last_cell=self._get_last_cell,
                dequeue_documents=dequeue_documents,
                begin_document=begin_document,
                owns_document=lambda: incarnation.owns_document,
                permits_handoff_work=permits_handoff_work,
                publish=self._publish_snapshot,
                remember_cell=self._remember_cell,
                get_rejected=self._get_rejected,
                set_rejected=self._set_rejected,
                accept_readiness=self._accept_actor_readiness if self._readiness_observer is not None else None,
            )
            with self._lock:
                if self._incarnations.get(cell_id) is incarnation and (actor := incarnation.actor) is not None:
                    status = actor.supervision_status()
                    self._apply_supervision_status(cell_id, actor, status)
                    self._invalidate_actor_epoch(cell_id, incarnation)
                    if status[0] is ActorState.RESTART_PENDING:
                        incarnation.expected_generation = status[1] + 1
                        restart = self._actor_restarts.setdefault(cell_id, _ActorRestart(None))
                        self._queue_stop_recovery(cell_id, restart)
                incarnation.built_epoch = handler.epoch
            return handler

        return factory

    def _make_event_sink(self, cell_id: str, incarnation: _ActorIncarnation) -> Callable[[ActorEvent], None]:
        return lambda event: self._on_actor_event(cell_id, incarnation, event)

    def _on_actor_event(self, cell_id: str, incarnation: _ActorIncarnation, event: ActorEvent) -> None:
        if event.kind not in (
            ActorEventKind.CHILD_FAILED,
            ActorEventKind.CHILD_QUARANTINED,
            ActorEventKind.CHILD_STOPPED,
            ActorEventKind.CHILD_RESTARTED,
            ActorEventKind.RESTART_SCHEDULED,
            ActorEventKind.COMMAND_COMPLETED,
            ActorEventKind.COMMAND_REJECTED,
        ):
            return
        with self._lock:
            if self._closed or incarnation.actor is None or incarnation.actor.handle != event.handle:
                return
            actor = self._actors.get(cell_id)
            restart = self._actor_restarts.get(cell_id)
            if event.kind is ActorEventKind.CHILD_STOPPED:
                stopping = actor or (restart.old_actor if restart is not None else None)
                if stopping is not None and stopping.handle == event.handle:
                    status = stopping.supervision_status()
                    if status[1] == event.generation and status[0] in (ActorState.STOPPING, ActorState.STOPPED):
                        self._apply_supervision_status(cell_id, stopping, status)
                        restart = self._actor_restarts[cell_id]
                        restart.recover_index()
                        self._queue_stop_recovery(cell_id, restart)
                return
            if actor is None or self._incarnations.get(cell_id) is not incarnation:
                return
            if event.kind in (ActorEventKind.COMMAND_COMPLETED, ActorEventKind.COMMAND_REJECTED):
                if self._mailbox_retry_pending(cell_id) or (restart is not None and restart.pending_index):
                    self._resume_actor_mailbox(cell_id)
                return
            status = actor.supervision_status()
            if status[1] != event.generation:
                return
            if event.kind is ActorEventKind.RESTART_SCHEDULED and status[2] != event.generation:
                return
            self._apply_supervision_status(cell_id, actor, status)
            if event.kind is not ActorEventKind.CHILD_RESTARTED:
                self._invalidate_actor_epoch(cell_id, incarnation)
                if (restart := self._actor_restarts.get(cell_id)) is not None:
                    self._queue_stop_recovery(cell_id, restart)

    def _invalidate_actor_epoch(self, cell_id: str, incarnation: _ActorIncarnation) -> None:
        incarnation.epoch = None
        self._cancel_turn_recheck(cell_id)
        incarnation.pending_completions.clear()
        incarnation.rebuild_pending = False
        registration = self._readiness.get(cell_id)
        if registration is not None:
            registration.invalidate()

    def _get_last_cell(self, cell_id: str) -> Cell | None:
        with self._lock:
            return self._last_cells.get(cell_id)

    def _remember_cell(self, cell: Cell) -> None:
        with self._lock:
            existing = self._last_cells.get(cell.cell_id)
            if existing is not None and cell.revision <= existing.revision:
                return
            self._last_cells[cell.cell_id] = cell

    def _get_rejected(self, cell_id: str) -> _RejectedOverlay | None:
        with self._lock:
            return self._rejected.get(cell_id)

    def _set_rejected(self, cell_id: str, overlay: _RejectedOverlay | None) -> None:
        with self._lock:
            if overlay is None:
                self._rejected.pop(cell_id, None)
            else:
                self._rejected[cell_id] = overlay

    def _publish_snapshot(self, cell_id: str, snapshot: CellReconcileSnapshot) -> None:
        with self._lock:
            self._snapshots[cell_id] = snapshot
            self._schedule_turn_recheck(cell_id, snapshot)

    def _cancel_turn_rechecks(self) -> None:
        for timer in self._turn_rechecks.values():
            timer.cancel()
        self._turn_rechecks.clear()

    def _cancel_turn_recheck(self, cell_id: str) -> None:
        if (timer := self._turn_rechecks.pop(cell_id, None)) is not None:
            timer.cancel()

    def _schedule_turn_recheck(self, cell_id: str, snapshot: CellReconcileSnapshot) -> None:
        if self._closed or self._host_closed or cell_id in self._turn_rechecks or not any(
            m.waiting_for_restart_turn and m.in_flight_work_id is None for m in snapshot.members
        ):
            return
        incarnation = self._incarnations.get(cell_id)
        if self._host is not None and (incarnation is None or incarnation.epoch != snapshot.epoch):
            return
        timer = threading.Timer(0.5, lambda: self._recheck_turns(cell_id, timer))
        timer.daemon = True
        self._turn_rechecks[cell_id] = timer
        timer.start()

    def _recheck_turns(self, cell_id: str, timer: threading.Timer | None = None) -> None:
        with self._lock:
            if timer is not None and self._turn_rechecks.get(cell_id) is not timer:
                return
            self._cancel_turn_recheck(cell_id)
            if self._closed or self._host_closed:
                return
            snapshot = self._snapshots[cell_id]
            if self._host is None:
                self._publish_snapshot(cell_id, self._cores[cell_id].recheck_turns())
            elif (actor := self._actors.get(cell_id)) is not None:
                restart = self._actor_restarts.get(cell_id)
                command = RecheckTurnsCommand(snapshot.epoch, restart.pending_boundary if restart is not None else 0)
                if actor.tell(command) is not AdmissionResult.ACCEPTED:
                    self._schedule_turn_recheck(cell_id, snapshot)


__all__ = ["CellReconcileCoordinator", "CellReconcileSnapshot", "RECONCILE_ACTOR_GROUP", "ReconcileMemberSnapshot"]
