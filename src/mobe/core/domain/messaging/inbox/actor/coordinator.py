# Decision record (file header; no inline comments by repository rule):
# - The actor engine keeps the mailbox across a restart and accepts tells
#   while restart_pending (ABI v1 5.2, 6.3.5). Fenced commands and I/O
#   completions are stamped with the generation read at submit time, which
#   is still the failed generation g during that window and would be
#   rejected as STALE by generation g + 1. submit() and _on_io_completion()
#   therefore treat restart_pending exactly like the shipped CLOSED window:
#   PORT_CLOSING "restarting" for commands and a CLOSED retry for completions
#   (待 HQ 追认).
# - _factory_generation advances only after DeliveryCustody was built, so a
#   failed restart factory cannot leave the handler fence ahead of the
#   engine generation.
# - stopping (ABI v1 5.4) is terminal for the port: a stopping actor never
#   accepts again, so CLOSED in that state latches the port closed.
# - An abrupt error leaving _on_io_completion's tell() (2026-12-23): the
#   completion claim returns to RETRY for its own generation before the error
#   propagates, so the lane thread offers the result again instead of
#   looping on a claim nobody will settle.  A copy that was queued after all
#   is ended by the actor's same-generation rule.  Ordinary exceptions keep
#   the OVERLOADED retry.
# - A handoff settles the receipt, so the actor drops a copy of the result
#   that is still in its mailbox and the row is sent again (#2226).  At the
#   completion deadline a successful result that a running actor has already
#   taken therefore stays with the I/O worker, and the receipt is marked kept
#   until it settles.  Once the actor is no longer running, a kept result is
#   handed off like any result it never took.  There is no time limit while
#   the actor runs: a limit would send the message twice again, and an actor
#   that never returns from a command is an outage with or without one.
#   drain() still ends at its own timeout then, before it asks the worker.
# - lost_work_since (#2876): the engine takes a command out of the mailbox
#   before it runs and never runs it again, so a command that fails is gone
#   although the mailbox then looks finished.  Failures are counted where the
#   command runs, because the engine shows the actor idle for a moment before
#   it records the failure.  _broken is only ever set, never cleared: another
#   drain may already have stopped the quarantined actor.
from __future__ import annotations
import logging
import threading
import time
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from mobe.kernel import (
    STATE_AUTHORITY,
    ActorHandle,
    ActorSpec,
    ActorState,
    AdmissionResult,
    DrainReport,
)
from mobe.kernel import PortAdmission, PortCommandRejected
from mobe.core.domain.messaging.inbox.contracts.api  import (
    DeliveryTransport,
    InboxMessage,
)
from mobe.core.domain.messaging.inbox.contracts.origin import (
    OriginClaim,
    SessionCurrentFn,
)
from mobe.core.domain.messaging.inbox.contracts.ports  import (
    CloseInboxCommand,
    InboxCommand,
    InboxCountsProjection,
    InboxEventSink,
    InboxProjectionPort,
    WakeOutboxRecipientCommand,
)
from mobe.core.domain.messaging.inbox.service.policy  import RetryPolicy


from .custody import DeliveryCustody
from mobe.error.codes import INBOX_CONTENT_INVALID
from mobe.core.domain.messaging.inbox.contracts.content import InboxContentInvalid

from .errors import InboxAuthorityTimeout, InboxAuthorityUnavailable
from .events import (
    CompletionReceiptClaim,
    CompletionReceiptState,
    DispatchIoCompleted,
    DispatchIoFailed,
    DispatchIoKind,
    DispatchIoRequested,
    DispatchOutcomeKind,
    ReassociateIoCompletion,
    ReconcileIoHandoffs,
)
from .internal import (
    OriginCustody,
    _CompletionReceipts,
    _DurableCompletionHandoffs,
    _EventFanout,
    _ProjectionState,
)
from .worker import COMPLETION_DEADLINE_REASON, DeliveryIoWorker
from mobe.kernel import ipc_errors

_LOG = logging.getLogger(__name__)
_RETRY_KINDS = frozenset({"retry", "custody_retry"})
_SENT_OUTCOMES = frozenset({DispatchOutcomeKind.DELIVERED, DispatchOutcomeKind.CUSTODY})

class DeliveryCustodyCoordinator(InboxProjectionPort):
    """Bounded, event-only command admission for the delivery authority."""

    def __init__(
        self,
        database: Path,
        transport: DeliveryTransport,
        event_sink: InboxEventSink,
        *,
        actor_host=None,
        mailbox_capacity: int = 128,
        io_capacity: int = 32,
        completion_deadline: float = 1.0,
        completion_backoff: tuple[float, ...] = (0.005, 0.01, 0.02, 0.05),
        completion_receipt_timeout: float = 0.1,
        retry_policy: RetryPolicy | None = None,
        max_inbox_items: int = 10_000,
        max_custody_bytes: int = 1 << 30,
        node_id: str = "local",
        service_options: dict[str, object] | None = None,
        session_current: SessionCurrentFn | None = None,
    ) -> None:
        if actor_host is None:
            raise ValueError("delivery custody coordinator requires an actor host")
        if completion_receipt_timeout <= 0:
            raise ValueError("completion receipt timeout must be positive")
        self._events = _EventFanout(event_sink)
        self._projection = _ProjectionState()
        self._origin_claims = OriginCustody(session_current=session_current)
        self._lifecycle_lock = threading.Lock()
        self._closing = False
        self._broken = False
        self._failed_commands = 0
        self._factory_generation = 0
        self._active_handler: DeliveryCustody | None = None
        self._database = database
        self._receipts = _CompletionReceipts(io_capacity + 1)
        self._handoffs = _DurableCompletionHandoffs(io_capacity + 1, self._receipts)
        self._completion_receipt_timeout = completion_receipt_timeout
        options = dict(service_options or {})
        alarm_human_delivery = options.pop("alarm_human_delivery", None)
        if alarm_human_delivery is not None and not callable(alarm_human_delivery):
            raise TypeError("alarm_human_delivery must be callable")
        self._io_worker = DeliveryIoWorker(
            transport,
            self._on_io_completion,
            self._record_durable_handoff,
            actor_host=actor_host,
            capacity=io_capacity,
            alarm_human_delivery=alarm_human_delivery,
            node_id=node_id,
            completion_deadline=completion_deadline,
            completion_backoff=completion_backoff,
        )

        def factory() -> Callable[[object], None]:
            with self._lifecycle_lock:
                generation = self._factory_generation + 1
            handler = DeliveryCustody(
                database,
                self._events,
                self._projection,
                self._io_worker,
                self._handoffs,
                self._receipts,
                generation=generation,
                retry_policy=retry_policy,
                max_inbox_items=max_inbox_items,
                max_custody_bytes=max_custody_bytes,
                node_id=node_id,
                service_options=options,
                origin_claims=self._origin_claims,
            )
            with self._lifecycle_lock:
                self._factory_generation = generation
                self._active_handler = handler

            def run(command: object) -> None:
                try:
                    handler(command)
                except BaseException:
                    self._failed_commands += 1
                    raise

            return run

        try:
            self._cell = actor_host.spawn(
                ActorSpec(
                    name="delivery-custody",
                    handler_factory=factory,
                    mailbox_capacity=mailbox_capacity,
                    supervision_profile=STATE_AUTHORITY,
                    undelivered_sink=self._undelivered,
                )
            )
        except BaseException:
            self._io_worker.drain(1.0)
            raise
        self._handle: ActorHandle = self._cell.handle

    def _undelivered(self, command: object, reason: str) -> None:
        if not isinstance(command, WakeOutboxRecipientCommand):
            return
        self._events.publish(
            PortCommandRejected(
                correlation_id=command.correlation_id,
                domain="inbox",
                generation=self._cell.snapshot().generation,
                version=self._projection.version,
                code=reason,
                detail="accepted recipient wake never began",
                admission=PortAdmission.CLOSING,
            )
        )

    @property
    def handle(self) -> ActorHandle:
        return self._handle

    @property
    def generation(self) -> int:
        return self._cell.snapshot().generation

    @property
    def version(self) -> int:
        return self._projection.version

    def wait_for_version(self, version: int, timeout: float) -> int:
        return self._projection.wait_for_version(version, timeout)

    def submit(self, command: InboxCommand) -> PortAdmission:
        rejection: tuple[PortAdmission, str, str] | None = None
        with self._lifecycle_lock:
            if self._closing:
                rejection = (
                    PortAdmission.CLOSING,
                    ipc_errors.PORT_CLOSING,
                    "delivery coordinator is closing",
                )
            else:
                admission = (
                    AdmissionResult.CLOSED
                    if self._restart_pending()
                    else self._cell.tell(command)
                )
                if admission is AdmissionResult.ACCEPTED:
                    if isinstance(command, CloseInboxCommand):
                        self._closing = True
                    return PortAdmission.ACCEPTED
                if admission is AdmissionResult.OVERLOADED:
                    rejection = (
                        PortAdmission.OVERLOADED,
                        ipc_errors.PORT_OVERLOADED,
                        "delivery actor mailbox capacity is exhausted",
                    )
                else:
                    # CLOSED means "the current generation is not accepting",
                    # which a one-for-one restart produces transiently while
                    # the guardian rebuilds the handler (D12/D13).  Latching
                    # the port on that would make every supervised restart
                    # permanently unrecoverable, so only a terminal guardian
                    # state closes it for good.
                    terminal = self._cell.snapshot().state in {
                        ActorState.QUARANTINED,
                        ActorState.STOPPING,
                        ActorState.STOPPED,
                    }
                    self._closing = terminal
                    rejection = (
                        PortAdmission.CLOSING,
                        ipc_errors.PORT_CLOSING,
                        (
                            "delivery actor is not accepting commands"
                            if terminal
                            else "delivery actor is restarting"
                        ),
                    )
        assert rejection is not None
        mapped, code, detail = rejection
        self._publish_admission_rejection(
            command,
            admission=mapped,
            code=code,
            detail=detail,
        )
        return mapped

    def call(
        self,
        command: InboxCommand,
        expected: type[object],
        *,
        timeout: float,
    ) -> object:
        """Bounded synchronous wait permitted only at system protocol edges."""

        reply = self._events.expect(command.correlation_id, expected)
        started = time.monotonic()
        admission = self.submit(command)
        if admission is not PortAdmission.ACCEPTED:
            self._events.cancel(command.correlation_id)
            raise InboxAuthorityUnavailable(
                f"inbox command admission failed: {admission.value}"
            )
        try:
            event = reply.wait(timeout)
        except InboxAuthorityTimeout as exc:
            # Say what the actor was doing when the reply deadline passed:
            # busy with earlier commands, idle with this one still queued, or
            # a waiter that itself woke far past its deadline.
            raise InboxAuthorityTimeout(
                f"{exc}; {self._timeout_evidence(started, timeout)}"
            ) from exc
        finally:
            self._events.cancel(command.correlation_id)
        if isinstance(event, PortCommandRejected):
            if event.code == "MESSAGE_NOT_FOUND":
                raise KeyError(event.detail)
            if event.code == INBOX_CONTENT_INVALID:
                raise InboxContentInvalid(event.detail)
            raise InboxAuthorityUnavailable(f"{event.code}: {event.detail}")
        return event

    def _timeout_evidence(self, started: float, timeout: float) -> str:
        waited = time.monotonic() - started
        try:
            snapshot = self._cell.snapshot()
        except Exception as exc:  # noqa: BLE001 - evidence must not mask the timeout
            return f"waited {waited:.3f}s of {timeout:.3f}s; actor snapshot failed: {exc!r}"
        return (
            f"waited {waited:.3f}s of {timeout:.3f}s; actor state={snapshot.state.value} "
            f"generation={snapshot.generation} queued={snapshot.queued} "
            f"in_flight={snapshot.in_flight} failures={snapshot.failures_in_window}"
        )

    def read_counts(self) -> InboxCountsProjection:
        return self._projection.read_counts()

    def read_pending(self, recipient: str) -> tuple[InboxMessage, ...]:
        return self._projection.read_pending(recipient)

    def has_pending_work(self, recipient: str) -> bool:
        return self._projection.has_pending_work(recipient)

    def read_claimed_message_ids(self) -> frozenset[str]:
        return self._projection.read_claimed_message_ids()

    def read_origin_claims(self) -> dict[str, OriginClaim]:
        return self._origin_claims.snapshot()

    def drain(self, timeout: float = 5.0) -> DrainReport:
        """Drain state, then I/O, then fenced completions for this domain only."""

        started = time.monotonic()
        deadline = started + max(0.0, timeout)
        with self._lifecycle_lock:
            self._closing = True

        if not self._wait_state_idle(deadline):
            return DrainReport(
                complete=False,
                elapsed=time.monotonic() - started,
                remaining=(self._handle,),
            )
        if not self._io_worker.drain(max(0.0, deadline - time.monotonic())):
            return DrainReport(
                complete=False,
                elapsed=time.monotonic() - started,
                remaining=(self._handle,),
            )
        if not self._wait_state_idle(deadline):
            return DrainReport(
                complete=False,
                elapsed=time.monotonic() - started,
                remaining=(self._handle,),
            )
        if self._cell.snapshot().state is ActorState.QUARANTINED:
            self._broken = True
        complete = self._cell.stop(
            timeout=max(0.0, deadline - time.monotonic()),
        )
        if complete:
            with self._lifecycle_lock:
                handler = self._active_handler
            if handler is not None:
                handler.close_storage()
            self._handoffs.consume_all()
        return DrainReport(
            complete=complete,
            elapsed=time.monotonic() - started,
            remaining=() if complete else (self._handle,),
        )

    @property
    def failed_commands(self) -> int:
        return self._failed_commands

    def lost_work_since(self, failed_commands: int) -> bool:
        """Whether a command failed since that count, or a drain found the actor quarantined."""

        return self._broken or self._failed_commands != failed_commands

    def _wait_state_idle(self, deadline: float) -> bool:
        while time.monotonic() < deadline:
            snapshot = self._cell.snapshot()
            if snapshot.queued == 0 and snapshot.in_flight == 0:
                return True
            time.sleep(min(0.005, max(0.0, deadline - time.monotonic())))
        snapshot = self._cell.snapshot()
        return snapshot.queued == 0 and snapshot.in_flight == 0

    def _restart_pending(self) -> bool:
        return self._cell.snapshot().state is ActorState.RESTART_PENDING

    def _on_io_completion(
        self,
        request: DispatchIoRequested,
        event: DispatchIoCompleted | DispatchIoFailed,
    ) -> AdmissionResult:
        admission = self._offer_io_completion(request, event)
        if (
            admission is not AdmissionResult.ACCEPTED
            and self._receipts.is_kept(event.receipt_token)
            and self._cell.snapshot().state is not ActorState.RUNNING
            and self._record_durable_handoff(request, event, "state-actor-closed")
        ):
            return AdmissionResult.ACCEPTED
        return admission

    def _keep_sent_result(
        self,
        request: DispatchIoRequested,
        completion: DispatchIoCompleted | DispatchIoFailed,
    ) -> bool:
        """Keep a result whose handoff would only make a sent message go out again."""

        return (
            isinstance(completion, DispatchIoCompleted)
            and any(outcome.kind in _SENT_OUTCOMES for outcome in completion.outcomes)
            and self._cell.snapshot().state is ActorState.RUNNING
            and self._receipts.keep(request.receipt_token)
        )

    def _offer_io_completion(
        self,
        request: DispatchIoRequested,
        event: DispatchIoCompleted | DispatchIoFailed,
    ) -> AdmissionResult:
        snapshot = self._cell.snapshot()
        if snapshot.state is ActorState.RESTART_PENDING:
            return AdmissionResult.CLOSED
        generation = snapshot.generation
        if generation != event.generation:
            if (
                request.kind is DispatchIoKind.DELIVERY
                and request.completion_kind in _RETRY_KINDS
            ):
                if self._settle_superseded_retry(request, event):
                    return AdmissionResult.ACCEPTED
                return AdmissionResult.CLOSED
            command: object = ReassociateIoCompletion(
                correlation_id=event.correlation_id,
                generation=generation,
                version=self._projection.version,
                request=request,
                completion=event,
            )
        else:
            command = replace(event, completion_kind=request.completion_kind)
        if not event.receipt_token:
            return AdmissionResult.CLOSED
        claim = self._receipts.claim(event.receipt_token, generation)
        if claim is CompletionReceiptClaim.FULL:
            return AdmissionResult.OVERLOADED
        if claim is CompletionReceiptClaim.SETTLED:
            return AdmissionResult.ACCEPTED
        if claim is CompletionReceiptClaim.NEW:
            try:
                admission = self._cell.tell(command)
            except Exception:
                admission = AdmissionResult.OVERLOADED
            except BaseException:
                self._receipts.acknowledge(
                    event.receipt_token,
                    CompletionReceiptState.RETRY,
                    generation=generation,
                )
                raise
            if admission is not AdmissionResult.ACCEPTED:
                self._receipts.acknowledge(
                    event.receipt_token,
                    CompletionReceiptState.RETRY,
                    generation=generation,
                )
                return admission
        still_queued = claim is CompletionReceiptClaim.WAIT and self._receipts.is_kept(event.receipt_token)
        receipt = self._receipts.wait(
            event.receipt_token,
            0.0 if still_queued else self._completion_receipt_timeout,
        )
        if receipt is CompletionReceiptState.SETTLED:
            return AdmissionResult.ACCEPTED
        if receipt is CompletionReceiptState.RETRY:
            return AdmissionResult.CLOSED
        return AdmissionResult.OVERLOADED

    def _settle_superseded_retry(
        self,
        request: DispatchIoRequested,
        completion: DispatchIoCompleted | DispatchIoFailed,
    ) -> bool:
        """Settle a retry result that no later generation can apply.

        A message that still has its row is sent again; one without a row was
        decided. Keeping the result would only hold its worker, so it needs no
        more than a readable database. Its receipt must settle too: a pending
        one would fill the bounded receipt table.
        """

        table = "custody" if request.completion_kind == "custody_retry" else "outbox"
        message_ids = tuple(item.message.message_id for item in request.items)
        held = self._held_message_ids(table, message_ids)
        if held is None:
            return False
        missing = [message_id for message_id in message_ids if message_id not in held]
        if missing:
            _LOG.warning(
                "inbox.old_result.rows_missing table=%s generation=%s messageIds=%s: "
                "settled without its rows, the actor restarted during the send",
                table,
                request.generation,
                missing,
            )
        self._receipts.acknowledge(request.receipt_token, CompletionReceiptState.SETTLED, observed=True)
        self._publish_handoff(completion, "retry-superseded-by-restart")
        return True

    def _record_durable_handoff(
        self,
        request: DispatchIoRequested,
        completion: DispatchIoCompleted | DispatchIoFailed,
        reason: str,
    ) -> bool:
        if request.kind is not DispatchIoKind.DELIVERY:
            return False
        if reason == COMPLETION_DEADLINE_REASON and self._keep_sent_result(request, completion):
            return False
        outbox_ids = tuple(
            item.message.message_id
            for item in request.items
            if not item.custody_retry
        )
        custody_ids = tuple(
            item.message.message_id
            for item in request.items
            if item.custody_retry
        )
        if not self._table_holds_all("outbox", outbox_ids):
            return False
        if not self._table_holds_all("custody", custody_ids):
            return False
        if not self._handoffs.record(request.correlation_id, request.receipt_token):
            return False
        self._publish_handoff(completion, reason)
        with self._lifecycle_lock:
            closing = self._closing
        if closing:
            self._cell.tell(ReconcileIoHandoffs(request.correlation_id))
        return True

    def _publish_handoff(
        self,
        completion: DispatchIoCompleted | DispatchIoFailed,
        reason: str,
    ) -> None:
        try:
            self._events.publish(
                DispatchIoFailed(
                    correlation_id=completion.correlation_id,
                    generation=completion.generation,
                    version=completion.version,
                    code="COMPLETION_DURABLY_HANDED_OFF",
                    detail=reason,
                )
            )
        except Exception:
            pass

    def _table_holds_all(self, table: str, message_ids: tuple[str, ...]) -> bool:
        if not message_ids:
            return True
        held = self._held_message_ids(table, message_ids)
        return held is not None and held.issuperset(message_ids)

    def _held_message_ids(
        self, table: str, message_ids: tuple[str, ...]
    ) -> frozenset[str] | None:
        """The given messages that still have a row, or None when unreadable."""

        if table not in {"outbox", "custody"}:
            raise ValueError(f"unsupported durable handoff table: {table}")
        try:
            connection = sqlite3.connect(
                f"{self._database.resolve().as_uri()}?mode=ro",
                uri=True,
                timeout=0.05,
            )
            try:
                placeholders = ",".join("?" for _ in message_ids)
                rows = connection.execute(
                    f"SELECT message_id FROM {table} "
                    f"WHERE message_id IN ({placeholders})",
                    message_ids,
                ).fetchall()
            finally:
                connection.close()
        except sqlite3.Error:
            return None
        return frozenset(str(row[0]) for row in rows)

    def _publish_admission_rejection(
        self,
        command: InboxCommand,
        *,
        admission: PortAdmission,
        code: str,
        detail: str,
    ) -> None:
        self._events.publish(
            PortCommandRejected(
                correlation_id=command.correlation_id,
                domain="inbox",
                generation=self._cell.snapshot().generation,
                version=self._projection.version,
                code=code,
                detail=detail,
                admission=admission,
            )
        )
