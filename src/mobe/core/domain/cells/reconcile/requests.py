"""Correlated request/reply between the reconcile coordinator and its actors.

Decision notes (cell model slice I6-2, actor boundary gate):

- Actor-domain code never calls a blocking ``ActorCell.ask``; the only
  sanctioned blocking site is the kernel actor-runtime port.  The coordinator
  therefore ``tell``s a ``ReconcileRequest`` carrying a one-shot
  ``ReconcileReply``; the handler completes the reply (or fails it when the
  command raises) before returning, the same tell-plus-correlated-reply shape
  as the harness actor facade.
- A request whose ``tell`` is not ``ACCEPTED`` (overloaded, closed) or raises
  is refused at once: the caller never waits for an actor that has not taken
  the command.
- The caller's wait is bounded by the coordinator's request timeout, and
  ``ReconcileRequests.close`` fails every outstanding reply so a coordinator
  shutdown releases waiting callers immediately instead of at the deadline.
- Every refusal is fail-closed: the coordinator maps it to "no snapshot" or
  ``False`` exactly as the earlier ask-based path did.
- ``settle_request`` fails a reply with a ``ReconcileRequestRefused`` naming
  the handler's error, never the raw exception object: an exception that is
  not an ``Exception`` (``SystemExit``, ``KeyboardInterrupt``) must not cross
  into the caller's thread, where the coordinator only catches ``Exception``.
  The original error is still re-raised in the actor so supervision sees it.
- A ``BeginWorkCommand`` whose reply is already settled (the caller timed out
  or the coordinator closed) is skipped: the caller was told ``False`` and
  will never call ``finish_work``, so claiming the slot would hold it forever
  and block that member's drain.  Other commands still run after a timeout:
  they settle document, effect or rebuild state that later work depends on.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from mobe.core.domain.cells.codec import encode
from mobe.core.domain.cells.model import Cell, CellError
from mobe.kernel import ActorCell, AdmissionResult

from .effects import MemberEffectAction, MemberEffectCompletion, ReconcileFence

_LOGGER = logging.getLogger("mobe.core.domain.cells.reconcile")


def _tell_actor_command(actor: ActorCell, command: object) -> AdmissionResult:
    try:
        if isinstance(command, ReconcileDocCommand):
            return actor.tell(command, require_retained_mailbox=True)
        return actor.tell(command)
    except Exception:
        _LOGGER.warning("cell reconcile tell failed command=%s", type(command).__name__, exc_info=True)
        return AdmissionResult.CLOSED


@dataclass(frozen=True, slots=True)
class ReconcileDocCommand:
    cell: Cell
    recheck: frozenset[str] = frozenset()
    index_order: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class CompleteEffectCommand:
    completion: MemberEffectCompletion
    index_through: int = field(default=0, compare=False)


@dataclass(frozen=True, slots=True)
class BeginWorkCommand:
    member: str
    work_id: str


@dataclass(frozen=True, slots=True)
class FinishWorkCommand:
    member: str
    work_id: str
    index_through: int = 0


@dataclass(frozen=True, slots=True)
class RecheckTurnsCommand:
    epoch: str
    index_through: int = field(default=0, compare=False)


def drain_index_boundary(command: object, current_epoch: str) -> int:
    if isinstance(command, FinishWorkCommand):
        return command.index_through
    if isinstance(command, CompleteEffectCommand) and command.completion.fence.epoch == current_epoch:
        return command.index_through
    if isinstance(command, RecheckTurnsCommand) and command.epoch == current_epoch:
        return command.index_through
    return 0


@dataclass(frozen=True, slots=True)
class RebuildCommand:
    pass


@dataclass(frozen=True, slots=True)
class ActorReadinessProbe:
    """Trusted registration summary and request identity for one Cell route."""

    cell_id: str
    agent_id: str
    entity_token: str
    route_epoch: int
    request_id: str
    held_digest: str
    members: frozenset[str]


@dataclass(frozen=True, slots=True)
class ActorReadinessCommand:
    """Deliver the probe to a single handler incarnation."""

    probe: ActorReadinessProbe
    actor_epoch: str


@dataclass(frozen=True, slots=True)
class ActorReadinessReceipt:
    """The handler loaded the registration summary and can receive requests."""

    probe: ActorReadinessProbe
    actor_epoch: str


@dataclass(frozen=True, slots=True)
class ActorMemberReady:
    """An observer notification for one member of a confirmed registration."""

    receipt: ActorReadinessReceipt
    member: str


@dataclass(slots=True)
class _ReadinessRegistration:
    """A route's unconfirmed probe and members still owed to the observer."""

    probe: ActorReadinessProbe
    pending_members: frozenset[str]
    sent_epoch: str | None = None
    receipt: ActorReadinessReceipt | None = None
    retry_probe: bool = False

    def invalidate(self) -> None:
        self.sent_epoch = None
        self.receipt = None
        self.retry_probe = False

    def send_probe(self, actor: ActorCell, epoch: str) -> AdmissionResult:
        if self.sent_epoch == epoch:
            return AdmissionResult.ACCEPTED
        admission = _tell_actor_command(actor, ActorReadinessCommand(self.probe, epoch))
        self.retry_probe = admission is AdmissionResult.OVERLOADED
        if admission is AdmissionResult.ACCEPTED:
            self.sent_epoch = epoch
        return admission


def _same_document(left: Cell, right: Cell) -> bool:
    if left is right:
        return True
    if left.revision != right.revision:
        return False
    try:
        return encode(left) == encode(right)
    except (CellError, TypeError, ValueError, RecursionError):
        return False


@dataclass(slots=True)
class _ActorRestart:
    """Track direct index publications from admission to application under the coordinator lock.

    Restoring items are claimed for the next application; an ordered drain
    may claim them before a native copy reaches handler entry. Admitted items
    remain in the native FIFO across supervision and are recovered only when
    it is discarded. Correlated requests settle independently of this custody.
    """

    old_actor: ActorCell | None
    active: bool = False
    restoring_index: deque[ReconcileDocCommand] = field(default_factory=deque)
    admitted_index: deque[ReconcileDocCommand] = field(default_factory=deque)
    pending_index: deque[ReconcileDocCommand] = field(default_factory=deque)
    replacement_authorized: bool = False

    @property
    def has_index(self) -> bool:
        return bool(self.restoring_index or self.admitted_index or self.pending_index)

    def append_index(self, command: ReconcileDocCommand) -> None:
        tail = self.pending_index or self.admitted_index or self.restoring_index
        if command.recheck or not tail or not _same_document(tail[-1].cell, command.cell):
            self.pending_index.append(command)

    def send_index(self, actor: ActorCell, *, queue_limit: int) -> AdmissionResult:
        if self.pending_index:
            slots = queue_limit - actor.snapshot().queued
            for _ in range(min(slots, len(self.pending_index))):
                admission = _tell_actor_command(actor, self.pending_index[0])
                if admission is not AdmissionResult.ACCEPTED:
                    return admission
                self.admitted_index.append(self.pending_index.popleft())
        return AdmissionResult.ACCEPTED

    @property
    def pending_boundary(self) -> int:
        return self.pending_index[-1].index_order if self.pending_index else 0

    def dequeue_index(self, command: ReconcileDocCommand | None, through: int) -> tuple[ReconcileDocCommand, ...]:
        """Keep custody of the prefix until entry, even if a native copy follows the drain."""
        if through:
            for queue in (self.admitted_index, self.pending_index):
                while queue and queue[0].index_order <= through:
                    self.restoring_index.append(queue.popleft())
        earlier = tuple(self.restoring_index)
        if self.admitted_index and self.admitted_index[0] is command:
            self.restoring_index.append(self.admitted_index.popleft())
        return earlier

    def begin_index(self, command: ReconcileDocCommand) -> None:
        if self.restoring_index and self.restoring_index[0] is command:
            self.restoring_index.popleft()

    def recover_index(self) -> None:
        self.pending_index.extendleft(reversed(self.admitted_index))
        self.pending_index.extendleft(reversed(self.restoring_index))
        self.admitted_index.clear()
        self.restoring_index.clear()


@dataclass(slots=True)
class _ActorIncarnation:
    """Mailbox state for one handle, with completion retries scoped to its epoch."""

    actor: ActorCell | None = None
    built_epoch: str | None = None
    expected_generation: int | None = None
    epoch: str | None = None
    rebuild_pending: bool = False
    owns_document: bool = False
    entered_index: int = 0
    pending_completions: dict[tuple[ReconcileFence, str, MemberEffectAction], CompleteEffectCommand] = field(
        default_factory=dict,
    )

    def enter_document(self, restart: _ActorRestart | None, command: ReconcileDocCommand) -> bool:
        if command.index_order:
            if command.index_order <= self.entered_index:
                return False
            self.entered_index = command.index_order
        if restart is not None:
            restart.begin_index(command)
        self.owns_document = True
        return True

    def send_rebuild(self, actor: ActorCell, command: RebuildCommand | ReconcileRequest) -> AdmissionResult:
        admission = _tell_actor_command(actor, command)
        self.rebuild_pending = admission is AdmissionResult.OVERLOADED
        if admission is AdmissionResult.ACCEPTED:
            self.owns_document = True
        return admission

    def send_completion(self, actor: ActorCell, completion: MemberEffectCompletion, index_through: int) -> None:
        if completion.fence.epoch != self.epoch:
            actor.tell(CompleteEffectCommand(completion))
            return
        command = CompleteEffectCommand(completion, index_through)
        if self.pending_completions or actor.tell(command) is AdmissionResult.OVERLOADED:
            key = (completion.fence, completion.attempt_id, completion.action)
            self.pending_completions.setdefault(key, command)

    def retry_completions(self, actor: ActorCell) -> AdmissionResult:
        while self.pending_completions:
            key = next(iter(self.pending_completions))
            admission = _tell_actor_command(actor, self.pending_completions[key])
            if admission is not AdmissionResult.ACCEPTED:
                return admission
            del self.pending_completions[key]
        return AdmissionResult.ACCEPTED


class ReconcileRequestRefused(RuntimeError):
    """The reconcile actor did not take, or could not answer, a request."""


class ReconcileReply:
    """One-shot reply slot completed by the reconcile actor handler."""

    def __init__(self) -> None:
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._value: object = None
        self._error: BaseException | None = None

    @property
    def settled(self) -> bool:
        return self._ready.is_set()

    def complete(self, value: object) -> None:
        with self._lock:
            if self._ready.is_set():
                return
            self._value = value
            self._ready.set()

    def fail(self, error: BaseException) -> None:
        with self._lock:
            if self._ready.is_set():
                return
            self._error = error
            self._ready.set()

    def wait(self, timeout: float) -> object:
        if not self._ready.wait(timeout):
            self.fail(TimeoutError("cell reconcile actor reply deadline elapsed"))
        if self._error is not None:
            raise self._error
        return self._value


@dataclass(frozen=True, slots=True)
class ReconcileRequest:
    """A coordinator command plus the reply the handler must settle."""

    command: object
    reply: ReconcileReply


def submit_ordered_request(actor: ActorCell, request: ReconcileRequest, through: int) -> AdmissionResult:
    command = request.command
    if isinstance(command, FinishWorkCommand):
        ordered = FinishWorkCommand(command.member, command.work_id, through)
        return actor.tell(ReconcileRequest(ordered, request.reply))
    if through:
        return AdmissionResult.OVERLOADED
    return actor.tell(request, require_retained_mailbox=True)


def settle_request(request: ReconcileRequest, dispatch: Callable[[object], object]) -> object:
    """Run *request* through *dispatch* in the actor and settle its reply."""

    if request.reply.settled and isinstance(request.command, BeginWorkCommand):
        return False
    try:
        value = dispatch(request.command)
    except BaseException as error:
        request.reply.fail(ReconcileRequestRefused(f"{type(error).__name__}: {error}"))
        raise
    request.reply.complete(value)
    return value


class ReconcileRequests:
    """Issue correlated requests and release them all on close."""

    def __init__(self, timeout_s: float) -> None:
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._pending: set[ReconcileReply] = set()
        self._closed = False

    def request(self, submit: Callable[[ReconcileRequest], AdmissionResult], command: object) -> object:
        reply = ReconcileReply()
        with self._lock:
            if self._closed:
                raise ReconcileRequestRefused("cell reconcile coordinator closed")
            self._pending.add(reply)
        try:
            admission = submit(ReconcileRequest(command, reply))
            if admission is not AdmissionResult.ACCEPTED:
                raise ReconcileRequestRefused(f"cell reconcile actor admission {admission}")
            return reply.wait(self._timeout_s)
        finally:
            with self._lock:
                self._pending.discard(reply)

    def try_request(self, submit: Callable[[ReconcileRequest], AdmissionResult], command: object) -> tuple[bool, object]:
        try:
            return True, self.request(submit, command)
        except Exception as error:
            _LOGGER.warning(
                "cell reconcile actor request failed command=%s error_type=%s detail=%s",
                type(command).__name__, type(error).__name__, str(error)[:200],
            )
            return False, None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pending = list(self._pending)
            self._pending.clear()
        for reply in pending:
            reply.fail(ReconcileRequestRefused("cell reconcile coordinator closed"))


__all__ = [
    "BeginWorkCommand",
    "CompleteEffectCommand",
    "FinishWorkCommand",
    "RebuildCommand",
    "ReconcileDocCommand",
    "ReconcileReply",
    "ReconcileRequest",
    "ReconcileRequestRefused",
    "ReconcileRequests",
    "settle_request",
]
