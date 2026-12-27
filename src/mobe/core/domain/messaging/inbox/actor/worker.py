from __future__ import annotations
import itertools
import threading
import time
import json
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import NAMESPACE_URL, uuid5
from collections.abc import Callable
from mobe.core.domain.messaging.alarm import (
    Alarm,
    AlarmDelivery,
    AlarmEmitter,
)
from mobe.kernel import (
    AdmissionResult,
    EffectCompleted,
    EffectRequest,
    message_limits,
)
from mobe.core.domain.messaging.inbox.contracts.api  import (
    DeliveryLifecycle,
    DeliveryTransport,
    InboxMessage,
    first_custodian,
)


from .events import (
    DispatchIoCompleted,
    DispatchIoFailed,
    DispatchIoKind,
    DispatchIoRequested,
    DispatchItem,
    DispatchOutcome,
    DispatchOutcomeKind,
)

if TYPE_CHECKING:
    from mobe.kernel import ActorHost

_RETRY_SECONDS = 0.05
COMPLETION_DEADLINE_REASON = "completion-admission-deadline"


@dataclass(slots=True)
class _Released:
    """One request handed to the lane; its keys stay taken until it settles."""

    request: DispatchIoRequested
    keys: frozenset[str]
    offered: bool = False


class DeliveryIoWorker:
    """Bounded I/O on one effect lane with FIFO custody per recipient.

    The state actor retains business decisions. This adapter only schedules
    already-typed effects and holds their credits through receipt handoff.

    The lane gives no order, so a request reaches it only once all its recipients
    are free. A result nobody accepts stays on its lane worker, which offers it
    again; the native effect never runs twice.
    """

    def __init__(
        self,
        transport: DeliveryTransport,
        completion_sink: Callable[
            [DispatchIoRequested, DispatchIoCompleted | DispatchIoFailed],
            AdmissionResult,
        ],
        handoff_sink: Callable[
            [DispatchIoRequested, DispatchIoCompleted | DispatchIoFailed, str], bool
        ],
        *,
        actor_host: ActorHost,
        capacity: int = 32,
        alarm_human_delivery: AlarmDelivery | None = None,
        node_id: str = "local",
        completion_deadline: float = 1.0,
        completion_backoff: tuple[float, ...] = (0.005, 0.01, 0.02, 0.05),
    ) -> None:
        if capacity < 1:
            raise ValueError("I/O capacity must be at least 1")
        if completion_deadline <= 0:
            raise ValueError("completion deadline must be positive")
        if not completion_backoff or any(delay <= 0 for delay in completion_backoff):
            raise ValueError("completion backoff must contain positive delays")
        self._transport = transport
        self._completion_sink = completion_sink
        self._handoff_sink = handoff_sink
        self._alarm_human_delivery = alarm_human_delivery
        self._node_id = node_id
        self._completion_deadline = completion_deadline
        self._completion_backoff = completion_backoff
        self._condition = threading.Condition()
        self._capacity = capacity + 1  # preserve prior queued + running credit bound
        self._waiting: deque[DispatchIoRequested] = deque()
        self._released: dict[str, _Released] = {}
        self._tokens = itertools.count()
        self._pending = 0
        self._closed = False
        self._lane = actor_host.effect_lane(
            name="mobe-delivery-io",
            execute=self._run,
            complete=self._offer,
            capacity=self._capacity,
            workers=min(4, self._capacity),
            retry_seconds=_RETRY_SECONDS,
        )

    def submit(self, request: DispatchIoRequested) -> bool:
        with self._condition:
            if self._closed or self._pending >= self._capacity:
                return False
            self._waiting.append(request)
            self._pending += 1
            self._release_ready()
            return True

    def holds_submit(self, correlation_id: str) -> bool:
        """Whether a submit request with this correlation is still owned here.

        Ownership spans the queue, the lane and a result the actor has not
        accepted yet.  The caller is the actor, so this only reads.
        """

        return any(request.correlation_id == correlation_id for request in self.held_submits())

    def held_submits(self) -> tuple[DispatchIoRequested, ...]:
        """Every submit request still owned here, whichever generation made it."""

        with self._condition:
            return tuple(
                request
                for request in (
                    *self._waiting,
                    *(released.request for released in self._released.values()),
                )
                if request.completion_kind == "submit"
            )

    def drain(self, timeout: float) -> bool:
        """Refuse new work and wait for the rest; the lane outlives a timeout.

        Closing the lane earlier would refuse requests still waiting for a
        recipient. After a timeout the last settlement stops the lane instead.
        """

        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            self._closed = True
            while self._pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
        return self._lane.close(max(0.0, deadline - time.monotonic()))

    @staticmethod
    def _request_keys(request: DispatchIoRequested) -> frozenset[str]:
        keys = {item.message.recipient for item in request.items}
        if request.alarm is not None:
            keys.add(request.alarm.sender)
        return frozenset(keys or {request.correlation_id})

    def _release_ready(self) -> None:
        """Hand over every request whose recipients are free; the caller holds the lock.

        A request blocked on one recipient keeps its place for all of them.
        """

        taken = set().union(*(item.keys for item in self._released.values()))
        blocked: deque[DispatchIoRequested] = deque()
        for request in self._waiting:
            keys = self._request_keys(request)
            if keys.isdisjoint(taken):
                token = str(next(self._tokens))
                self._released[token] = _Released(request, keys)
                admission = self._lane.submit(EffectRequest(token, request.generation, request))
                assert admission is AdmissionResult.ACCEPTED, admission
            else:
                blocked.append(request)
            taken |= keys
        self._waiting = blocked

    def _run(
        self, request: DispatchIoRequested
    ) -> DispatchIoCompleted | DispatchIoFailed:
        try:
            return self._execute(request)
        except BaseException as exc:
            return DispatchIoFailed(
                correlation_id=request.correlation_id,
                generation=request.generation,
                version=request.version,
                code="DISPATCH_IO_FAILED",
                detail=type(exc).__name__,
                receipt_token=request.receipt_token,
            )

    def _offer(self, event: EffectCompleted) -> AdmissionResult:
        """Settle one result, or leave it with the lane, which calls again."""

        with self._condition:
            released = self._released[event.operation_id]
            first, released.offered = not released.offered, True
        settle = self._settle_completion if first else self._settle_retained
        if not settle(released.request, event.result):
            return AdmissionResult.OVERLOADED
        with self._condition:
            self._lane.acknowledge(event.operation_id, event.generation)
            del self._released[event.operation_id]
            self._pending -= 1
            self._release_ready()
            if self._closed and self._pending == 0:
                self._lane.stop()
            self._condition.notify_all()
        return AdmissionResult.ACCEPTED

    def _execute(self, request: DispatchIoRequested) -> DispatchIoCompleted:
        if request.kind is DispatchIoKind.ALARM:
            alarm = request.alarm
            if alarm is None:
                raise ValueError("alarm dispatch requires an alarm")
            delivered, outcome_kind, notice = self._dispatch_alarm(alarm)
            return DispatchIoCompleted(
                correlation_id=request.correlation_id,
                generation=request.generation,
                version=request.version,
                outcomes=(
                    DispatchOutcome(
                        message_id=alarm.message_id,
                        kind=outcome_kind,
                        recipient_online=bool(delivered),
                        notice=notice,
                        notice_local=outcome_kind is DispatchOutcomeKind.ALARM_LOCAL,
                    ),
                ),
                completed_at_ms=time.time_ns() // 1_000_000,
                receipt_token=request.receipt_token,
            )

        if request.kind is DispatchIoKind.PROGRESS:
            if len(request.items) != 1 or request.items[0].target_node is None:
                raise ValueError("progress dispatch requires one target node")
            item = request.items[0]
            deliver = getattr(self._transport, "deliver_progress", None)
            delivered = callable(deliver) and bool(
                deliver(item.target_node, item.message)
            )
            return DispatchIoCompleted(
                correlation_id=request.correlation_id,
                generation=request.generation,
                version=request.version,
                outcomes=(
                    DispatchOutcome(
                        message_id=item.message.message_id,
                        kind=DispatchOutcomeKind.PROGRESS_DELIVERED,
                        recipient_online=delivered,
                    ),
                ),
                completed_at_ms=time.time_ns() // 1_000_000,
                receipt_token=request.receipt_token,
            )

        if request.kind is DispatchIoKind.NOTICE:
            outcomes = []
            for item in request.items:
                if item.target_node is None:
                    raise ValueError("notice dispatch requires a target node")
                try:
                    delivered = bool(
                        self._transport.deliver_notice(
                            item.target_node,
                            item.message,
                        )
                    )
                except Exception:  # noqa: BLE001 - each notice is best-effort
                    delivered = False
                outcomes.append(
                    DispatchOutcome(
                        message_id=item.message.message_id,
                        kind=DispatchOutcomeKind.NOTICE_DELIVERED,
                        recipient_online=delivered,
                    )
                )
            return DispatchIoCompleted(
                correlation_id=request.correlation_id,
                generation=request.generation,
                version=request.version,
                outcomes=tuple(outcomes),
                completed_at_ms=time.time_ns() // 1_000_000,
                receipt_token=request.receipt_token,
            )

        outcomes = tuple(self._dispatch_item(item) for item in request.items)
        return DispatchIoCompleted(
            correlation_id=request.correlation_id,
            generation=request.generation,
            version=request.version,
            outcomes=outcomes,
            completed_at_ms=time.time_ns() // 1_000_000,
            receipt_token=request.receipt_token,
        )

    def _dispatch_item(self, item: DispatchItem) -> DispatchOutcome:
        message = item.message
        ack_received = getattr(self._transport, "ack_received", None)
        if item.retry and not message.direct_user and callable(ack_received) and ack_received(message):
            return DispatchOutcome(
                message_id=message.message_id,
                kind=DispatchOutcomeKind.DELIVERED,
            )
        online = message.direct_user or self._transport.is_online(message.delivery_target)
        direct_attempted = online
        if online and self._transport.deliver(message):
            return DispatchOutcome(
                message_id=message.message_id,
                kind=DispatchOutcomeKind.DELIVERED,
                recipient_online=True,
                direct_attempted=True,
            )
        if item.custody_retry or message.direct_user or message.reply_device is not None:
            return DispatchOutcome(
                message_id=message.message_id,
                kind=DispatchOutcomeKind.QUEUED,
                recipient_online=online,
                direct_attempted=direct_attempted,
            )
        mailbox = first_custodian(self._transport, message)
        if mailbox is not None:
            return DispatchOutcome(
                message_id=message.message_id,
                kind=DispatchOutcomeKind.CUSTODY,
                recipient_online=online,
                direct_attempted=direct_attempted,
                custody_mailbox=mailbox,
            )
        return DispatchOutcome(
            message_id=message.message_id,
            kind=DispatchOutcomeKind.QUEUED,
            recipient_online=online,
            direct_attempted=direct_attempted,
        )


    def _dispatch_alarm(
        self, alarm: Alarm
    ) -> tuple[bool, DispatchOutcomeKind, InboxMessage | None]:
        delivered = False
        outcome_kind = DispatchOutcomeKind.ALARM_DELIVERED
        notice: InboxMessage | None = None
        if alarm.audience == "human" and self._alarm_human_delivery is not None:
            delivered = self._alarm_human_delivery(
                alarm,
                AlarmEmitter.render(alarm),
            )
        elif alarm.audience == "operator":
            # An operator alarm is local by construction: its sender is this
            # node's own id (a bare node name, not a routable agent URI) and
            # the local operator reads it back via system_notices(node_id).
            # It must NOT be rejected as an unrouteable bare name (2026-09-14
            # defect class A is about user-typed addresses, not the daemon's
            # own operator notice).
            notice = self._alarm_notice(alarm)
            delivered = True
            outcome_kind = DispatchOutcomeKind.ALARM_LOCAL
        elif alarm.audience != "human":
            target_node = self._agent_node(alarm.sender)
            if target_node is None:
                # A recipient that is not an address (a bare name like
                # "hq-adjutant") has no reader: the notices table is keyed by
                # exact URI on every read path, so writing here would record
                # delivery nobody can observe (2026-09-14 defect class A).
                # Fail loud instead -- alarm.failed, no notice row.
                return (
                    False,
                    DispatchOutcomeKind.ALARM_UNROUTABLE,
                    None,
                )
            notice = self._alarm_notice(alarm)
            if target_node == self._node_id:
                delivered = True
                outcome_kind = DispatchOutcomeKind.ALARM_LOCAL
            else:
                delivered = self._transport.deliver_notice(target_node, notice)
        return bool(delivered), outcome_kind, notice

    def _alarm_notice(self, alarm: Alarm) -> InboxMessage:
        notice_id = str(
            uuid5(
                NAMESPACE_URL,
                f"mobe:alarm:{alarm.message_id}:{alarm.reason}:{alarm.sender}",
            )
        )
        payload = json.dumps(
            {
                "message": AlarmEmitter.render(alarm),
                "originalMessageId": alarm.message_id,
                "reason": alarm.reason,
                "systemNotice": True,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
        return InboxMessage(
            message_id=notice_id,
            conversation_id=alarm.conversation_id,
            sender=f"system:mobe:{self._node_id}",
            recipient=alarm.sender,
            payload=payload,
            intent="system",
            lifecycle=DeliveryLifecycle.ONLINE_ONLY,
            idempotency_key=message_limits.bounded_key(f"alarm:{alarm.message_id}", alarm.reason),
            created_at_ms=time.time_ns() // 1_000_000,
        )

    @staticmethod
    def _agent_node(sender: str) -> str | None:
        from mobe.kernel import parse_agent_uri

        parsed = parse_agent_uri(sender)
        return parsed[1] if parsed is not None else None

    def _settle_completion(
        self,
        request: DispatchIoRequested,
        completion: DispatchIoCompleted | DispatchIoFailed,
    ) -> bool:
        deadline = time.monotonic() + self._completion_deadline
        attempt = 0
        while True:
            try:
                admission = self._completion_sink(request, completion)
            except Exception:
                admission = AdmissionResult.CLOSED
            if admission is AdmissionResult.ACCEPTED:
                return True
            if admission is AdmissionResult.CLOSED:
                return self._handoff_sink(request, completion, "state-actor-closed")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return self._handoff_sink(
                    request,
                    completion,
                    COMPLETION_DEADLINE_REASON,
                )
            delay = self._completion_backoff[
                min(attempt, len(self._completion_backoff) - 1)
            ]
            attempt += 1
            time.sleep(min(delay, remaining))

    def _settle_retained(
        self,
        request: DispatchIoRequested,
        completion: DispatchIoCompleted | DispatchIoFailed,
    ) -> bool:
        """Offer a refused result again; only a drain also retries its handoff."""

        try:
            admission = self._completion_sink(request, completion)
        except Exception:
            admission = AdmissionResult.CLOSED
        if admission is AdmissionResult.ACCEPTED:
            return True
        with self._condition:
            closed = self._closed
        return closed and self._handoff_sink(
            request, completion, "drain-handoff-recheck"
        )
