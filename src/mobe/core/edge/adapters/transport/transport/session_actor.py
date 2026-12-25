"""Typed transport lifetime authority above the native Zenoh adapter.

The native adapter keeps #891's lock/RX emergency mechanics. This owner fences
its generations, orders registration/rebuild/close against accepted operations,
and keeps native calls off its mailbox. Caller deadlines never cancel custody.
Once the mailbox accepts a registration, the authority settles its reservation.
An exception from mailbox admission is not proof of refusal.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

from mobe.core.runtime.ports import ActorHostCustody, ActorHostRegistryPort
from mobe.core.runtime.ports import TransportSample
from mobe.kernel import ActorSpec, AdmissionResult
from mobe.kernel import EffectCompleted, EffectRequest

if TYPE_CHECKING:
    from mobe.kernel import ActorHost, GenerationScheduler
from mobe.core.edge.adapters.transport.transport.session_recovery import (
    CallbackObserved,
    SessionRecoveryMixin,
    Settle,
)


@dataclass(frozen=True, slots=True)
class Publish:
    key: str
    payload: bytes
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class Query:
    key: str
    payload: bytes | None
    timeout: float
    all_replies: bool
    liveliness: bool = False
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class Declare:
    token: str
    kind: str
    key: str
    history: bool = True


@dataclass(frozen=True, slots=True)
class Retire:
    token: str


@dataclass(frozen=True, slots=True)
class Reconfigure:
    endpoints: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ChangeRebuildHook:
    token: str
    add: bool
    complete: bool = False


@dataclass(frozen=True, slots=True)
class RefreshCallbacks:
    pass


@dataclass(frozen=True, slots=True)
class RecoverCallbacks:
    pass


@dataclass(frozen=True, slots=True)
class CloseSession:
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class SessionCommand:
    operation_id: str
    payload: (
        Publish
        | Query
        | Declare
        | Retire
        | Reconfigure
        | ChangeRebuildHook
        | CloseSession
        | RefreshCallbacks
        | Settle
    )


@dataclass(frozen=True, slots=True)
class SessionEffect:
    command: SessionCommand
    generation: int
    declarations: tuple[Declare, ...] = ()
    hooks: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class QueryResult:
    samples: tuple[TransportSample, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SessionProjection:
    generation: int
    pending: int
    registrations: int
    rejected: int
    stale_callbacks: int
    closed: bool
    callbacks_complete: bool = True


@dataclass
class _Reply:
    category: str
    ready: threading.Event = field(default_factory=threading.Event)
    result: object = None
    error: BaseException | None = None


class _RegistrationPort:
    def __init__(self, owner, token):
        self._owner = owner
        self._token = token

    def close(self):
        self._owner._call(Retire(self._token))


@dataclass(frozen=True, slots=True)
class _CallbackWork:
    token: str
    observed: CallbackObserved


@dataclass(slots=True)
class _CallbackSlot:
    queued: deque[EffectRequest[_CallbackWork]] = field(default_factory=deque)
    current: str | None = None
    outstanding: int = 0
    accepting: bool = True


@dataclass(frozen=True, slots=True)
class CallbackPoolSnapshot:
    registrations: int
    outstanding: int
    retired: int
    workers: int
    closing: bool


class _CallbackPool:
    """Finite registration cells over four workers, with FIFO per token.

    Native RX only copies a sample and reserves a bounded credit. Exactly one
    work item per token may enter the effect lane; the remaining accepted
    items keep their EffectLane reservations until their predecessor settles.
    """

    def __init__(
        self,
        invoke: Callable[[str, CallbackObserved], None],
        invalidate: Callable[[str, int], None],
        *,
        registrations: int,
        outstanding: int,
        per_token: int,
        workers: int,
        actor_host=None, actor_host_fallback=None,
    ) -> None:
        self._invoke = invoke
        self._invalidate = invalidate
        self._registration_capacity = registrations
        self._outstanding_capacity = outstanding
        self._per_token_capacity = per_token
        self._workers = workers
        self._guard = threading.Condition()
        self._slots: dict[str, _CallbackSlot] = {}
        self._heads: dict[str, str] = {}
        self._outstanding = 0
        self._closing = False
        # Every accepted item owns a reservation, including a queued item.
        # The lane capacity therefore covers all coordinator credits, and a
        # token's next head cannot be refused after its predecessor ACK.
        self._hosts = ActorHostCustody(actor_host, owner="transport", fallback=actor_host_fallback)
        self._lane = self._hosts.host.effect_lane(
            name="transport-callback",
            execute=self._execute,
            complete=self._complete,
            capacity=outstanding,
            workers=workers,
        )

    def register(self, token: str) -> AdmissionResult:
        with self._guard:
            if self._closing:
                return AdmissionResult.CLOSED
            if len(self._slots) >= self._registration_capacity:
                return AdmissionResult.OVERLOADED
            if token in self._slots:
                return AdmissionResult.ACCEPTED
            self._slots[token] = _CallbackSlot()
            return AdmissionResult.ACCEPTED

    def admit(self, token: str, observed: CallbackObserved) -> AdmissionResult:
        request = EffectRequest(
            uuid4().hex, observed.generation, _CallbackWork(token, observed)
        )
        with self._guard:
            slot = self._slots.get(token)
            if self._closing or slot is None or not slot.accepting:
                return AdmissionResult.CLOSED
            if (
                self._outstanding >= self._outstanding_capacity
                or slot.outstanding >= self._per_token_capacity
            ):
                return AdmissionResult.OVERLOADED
            reserved = self._lane.reserve(request.operation_id, request.generation)
            if reserved is not AdmissionResult.ACCEPTED:
                return reserved
            if slot.current is None:
                submitted = self._lane.submit_reserved(request)
                if submitted is not AdmissionResult.ACCEPTED:
                    self._lane.cancel_reservation(
                        request.operation_id, request.generation
                    )
                    return submitted
                slot.current = request.operation_id
                self._heads[request.operation_id] = token
            else:
                slot.queued.append(request)
            slot.outstanding += 1
            self._outstanding += 1
            return AdmissionResult.ACCEPTED

    def _execute(self, work: _CallbackWork) -> None:
        self._invoke(work.token, work.observed)

    def _complete(self, event: EffectCompleted[None]) -> AdmissionResult:
        failed: tuple[str, int] | None = None
        with self._guard:
            token = self._heads.get(event.operation_id)
            if token is None:
                # A duplicate completion can only be an EffectLane retry after
                # the exact ACK has already settled; never run the handler twice.
                return AdmissionResult.ACCEPTED
            slot = self._slots[token]
            if slot.current != event.operation_id:
                raise RuntimeError("callback completion lost token ordering")
            if slot.queued:
                next_request = slot.queued[0]
                submitted = self._lane.submit_reserved(next_request)
                if submitted is not AdmissionResult.ACCEPTED:
                    # No ACK: the lane retries this exact completion. All
                    # queued reservations remain owned in the meantime.
                    raise RuntimeError("accepted callback head was not submitted")
            if not self._lane.acknowledge(event.operation_id, event.generation):
                raise RuntimeError("accepted callback completion was not acknowledged")
            self._heads.pop(event.operation_id)
            if slot.queued:
                slot.queued.popleft()
                slot.current = next_request.operation_id
                self._heads[next_request.operation_id] = token
            else:
                slot.current = None
            slot.outstanding -= 1
            self._outstanding -= 1
            if not slot.accepting and slot.outstanding == 0:
                self._slots.pop(token)
            self._guard.notify_all()
            if event.error is not None:
                failed = (token, event.generation)
        if failed is not None:
            self._invalidate(*failed)
        return AdmissionResult.ACCEPTED

    def retire(self, token: str) -> None:
        with self._guard:
            slot = self._slots.get(token)
            if slot is None:
                return
            slot.accepting = False
            if slot.outstanding == 0:
                self._slots.pop(token)
            self._guard.notify_all()

    def close_admission(self) -> None:
        with self._guard:
            self._closing = True

    def drain(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._guard:
            self._closing = True
            while self._outstanding:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._guard.wait(remaining)
            return True

    def close(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        if not self.drain(max(0.0, deadline - time.monotonic())):
            return False
        with self._guard:
            # Native close has completed before this path in the composed
            # owner. No accepted callback remains, so release every metadata
            # cell as well as the four workers.
            self._slots.clear()
        closed = self._lane.close(max(0.0, deadline - time.monotonic()))
        self._hosts.shutdown(max(0.0, deadline - time.monotonic()))
        return closed

    def snapshot(self) -> CallbackPoolSnapshot:
        with self._guard:
            return CallbackPoolSnapshot(
                len(self._slots), self._outstanding,
                sum(not slot.accepting for slot in self._slots.values()),
                self._workers, self._closing,
            )


DEFAULT_DECLARATION_CAPACITY = 1024
# Production E2E-021 owns 320 route Inbox subscribers plus roughly 15 startup
# observers. Cells are finite metadata; four workers handle their callbacks.
DEFAULT_CALLBACK_REGISTRATION_CAPACITY = 512
DEFAULT_CALLBACK_OUTSTANDING_CAPACITY = 1024
DEFAULT_CALLBACK_WORKERS = 4
# A cold liveliness subscription replays a route-sized history burst. Its
# default share covers the 320-route replay required by E2E-021.
# Keep half the existing total credit pool available to other registrations.
DEFAULT_CALLBACK_PER_TOKEN_CAPACITY = 512


class TransportSessionAuthority(SessionRecoveryMixin):
    _recovery_notice, _refresh_payloads = RecoverCallbacks, (Reconfigure, RefreshCallbacks)

    def __init__(
        self, session, *, capacity=256, timeout=65.0,
        callback_capacity=DEFAULT_CALLBACK_PER_TOKEN_CAPACITY,
        declaration_capacity=DEFAULT_DECLARATION_CAPACITY,
        callback_registration_capacity=DEFAULT_CALLBACK_REGISTRATION_CAPACITY,
        callback_outstanding_capacity=DEFAULT_CALLBACK_OUTSTANDING_CAPACITY,
        callback_workers=DEFAULT_CALLBACK_WORKERS,
        scheduler: GenerationScheduler | None = None,
        scheduler_factory: Callable[[], GenerationScheduler] | None = None,
        actor_host: ActorHost | None = None,
        actor_host_fallback: Callable[[], ActorHostRegistryPort] | None = None,
    ):
        if min(
            capacity, callback_capacity, declaration_capacity,
            callback_registration_capacity, callback_outstanding_capacity, callback_workers,
        ) < 1:
            raise ValueError("transport capacities must be positive")
        self._native = session
        self._native_accepts_generation = self._supports_generation(session)
        self._native_accepts_deadline = self._supports_deadline(session)
        self._config = session.config
        self._capacity = capacity
        self._callback_capacity = callback_capacity
        # A production route owns a liveliness token and an Inbox subscriber.
        # E2E-021's 320 routes consume 640 declaration cells and 320 callback
        # registration cells, plus startup registrations. Callback execution
        # stays on a fixed worker pool, independent of registration count.
        self._declaration_capacity = declaration_capacity
        self._callback_registration_capacity = callback_registration_capacity
        self._callback_outstanding_capacity = callback_outstanding_capacity
        self._callback_workers = callback_workers
        self._timeout = timeout
        self._guard = threading.Lock()
        self._close_guard = threading.Lock()
        self._registration_count = 0
        self._pending: dict[str, _Reply] = {}
        self._errors = {}
        self._callbacks = {}  # opaque fixed dependencies, not command values
        self._native_registrations = {}  # exclusive control-I/O ownership
        self._declarations: dict[str, Declare] = {}  # mailbox-owned intent
        self._hooks = set()
        self._completion_hooks = set()
        self._deferred = deque()
        self._active = {}
        self._barrier = self._exclusive = False
        self._accepted_before = {}
        self._generation = 1
        self._closing = False
        self._closed = False
        self._close_command = None
        self._rejected = self._stale = 0
        self._callbacks_complete = True
        self._generation_rejected = False
        self._native_overflow_seen = 0
        self._init_recovery_state()
        if scheduler is not None:
            self._recovery_scheduler = scheduler
            self._owns_scheduler = False
        elif scheduler_factory is not None:
            self._recovery_scheduler = scheduler_factory()
            self._owns_scheduler = True
        else:
            raise ValueError("TransportSessionAuthority requires a scheduler or scheduler_factory")
        self._hosts = ActorHostCustody(actor_host, owner="transport", fallback=actor_host_fallback)
        host = self._hosts.host
        handle = None
        data = control = send = callback_pool = None
        self._pending_by_category: dict[str, int] = dict.fromkeys(("send", "query", "control", "close"), 0)
        try:
            handle = host.spawn(
                ActorSpec(
                    name="transport-session",
                    handler_factory=lambda: self._receive,
                    mailbox_capacity=3 * capacity + 2,
                )
            )
            self._cell = handle
            data = host.effect_lane(
                name="transport-data",
                execute=self._execute,
                complete=lambda event: self._cell.tell(event),
                capacity=capacity,
                workers=4,
            )
            self._data = data
            control = host.effect_lane(
                name="transport-lifetime",
                execute=self._execute,
                complete=lambda event: self._cell.tell(event),
                capacity=1,
            )
            self._control = control
            send = host.effect_lane(
                name="transport-send", execute=self._execute,
                complete=lambda event: self._cell.tell(event), capacity=capacity, workers=4,
            )
            self._send = send
            callback_pool = _CallbackPool(
                self._invoke_callback, self._invalidate_callback,
                registrations=callback_registration_capacity,
                outstanding=callback_outstanding_capacity,
                per_token=callback_capacity,
                workers=callback_workers,
                actor_host=host,
            )
            self._callback_pool = callback_pool
            self._install_native_rebuild_hook()
        except BaseException as error:
            # No constructor result exists for the application to close.
            # Effect lanes are still idle, so settle them before the actor.
            for resource, close in (
                ("native rebuild hook", self._unhook_native_rebuild),
                ("callback pool", None if callback_pool is None else lambda: callback_pool.close(5.0)),
                ("send lane", None if send is None else send.close),
                ("control lane", None if control is None else control.close),
                ("data lane", None if data is None else data.close),
                (
                    "transport actor",
                    None if handle is None else lambda: handle.drain(5.0).complete,
                ),
                ("actor host", lambda: self._hosts.shutdown(5.0)),
                (
                    "recovery scheduler",
                    None if not self._owns_scheduler else lambda: self._recovery_scheduler.shutdown(5.0),
                ),
            ):
                if close is None:
                    continue
                try:
                    if close() is False:
                        error.add_note(
                            f"{resource} did not drain during construction rollback"
                        )
                except BaseException as cleanup_error:
                    error.add_note(
                        f"{resource} rollback raised {type(cleanup_error).__name__}: {cleanup_error}"
                    )
            raise

    @property
    def config(self):
        with self._guard:
            return self._config

    def projection(self):
        read_overflow = getattr(self._native, "callback_overflow_count", None)
        native_overflow = read_overflow() if read_overflow is not None else 0
        with self._guard:
            changed = native_overflow != self._native_overflow_seen
            if changed:
                self._callbacks_complete = False
                self._generation_rejected = True
                self._rejected += max(0, native_overflow - self._native_overflow_seen)
                self._native_overflow_seen = native_overflow
            projection = SessionProjection(
                self._generation,
                len(self._pending),
                self._registration_count,
                self._rejected,
                self._stale,
                self._closed,
                self._callbacks_complete,
            )
        if changed:
            self._schedule_recovery()
        return projection

    def _reserve_registration(self, payload, callback):
        declaring = isinstance(payload, Declare)
        if not (declaring or isinstance(payload, ChangeRebuildHook) and payload.add):
            return
        if declaring and self._closing:
            raise RuntimeError("transport authority closed")
        retired = self._callback_pool.snapshot().retired
        if self._closing or len(self._callbacks) + retired >= self._declaration_capacity:
            self._rejected += 1
            if declaring:
                raise RuntimeError("transport declaration capacity exhausted")
            raise RuntimeError("transport hook capacity exhausted or closed")
        if declaring and payload.kind in {"subscribe", "liveliness"}:
            if self._callback_pool.register(payload.token) is not AdmissionResult.ACCEPTED:
                self._rejected += 1
                raise RuntimeError("transport callback registration capacity exhausted")
        self._callbacks[payload.token] = callback

    def _discard_failed_registration(self, payload):
        if isinstance(payload, Declare):
            self._callbacks.pop(payload.token, None)
            self._callback_pool.retire(payload.token)
        elif isinstance(payload, ChangeRebuildHook) and payload.add:
            self._callbacks.pop(payload.token, None)

    def _category(self, payload):
        if isinstance(payload, Query):
            return "query"
        if isinstance(payload, Publish):
            return "send"
        return "close" if isinstance(payload, CloseSession) else "control"

    def _lane(self, category):
        if category == "query":
            return self._data
        return self._send if category == "send" else self._control

    def _reserve_reply(self, operation_id, reply):
        self._pending[operation_id] = reply
        self._pending_by_category[reply.category] += 1

    def _settle_reply(self, command, result=None, error=None):
        reply = self._pending.pop(command.operation_id)
        self._pending_by_category[reply.category] -= 1
        if error is not None:
            self._discard_failed_registration(command.payload)
        reply.result, reply.error = result, error
        reply.ready.set()

    def _admit(self, command, *, close_retry=False, callback=None):
        category = self._category(command.payload)
        reply = _Reply(category)
        limit = 1 if category == "close" else self._capacity
        deadline = command.payload.deadline if isinstance(command.payload, Publish) else None
        with self._guard:
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("transport put expired before admission")
            self._reserve_registration(command.payload, callback)
            if (self._closing and not close_retry) or self._pending_by_category[category] >= limit:
                self._discard_failed_registration(command.payload)
                self._rejected += 1
                raise RuntimeError("transport authority closed or overloaded")
            self._reserve_reply(command.operation_id, reply)
            result = self._cell.tell(command)
            if result is not AdmissionResult.ACCEPTED:
                error = RuntimeError(f"transport admission {result.value}")
                self._settle_reply(command, error=error)
                self._rejected += 1
                raise error
            if isinstance(command.payload, CloseSession):
                self._closing = True
                self._close_command = (command, reply)
        return reply

    def _wait(self, command, reply, timeout, *, deadline=None):
        if reply.ready.wait(timeout):
            if reply.error is not None:
                raise reply.error
            if deadline is None or time.monotonic() < deadline:
                return reply.result
        if deadline is not None:
            raise TimeoutError(
                f"transport put {command.operation_id} timed out; outcome unknown, "
                "a put already in native execution may still be sent"
            )
        raise TimeoutError(f"transport operation {command.operation_id} remains accepted")

    def _call(self, payload, wait=None):
        command = SessionCommand(uuid4().hex, payload)
        return self._wait(command, self._admit(command), wait or self._timeout)

    def _receive(self, event):
        if isinstance(event, SessionCommand):
            if isinstance(event.payload, Reconfigure):
                self._accepted_before[event.operation_id] = self._accepted_traffic()
            self._deferred.append(event)
        elif isinstance(event, RecoverCallbacks):
            self._handle_recovery_notice()
        elif isinstance(event, EffectCompleted):
            command = self._active.get(event.operation_id)
            if command is None:
                return
            lane = self._lane(self._category(command.payload))
            if not lane.acknowledge(event.operation_id, event.generation):
                return
            self._active.pop(event.operation_id)
            if lane is self._control:
                self._barrier = self._exclusive = False
            if isinstance(command.payload, Settle):
                self._pump()
                return
            try:
                self._apply_completion(command.payload, event)
                with self._guard:
                    self._config = self._native.config
            finally:
                with self._guard:
                    self._registration_count = len(self._declarations)
                    error = self._errors.pop(event.operation_id, None)
                    if event.error is not None and error is None:
                        error = RuntimeError(event.error)
                    self._settle_reply(command, event.result, error)
                self._pump()
            return
        else:
            raise TypeError("unsupported transport command")
        self._pump()

    def _apply_completion(self, payload, event):
        completion_hooks: tuple[str, ...] = ()
        if isinstance(payload, Reconfigure) and self._generation == event.generation:
            completion_hooks = self._on_reconfigure_refused()
        elif isinstance(payload, (Reconfigure, RefreshCallbacks)):
            completion_hooks = self._on_refresh_settled(event.error)
        if event.error is None:
            if isinstance(payload, Declare):
                self._declarations[payload.token] = payload
            elif isinstance(payload, Retire):
                self._declarations.pop(payload.token, None)
            elif isinstance(payload, ChangeRebuildHook):
                hooks = self._completion_hooks if payload.complete else self._hooks
                if payload.add:
                    hooks.add(payload.token)
                else:
                    hooks.discard(payload.token)
            elif isinstance(payload, CloseSession):
                with self._guard:
                    self._closed = True
        for token in completion_hooks:
            callback = self._current_callback(token, self._generation)
            if callback is None:
                continue
            try:
                callback()
            except Exception:
                with self._guard:
                    self._rejected += 1

    def _pump(self):
        """Start all traffic at once and control commands one by one, in order.

        Only a refresh and a close fence later traffic and wait for all of it.
        A reconfigure first waits, as a control step of its own, for the
        traffic accepted before it.
        """

        if not self._deferred and not self._active and not self._barrier:
            with self._guard:
                if (
                    not self._closing
                    and not self._callbacks_complete
                    and self._refresh_due()
                    and self._pending_by_category["control"] < self._capacity
                ):
                    command = SessionCommand(uuid4().hex, RefreshCallbacks())
                    self._reserve_reply(command.operation_id, _Reply("control"))
                    self._deferred.append(command)
        waiting = deque()
        fenced = self._exclusive
        try:
            while self._deferred:
                command = self._deferred.popleft()
                payload = command.payload
                control = self._lane(self._category(payload)) is self._control
                exclusive = isinstance(payload, (RefreshCallbacks, CloseSession))
                if fenced or control and (self._barrier or waiting) or exclusive and self._active:
                    waiting.append(command)
                    fenced = fenced or exclusive
                    continue
                if isinstance(payload, Reconfigure):
                    accepted = self._accepted_before.pop(command.operation_id, ())
                    if any(not ready.is_set() for ready in accepted):
                        waiting.append(command)
                        command = SessionCommand(uuid4().hex, Settle(accepted))
                admitted = self._start(command)
                if admitted is AdmissionResult.ACCEPTED:
                    self._barrier = self._barrier or control
                    self._exclusive = fenced = fenced or exclusive
                else:
                    refused = waiting.pop() if isinstance(command.payload, Settle) else command
                    self._refuse(refused, admitted.value)
        finally:
            waiting.extend(self._deferred)
            self._deferred = waiting

    def _start(self, command):
        if isinstance(command.payload, (RefreshCallbacks, CloseSession)):
            self._advance_generation()
        with self._guard:
            generation = self._generation
        effect = SessionEffect(
            command,
            generation,
            tuple(self._declarations.values()),
            tuple(self._hooks),
        )
        lane = self._lane(self._category(command.payload))
        admitted = lane.submit(EffectRequest(command.operation_id, effect.generation, effect))
        if admitted is AdmissionResult.ACCEPTED:
            self._active[command.operation_id] = command
        return admitted

    def _refuse(self, command, reason):
        with self._guard:
            self._settle_reply(command, error=RuntimeError(f"transport effect {reason}"))
            self._rejected += 1

    def _current_callback(self, token, generation):
        with self._guard:
            if self._closed or generation != self._generation:
                self._stale += 1
                return None
            return self._callbacks.get(token)

    def _invoke_callback(self, token, event):
        callback = self._current_callback(token, event.generation)
        if callback is not None:
            try:
                callback(event.sample)
            except BaseException:
                # User/domain callback failures are concrete I/O-adapter
                # failures, not actor-runtime failures. Keep the worker
                # available so already-accepted later samples still settle,
                # invalidate its projection, and recover history under the
                # transport generation fence.
                self._invalidate_callback(token, event.generation)

    def _invalidate_callback(self, token, generation):
        with self._guard:
            if (
                self._closed
                or generation != self._generation
                or token not in self._callbacks
            ):
                return
            self._rejected += 1
            self._callbacks_complete = False
            self._generation_rejected = True
        self._schedule_recovery()

    def _execute(self, effect):
        try:
            return self._operate(effect)
        except BaseException as error:
            with self._guard:
                self._errors[effect.command.operation_id] = error
            # EffectLane receipts carry only immutable failure codes.
            raise RuntimeError(type(error).__name__) from None

    def _operate(self, effect):
        payload = effect.command.payload
        if isinstance(payload, (Publish, Query)):
            return self._operate_traffic(effect.command.operation_id, payload)
        elif isinstance(payload, Settle):
            payload.run()
        elif isinstance(payload, Declare):
            self._native_registrations[payload.token] = self._declare_native(
                payload, effect.generation
            )
        elif isinstance(payload, Retire):
            registration = self._native_registrations.get(payload.token)
            if registration is not None:
                registration.close()
                self._native_registrations.pop(payload.token)
            with self._guard:
                self._callbacks.pop(payload.token, None)
            self._callback_pool.retire(payload.token)
        elif isinstance(payload, ChangeRebuildHook):
            if not payload.add:
                with self._guard:
                    self._callbacks.pop(payload.token, None)
        elif isinstance(payload, Reconfigure):
            self._reconfigure(effect)
        elif isinstance(payload, RefreshCallbacks):
            self._install_callbacks(effect, None)
        elif isinstance(payload, CloseSession):
            remaining = (
                None
                if payload.deadline is None
                else max(0.0, payload.deadline - time.monotonic())
            )
            self._close_native(self._native, remaining)
        else:
            raise TypeError("unsupported transport effect")

    def _operate_traffic(self, operation_id, payload):
        deadline = payload.deadline
        remaining = None if deadline is None else lambda: deadline - time.monotonic()
        if isinstance(payload, Publish):
            bounded = {} if deadline is None else {"deadline": deadline}
            self._run_in_session(
                operation_id, lambda: self._native.put(payload.key, payload.payload, **bounded), remaining,
            )
            return None
        result, overlapped = self._run_in_session(
            operation_id, lambda: self._query_native(payload), remaining,
        )
        if overlapped and (payload.all_replies or not result.samples):
            raise TimeoutError("transport session was being replaced during the query; answers may be missing")
        return result

    def _query_native(self, payload):
        if payload.liveliness:
            remaining = (
                payload.timeout if payload.deadline is None
                else payload.deadline - time.monotonic()
            )
            if remaining <= 0:
                raise TimeoutError("liveliness query expired before native execution")
            return QueryResult(tuple(self._native.get_liveliness(payload.key, timeout=remaining)), ())
        errors: list[str] = []
        kwargs = dict(timeout=payload.timeout, errors=errors, all_replies=payload.all_replies)
        samples = (
            self._native.get(payload.key, **kwargs)
            if payload.payload is None
            else self._native.query(payload.key, payload.payload, **kwargs)
        )
        return QueryResult(tuple(samples), tuple(errors))

    def put(self, key: str, payload: bytes, *, timeout: float | None = None) -> None:
        if timeout is None:
            self._call(Publish(str(key), bytes(payload)))
            return
        timeout = min(timeout, self._timeout)
        if not timeout > 0:
            raise TimeoutError("transport put budget expired before admission")
        deadline = time.monotonic() + timeout
        command = SessionCommand(uuid4().hex, Publish(str(key), bytes(payload), deadline))
        reply = self._admit(command)
        self._wait(command, reply, max(0.0, deadline - time.monotonic()), deadline=deadline)

    def get(self, key_expr, *, timeout=3.0, errors=None, all_replies=False):
        return self._query(Query(str(key_expr), None, timeout, all_replies), errors)

    def query(self, key_expr, payload, *, timeout=3.0, errors=None, all_replies=False):
        if not isinstance(payload, bytes):
            raise TypeError("payload must be bytes")
        return self._query(Query(str(key_expr), payload, timeout, all_replies), errors)

    def _query(self, command, errors):
        result = self._call(command, max(self._timeout, command.timeout + 5.0))
        if errors is not None:
            errors.extend(result.errors)
        return list(result.samples)

    def get_liveliness(self, key_expr, *, timeout=1.0):
        timeout = min(timeout, self._timeout)
        if timeout <= 0:
            raise TimeoutError("liveliness query budget expired")
        deadline = time.monotonic() + timeout
        command = SessionCommand(uuid4().hex, Query(
            str(key_expr), None, timeout, False, True, deadline,
        ))
        reply = self._admit(command)
        # Caller timeout does not abandon transport custody. The ordinary
        # query owner will settle it; a queued expired request performs no I/O.
        result = self._wait(command, reply, max(0.0, deadline - time.monotonic()))
        return list(result.samples)

    def callback_pool_snapshot(self) -> CallbackPoolSnapshot:
        return self._callback_pool.snapshot()

    def _declare(self, kind, key, callback=None, history=True):
        token = uuid4().hex
        declaration = Declare(token, kind, str(key), history)
        command = SessionCommand(uuid4().hex, declaration)
        reply = self._admit(command, callback=callback)
        self._wait(command, reply, self._timeout)
        return _RegistrationPort(self, token)

    def subscribe(self, key_expr, callback):
        return self._declare("subscribe", key_expr, callback)

    def observe_liveliness(self, key_expr, callback, *, history=True):
        return self._declare("liveliness", key_expr, callback, history)

    def declare_queryable(self, key_expr, handler):
        return self._declare("queryable", key_expr, handler)

    def declare_query_handler(self, key_expr, handler):
        return self._declare("query_handler", key_expr, handler)

    def declare_liveliness(self, key):
        return self._declare("token", key)

    def _register_rebuild_hook(self, hook, *, complete):
        token = uuid4().hex
        change = ChangeRebuildHook(token, True, complete)
        command = SessionCommand(uuid4().hex, change)
        reply = self._admit(command, callback=hook)
        self._wait(command, reply, self._timeout)
        return lambda: self._call(ChangeRebuildHook(token, False, complete))

    def on_rebuild(self, hook):
        return self._register_rebuild_hook(hook, complete=False)

    def on_rebuild_complete(self, hook):
        """Run one nonblocking hook after successful callback replay settles."""

        return self._register_rebuild_hook(hook, complete=True)

    def reconfigure_connect(self, endpoints):
        return self._call(Reconfigure(tuple(endpoints)))

    def lock_holder(self):
        read = getattr(self._native, "lock_holder", None)
        return read() if read is not None else None

    def close(self, timeout=5.0):
        deadline = time.monotonic() + max(0.0, timeout)
        with self._close_guard:
            # Fence native RX at the caller edge. Keep the control actor and
            # both native-I/O lanes live while already-admitted callbacks finish:
            # a callback may be awaiting an I/O command admitted before close.
            with self._guard:
                self._closing = True
            self._cancel_recovery()
            self._callback_pool.close_admission()
            if not self._callback_pool.drain(
                max(0.0, deadline - time.monotonic())
            ):
                raise TimeoutError("transport callbacks still draining")
            with self._guard:
                existing = self._close_command
            failed_close = (
                existing is not None
                and existing[1].ready.is_set()
                and existing[1].error is not None
            )
            if existing is None or failed_close:
                command = SessionCommand(
                    uuid4().hex, CloseSession(deadline=deadline)
                )
                # Failed native close retains resource custody and can retry;
                # an in-flight close keeps its original completion cell.
                reply = self._admit(command, close_retry=True)
            else:
                command, reply = existing
        if self._owns_scheduler:
            self._recovery_scheduler.shutdown(max(0.0, deadline - time.monotonic()))
        self._wait(command, reply, max(0.0, deadline - time.monotonic()))
        if not self._callback_pool.close(max(0.0, deadline - time.monotonic())):
            raise TimeoutError("transport callback workers still draining")
        for lane in (self._data, self._send, self._control):
            if not lane.close(max(0.0, deadline - time.monotonic())):
                raise TimeoutError("transport accepted effects still draining")
        if not self._cell.drain(max(0.0, deadline - time.monotonic())).complete:
            raise TimeoutError("transport authority still draining")
        if not self._hosts.shutdown(max(0.0, deadline - time.monotonic())):
            raise TimeoutError("transport actor host still draining")
