"""Small recovery helpers shared by the transport session actor.

Kept out of ``session_actor.py`` so that module stays under the structural
line gate; holds pure helpers plus ``SessionRecoveryMixin`` for capped
callback-refresh backoff (1, 2, 4, 5, 5 ... s), native reopen wake-up via
``on_rebuild`` (delay-0 timer without taking ``_guard`` or calling native),
single-notice mailbox coalescing via ``_recovery_queued`` (with timer re-arm
when a full mailbox refuses ``tell``), and close-time cancellation.

``SessionRecoveryMixin`` also carries the generation-aware declaration and
close calls to the native transport. S6 removes the signature-based
compatibility shim (``_supports_generation`` / ``_supports_deadline``) and
the defaults in ``transport_info``, ``set_endpoint_peers``,
``link_diagnostic_counters`` and ``session_health`` together after updating
the minimal test doubles that need them. The capability check runs once at
construction without requiring ``close``; teardown still requires it.

Retire or close can fence the callback pool after the first generation check.
A late native invocation refused in that window never transferred custody and
needs no replay.

A reconfigure (#2144, docs/design/transport-control-barrier-2026-12-22.md)
runs beside sends and queries until it seals the session. ``SessionSeal``
registers each of them as running under the lock that also closes the seal, so
none can use a session that is being replaced and report success: what still
runs when the seal wait ends is cut and gets ``TimeoutError``, whatever its
native call returns later. A cut operation is never repeated here, because its
effect on the other side is unknown. Queries that overlap the paused local
handlers may miss local answers and time out when that could go unnoticed.
Everything here waits on lane threads, never in an actor turn. The deadline of
an operation is read through a callable from the caller, which owns its clock.
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import zenoh

from mobe.core.runtime.ports import TransportSample
from mobe.kernel import AdmissionResult, capped_exponential

if TYPE_CHECKING:
    from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig

logger = logging.getLogger(__name__)

_FALLBACK_REOPEN_LOCK = threading.Lock()
_RECOVERY_TIMER_KEY = "callback-history"
_REOPEN_TIMER_KEY = "callback-history-reopen"
ACCEPTED_TRAFFIC_WAIT_SECONDS = 5.0
SEAL_SECONDS = 1.0
_SEAL_RECHECK_SECONDS = 1.0
_BARRIER_METHODS = ("validate_endpoints", "drain_queries", "resume_queries")


def session_closed(error: BaseException) -> bool:
    text = str(error).lower()
    return "session closed" in text or "session is closed" in text


def rebuild_failure(
    requested: BaseException | None,
    fallback: BaseException | None,
    close: BaseException | None,
) -> RuntimeError:
    """Compose every cause of a failed rebuild into one redial diagnostic.

    ``zenoh.forwarding.redial_failed`` logs only ``str(error)``, so the
    requested-config failure -- the reason the redial did not take effect --
    must be in the message, not only in a ``__cause__`` nobody prints.  The
    close failure comes last: it explains the interruption but never why the
    new dial set could not open.
    """

    causes = (
        ("requested open", requested),
        ("fallback open", fallback),
        ("old close", close),
    )
    described = [
        f"{label}: {type(error).__name__}: {error}"
        for label, error in causes
        if error is not None
    ]
    if not described:
        described = ["no session could be opened"]
    error = RuntimeError(
        "session rebuild failed (" + "; ".join(described) + ")"
    )
    for label, cause in causes:
        if cause is not None:
            error.add_note(f"{label} failed: {type(cause).__name__}: {cause}")
    return error


def reopen_native_once(native, *, failed=None, deadline: float | None = None) -> bool:
    """Reopen the native session at its current connect set, once.

    ``failed`` is the session object that raised ``session closed``.  Under
    the native's reopen lock, if the current session is no longer that one,
    another caller already reopened: return True and let the caller retry on
    the new session.  This compare-and-swap prevents N concurrent publishers
    from closing each other's fresh sessions in a reopen storm.
    """

    # Lock order: _reopen_lock -> self._lock; never the reverse.  The open
    # itself (inside reconfigure_connect) runs with self._lock released.
    lock = getattr(native, "_reopen_lock", None) or _FALLBACK_REOPEN_LOCK
    with lock:
        if failed is not None and getattr(native, "_session", None) is not failed:
            return True
        config = getattr(native, "config", None)
        connect = tuple(getattr(config, "connect", ()) or ())
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("transport put expired before native reopen; outcome unknown")
        try:
            native.reconfigure_connect(connect)
        except BaseException:  # noqa: BLE001 - the caller owns the retry policy
            return False
    return True


def session_health(native) -> dict[str, object]:
    health = getattr(native, "session_health", None)
    if health is None:
        return {"state": "unknown"}
    try:
        return dict(health())
    except Exception:  # noqa: BLE001 - status must stay answerable
        return {"state": "unknown"}


def installed_session_closed(session) -> bool:
    """Whether the installed native session is closed, without raising.

    zenoh 1.9 closes a session before it raises from ``close()``, so holding a
    session object proves nothing.  ``is_closed`` is the native's own verdict;
    a session object without the probe (test doubles) is assumed usable.
    """

    if session is None:
        return True
    probe = getattr(session, "is_closed", None)
    if probe is None:
        return False
    try:
        return bool(probe())
    except Exception:  # noqa: BLE001 - a status read must stay answerable
        return False


@dataclass(frozen=True, slots=True)
class CallbackObserved:
    generation: int
    sample: TransportSample


@dataclass(frozen=True, slots=True)
class Settle:
    """Internal control step: wait for the traffic a reconfigure found accepted."""

    running: tuple[threading.Event, ...]

    def run(self) -> None:
        end = time.monotonic() + ACCEPTED_TRAFFIC_WAIT_SECONDS
        for finished in self.running:
            finished.wait(max(0.0, end - time.monotonic()))


class SessionSeal:
    """Which sends and queries are inside the native session, and who may enter."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._sealed = self._draining = False
        self._running: set[str] = set()
        self._cut: set[str] = set()
        self._overlapped: set[str] = set()

    def enter(self, operation_id: str, remaining: Callable[[], float] | None = None) -> None:
        """Register as running once the session is open, or raise when no time remains."""

        with self._changed:
            while True:
                left = _SEAL_RECHECK_SECONDS if remaining is None else remaining()
                if left <= 0:
                    raise TimeoutError("transport operation expired before native execution")
                if not self._sealed:
                    break
                self._changed.wait(min(left, _SEAL_RECHECK_SECONDS))
            self._running.add(operation_id)
            if self._draining:
                self._overlapped.add(operation_id)

    def leave(self, operation_id: str) -> tuple[bool, bool]:
        """Return whether the operation was cut, and whether it overlapped a drain."""

        with self._changed:
            result = operation_id in self._cut, operation_id in self._overlapped
            for members in (self._running, self._cut, self._overlapped):
                members.discard(operation_id)
            self._changed.notify_all()
            return result

    def begin_drain(self) -> None:
        with self._changed:
            self._draining = True
            self._overlapped |= self._running

    def seal(self) -> None:
        with self._changed:
            self._sealed = True
            self._changed.wait_for(lambda: self._running <= self._cut, SEAL_SECONDS)
            self._cut |= self._running

    def open(self) -> None:
        with self._changed:
            self._sealed = self._draining = False
            self._changed.notify_all()


def _barrier_methods(native) -> tuple[Callable[..., Any], ...]:
    methods = tuple(getattr(native, name, None) for name in _BARRIER_METHODS)
    missing = [name for name, method in zip(_BARRIER_METHODS, methods) if not callable(method)]
    if missing:
        raise TypeError(f"native transport does not provide {', '.join(missing)}")
    return methods


class SessionRecoveryMixin:
    """Small recovery operations mixed into the session authority.

    Status reads tolerate a native without the optional probe, so a minimal
    session double stays usable.
    """

    def transport_info(self) -> dict[str, object]:
        implementation = getattr(self._native, "implementation", "python")
        return {
            "impl": implementation,
            "source": getattr(self._native, "implementation_source", "default"),
            "zenohVersion": getattr(self._native, "zenoh_version", None),
            "runtime": getattr(self._native, "zenoh_runtime", None),
        }

    _REFRESH_BACKOFF_INITIAL_SECONDS = 1.0
    _REFRESH_BACKOFF_MAX_SECONDS = 5.0

    def _init_recovery_state(self) -> None:
        self._recover_after = 0.0
        self._refresh_failures = 0
        self._recovery_queued = False
        self._recovery_reset_pending = False
        self._reopen_refresh_pending = False
        self._native_rebuild_unhook = None
        self._seal = SessionSeal()

    def _install_native_rebuild_hook(self) -> None:
        register = getattr(self._native, "on_rebuild", None)
        if callable(register):
            self._native_rebuild_unhook = register(self._on_native_rebuilt)

    def _unhook_native_rebuild(self) -> None:
        unhook = self._native_rebuild_unhook
        self._native_rebuild_unhook = None
        if unhook is None:
            return
        if callable(unhook):
            unhook()
            return
        close_hook = getattr(unhook, "close", None)
        if callable(close_hook):
            close_hook()

    def _on_native_rebuilt(self) -> None:
        self._schedule_recovery_timer(
            _REOPEN_TIMER_KEY,
            0,
            0.0,
            self._send_reopen_recovery_notice,
        )

    def _send_recovery_notice(self, _generation: int) -> None:
        self._deliver_recovery_notice(reset_backoff=False)

    def _send_reopen_recovery_notice(self, _generation: int) -> None:
        self._deliver_recovery_notice(reset_backoff=True)

    def _deliver_recovery_notice(self, *, reset_backoff: bool) -> None:
        rearm_generation: int | None = None
        with self._guard:
            if self._closing or self._closed:
                return
            if reset_backoff:
                self._recovery_reset_pending = True
            if self._recovery_queued:
                return
            self._recovery_queued = True
            result = self._cell.tell(self._recovery_notice())
            if result is not AdmissionResult.ACCEPTED:
                self._recovery_queued = False
                if result is AdmissionResult.OVERLOADED:
                    rearm_generation = self._generation
        if rearm_generation is None:
            return
        if reset_backoff:
            self._schedule_recovery_timer(
                _REOPEN_TIMER_KEY,
                rearm_generation,
                self._REFRESH_BACKOFF_INITIAL_SECONDS,
                self._send_reopen_recovery_notice,
            )
        else:
            self._arm_callback_recovery(rearm_generation, self._REFRESH_BACKOFF_INITIAL_SECONDS)

    def _handle_recovery_notice(self) -> None:
        cancel_backoff = False
        with self._guard:
            self._recovery_queued = False
            if self._recovery_reset_pending:
                self._recovery_reset_pending = False
                self._recover_after = 0.0
                self._refresh_failures = 0
                cancel_backoff = True
                if any(
                    isinstance(command.payload, self._refresh_payloads)
                    for command in self._active.values()
                ):
                    self._reopen_refresh_pending = True
        if cancel_backoff:
            self._recovery_scheduler.cancel(_RECOVERY_TIMER_KEY)

    def _refresh_due(self) -> bool:
        return time.monotonic() >= self._recover_after

    def _on_reconfigure_refused(self) -> tuple[str, ...]:
        """The session was never replaced, so nothing needs a refresh."""

        with self._guard:
            self._reopen_refresh_pending = False
        return ()

    def _on_refresh_settled(self, error) -> tuple[str, ...]:
        completion_hooks: tuple[str, ...] = ()
        schedule_backoff = False
        cancel_backoff = False
        with self._guard:
            self._callbacks_complete = (
                error is None and not self._generation_rejected
            )
            if self._callbacks_complete:
                self._refresh_failures = 0
                self._recover_after = 0.0
                self._reopen_refresh_pending = False
                cancel_backoff = True
                completion_hooks = tuple(self._completion_hooks)
            elif self._reopen_refresh_pending:
                self._reopen_refresh_pending = False
                self._refresh_failures = 0
                self._recover_after = 0.0
                cancel_backoff = True
            else:
                schedule_backoff = True
        if cancel_backoff:
            self._recovery_scheduler.cancel(_RECOVERY_TIMER_KEY)
        elif schedule_backoff:
            self._schedule_refresh_backoff()
        return completion_hooks

    def _schedule_refresh_backoff(self) -> None:
        with self._guard:
            if self._closing or self._closed:
                return
            self._refresh_failures += 1
            delay = capped_exponential(
                self._REFRESH_BACKOFF_INITIAL_SECONDS,
                self._REFRESH_BACKOFF_MAX_SECONDS,
                self._refresh_failures - 1,
            )
            self._recover_after = time.monotonic() + delay
            generation = self._generation
        self._arm_callback_recovery(generation, delay)

    def _schedule_recovery(self) -> None:
        if not self._recovery_allowed():
            return
        with self._guard:
            now = time.monotonic()
            if self._closing or self._closed or self._recover_after > now:
                return
            self._refresh_failures = 1
            delay = capped_exponential(
                self._REFRESH_BACKOFF_INITIAL_SECONDS,
                self._REFRESH_BACKOFF_MAX_SECONDS,
                0,
            )
            self._recover_after = now + delay
            generation = self._generation
        self._arm_callback_recovery(generation, delay)

    def _arm_callback_recovery(self, generation: int, delay: float) -> None:
        with self._guard:
            if self._closing or self._closed:
                return
            self._schedule_recovery_timer(
                _RECOVERY_TIMER_KEY, generation, delay, self._send_recovery_notice,
            )

    def _schedule_recovery_timer(
        self, key: str, generation: int, delay: float, callback: Callable[[int], None],
    ) -> None:
        try:
            self._recovery_scheduler.schedule(key, generation, delay, callback)
        except RuntimeError as error:
            if error.args != ("can't start new thread",):
                raise
            self._recovery_scheduler.cancel(key)
            logger.warning("Could not start callback recovery timer %s: %s", key, error)

    def _cancel_recovery(self) -> None:
        self._unhook_native_rebuild()
        self._recovery_scheduler.cancel(_RECOVERY_TIMER_KEY)
        self._recovery_scheduler.cancel(_REOPEN_TIMER_KEY)

    def session_health(self) -> dict[str, object]:
        return session_health(self._native)

    def set_endpoint_peers(self, peers) -> None:
        update = getattr(self._native, "set_endpoint_peers", None)
        if update is not None:
            update(peers)

    def link_diagnostic_counters(self) -> dict[str, int]:
        snapshot = getattr(self._native, "link_diagnostic_counters", None)
        return dict(snapshot()) if snapshot is not None else {}

    def _recovery_allowed(self) -> bool:
        health = getattr(self._native, "session_health", None)
        if health is None:
            return True
        try:
            state = health()
        except Exception:  # noqa: BLE001 - status must not block recovery
            return True
        return not (isinstance(state, dict) and state.get("state") != "open")

    @staticmethod
    def _supports_generation(native) -> bool:
        methods = [
            getattr(native, name, None)
            for name in (
                "subscribe",
                "observe_liveliness",
                "declare_queryable",
                "declare_query_handler",
                "declare_liveliness",
            )
        ]
        methods = [method for method in methods if method is not None]
        if not methods:
            return False
        for method in methods:
            try:
                parameters = inspect.signature(method).parameters.values()
            except (TypeError, ValueError):
                return False
            if not any(
                (
                    parameter.name == "generation"
                    and parameter.kind
                    in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
                )
                or parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters
            ):
                return False
        return True

    @staticmethod
    def _supports_deadline(native) -> bool:
        close = getattr(native, "close", None)
        if not callable(close):
            return False
        try:
            parameters = inspect.signature(close).parameters.values()
        except (TypeError, ValueError):
            return False
        return any(
            parameter.name == "deadline"
            and parameter.kind
            in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for parameter in parameters
        ) or any(
            parameter.kind is inspect.Parameter.VAR_POSITIONAL
            for parameter in parameters
        )

    def _declare_with_generation(self, method, args, generation, kwargs=None):
        values = {} if kwargs is None else kwargs
        if self._native_accepts_generation:
            return method(*args, generation=generation, **values)
        return method(*args, **values)

    def _close_native(self, native, remaining_seconds):
        if self._native_accepts_deadline:
            return native.close(remaining_seconds)
        return native.close()

    def _declare_native(self, payload, generation):
        token, key = payload.token, payload.key
        if payload.kind in {"subscribe", "liveliness"}:
            def observed(sample):
                if self._current_callback(token, generation) is None:
                    return
                result = self._callback_pool.admit(
                    token,
                    CallbackObserved(
                        generation,
                        TransportSample(
                            str(sample.key),
                            bytes(sample.payload),
                            str(sample.kind),
                            generation,
                        ),
                    ),
                )
                if result is not AdmissionResult.ACCEPTED:
                    with self._guard:
                        if (
                            self._closing
                            or self._closed
                            or generation != self._generation
                            or token not in self._callbacks
                        ):
                            return
                        self._rejected += 1
                        self._callbacks_complete = False
                        self._generation_rejected = True
                    self._schedule_recovery()

            if payload.kind == "subscribe":
                return self._declare_with_generation(
                    self._native.subscribe, (key, observed), generation
                )
            return self._declare_with_generation(
                self._native.observe_liveliness,
                (key, observed),
                generation,
                {"history": payload.history},
            )
        if payload.kind == "queryable":
            def answer(selector):
                callback = self._current_callback(token, generation)
                if callback is None:
                    return None
                result = callback(selector)
                return result if self._current_callback(token, generation) is not None else None

            return self._declare_with_generation(
                self._native.declare_queryable, (key, answer), generation
            )
        if payload.kind == "query_handler":
            def answer_many(selector, value):
                callback = self._current_callback(token, generation)
                if callback is not None:
                    for item in callback(selector, value):
                        if self._current_callback(token, generation) is None:
                            return
                        yield item

            return self._declare_with_generation(
                self._native.declare_query_handler, (key, answer_many), generation
            )
        if payload.kind == "token":
            return self._declare_with_generation(
                self._native.declare_liveliness, (key,), generation
            )
        raise TypeError("unsupported declaration kind")

    def _accepted_traffic(self) -> tuple[threading.Event, ...]:
        """Receipts of the sends and queries the actor has taken over and not settled."""

        commands = (*self._active.values(), *self._deferred)
        with self._guard:
            replies = [self._pending.get(command.operation_id) for command in commands]
        return tuple(
            reply.ready for reply in replies
            if reply is not None and reply.category in {"send", "query"}
        )

    def _advance_generation(self) -> int:
        with self._guard:
            self._generation += 1
            self._callbacks_complete = False
            self._generation_rejected = False
            return self._generation

    def _run_in_session(self, operation_id, action, remaining=None):
        """Run one native send or query; return its result and whether it overlapped a drain."""

        self._seal.enter(operation_id, remaining)
        result = failure = None
        try:
            result = action()
        except BaseException as error:  # noqa: BLE001 - re-raised once it left the session
            failure = error
        cut, overlapped = self._seal.leave(operation_id)
        if cut:
            raise TimeoutError(
                "transport session was replaced before the operation finished; outcome unknown"
            ) from failure
        if failure is not None:
            raise failure
        return result, overlapped

    def _reconfigure(self, effect) -> None:
        """Drain local handlers, seal, replace the session, install callbacks, open."""

        validate, drain, resume = _barrier_methods(self._native)
        endpoints = effect.command.payload.endpoints
        validate(endpoints)
        failure: BaseException | None = None
        self._seal.begin_drain()
        try:
            drain()
            self._seal.seal()
            effect = replace(effect, generation=self._advance_generation())
            error = None
            try:
                self._native.reconfigure_connect(endpoints)
            except BaseException as caught:  # noqa: BLE001 - raised after the callbacks are back
                error = caught
            self._install_callbacks(effect, error)
        except BaseException as caught:  # noqa: BLE001 - raised after the session is open again
            failure = caught
        try:
            resume()
        except BaseException as caught:  # noqa: BLE001 - never hides the first failure
            if failure is None:
                failure = caught
            else:
                failure.add_note(f"query resume failed: {type(caught).__name__}: {caught}")
        finally:
            self._seal.open()
        if failure is not None:
            raise failure

    def _install_callbacks(self, effect, error) -> None:
        """Run the rebuild hooks and replay every declaration in this generation.

        The native adapter may roll back and replay its old closures. Those
        closures retain the old generation and are ignored. Install fresh
        callbacks even on rollback so current history can repopulate.
        """

        for token in effect.hooks:
            callback = self._current_callback(token, effect.generation)
            if callback is not None:
                callback()
        error = self._replay_declarations(effect, error)
        if error is not None:
            raise error

    def _replay_declarations(self, effect, error):
        for declaration in effect.declarations:
            old = self._native_registrations.get(declaration.token)
            if old is not None:
                try:
                    old.close()
                except BaseException as close_error:
                    if error is None:
                        error = close_error
            try:
                self._native_registrations[declaration.token] = self._declare_native(
                    declaration, effect.generation
                )
            except BaseException as replay_error:
                if error is None:
                    error = replay_error
                else:
                    error.add_note(f"declaration replay failed: {replay_error}")
                break
        return error


class TransportRecoveryMixin:
    """Degraded-session status and the unbounded reopen loop.

    Lock order is fixed everywhere: ``_reopen_lock`` -> ``self._lock`` (the
    session actor's ``_settled`` is the ``self._lock`` layer).  Acquiring
    ``_reopen_lock`` while holding ``self._lock`` is forbidden; every reopen,
    reconfigure, redial, recovery, and settle path follows this order.
    ``zenoh.open``/``close`` never run while holding ``self._lock``; holding
    ``_reopen_lock`` across them is allowed.
    """

    _DEGRADED_RECOVERY_INITIAL_SECONDS = 1.0
    _DEGRADED_RECOVERY_MAX_SECONDS = 30.0

    @contextmanager
    def _settled(self, what: str, key: str, deadline: float | None = None) -> Iterator[None]:
        """Hold the lock with no rebuild in flight, or fail within the budget."""

        started = time.monotonic()
        budget = self._lock_wait if deadline is None else min(self._lock_wait, deadline - started)

        def wait_failed():
            if deadline is not None and time.monotonic() >= deadline:
                return TimeoutError("transport put expired waiting for the native session")
            return self._wait_failed(what, key, started)

        if (deadline is not None and deadline <= started) or not self._lock.acquire(timeout=budget):
            raise wait_failed()
        try:
            while self._rebuilding is not None:
                remaining = budget - (time.monotonic() - started)
                if remaining <= 0:
                    raise wait_failed()
                self._rebuilt.wait(remaining)
            if deadline is not None and time.monotonic() >= deadline:
                raise wait_failed()
            if self._session is None:
                raise RuntimeError(
                    "transport session is degraded; a bounded recovery is running"
                )
            yield
        finally:
            self._lock.release()

    def _current_session(self, what: str, key: str, deadline: float | None = None) -> Any:
        with self._settled(what, key, deadline):
            return self._session

    def _with_session(
        self, what: str, key: str, action: Callable[[Any], Any], *, deadline: float | None = None,
    ) -> Any:
        """Run one native action; on session closed, reopen once and retry.

        ``failed`` carries the session that raised so the reopen primitive can
        compare-and-swap: if another thread already installed a new session,
        this caller retries on it instead of closing it again.
        """

        args = (what, key) if deadline is None else (what, key, deadline)
        session = self._current_session(*args)
        try:
            return action(session)
        except Exception as error:  # noqa: BLE001 - re-raised when not retryable
            if not session_closed(error):
                raise
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("transport put expired before native retry; outcome unknown") from error
            if not reopen_native_once(self, failed=session, deadline=deadline):
                raise
            return action(self._current_session(*args))

    def _schedule_degraded_recovery(self, config: ZenohConfig) -> None:
        """Reopen a degraded session until it succeeds or the transport closes.

        Both the candidate and fallback opens failed, so the transport has no
        session.  One background worker retries the previous config with
        capped exponential backoff; callers keep getting a clear "degraded"
        error instead of a closed session.
        """

        with self._lock:
            if self._recovery_thread is not None and self._recovery_thread.is_alive():
                return
            thread = threading.Thread(
                target=self._recover_degraded,
                args=(config,),
                name="mobe-zenoh-session-recovery",
                daemon=True,
            )
            self._recovery_thread = thread
        thread.start()

    def _recover_degraded(self, config: ZenohConfig) -> None:
        attempt = 0
        delay = self._DEGRADED_RECOVERY_INITIAL_SECONDS
        while not self._closed:
            attempt += 1
            with self._lock:
                if self._closed:
                    return
                self._recovery_attempts = attempt
            time.sleep(delay)
            delay = min(self._DEGRADED_RECOVERY_MAX_SECONDS, delay * 2)
            if self._closed:
                return
            with self._reopen_lock:
                # A redial or another reopen may have installed a session (or
                # be rebuilding) while this loop slept. Do not open a second
                # one and do not touch a rebuild gate we do not own.
                with self._lock:
                    if self._closed:
                        return
                    if self._session is not None or self._rebuilding is not None:
                        return
                try:
                    opened = zenoh.open(config.build())
                except Exception as error:  # noqa: BLE001 - retried forever
                    with self._lock:
                        self._recovery_last_error = (
                            f"{type(error).__name__}: {error}"
                        )[:300]
                    continue
                if self._closed:
                    self._mark_diagnostic_session_closing(opened, "transport-close")
                    opened.close()
                    return
                self._install_diagnostic_listeners(opened)
                with self._lock:
                    if self._closed or self._session is not None or self._rebuilding is not None:
                        self._mark_diagnostic_session_closing(
                            opened, "recovery-race-close"
                        )
                        opened.close()
                        return
                    self._session = opened
                    self._config = config
                    self._session_state = "open"
                    self._degraded = False
                    self._recovery_attempts = 0
                    self._recovery_last_error = None
                    self._session_generation += 1
                    try:
                        self._replay()
                    except Exception as error:  # noqa: BLE001 - the session is usable
                        self._emit_diagnostic(
                            "zenoh.session.replay_failed",
                            "zenoh.session.replay_failed detail=%s",
                            str(error)[:300],
                            detail=str(error)[:300],
                            errorType=type(error).__name__,
                        )
            zid = self._session_zid(opened)
            self._emit_diagnostic(
                "zenoh.session.reopened",
                "zenoh.session.reopened zid=%s attempts=%s",
                zid,
                attempt,
                zid=zid,
                attempts=attempt,
            )
            return

    def session_health(self) -> dict[str, object]:
        """Read the session state for status and doctor without touching I/O.

        ``closed`` is the native's own verdict on the installed session, so a
        session zenoh closed underneath the transport cannot be reported as
        open just because the object still exists.  ``rebuilding`` names the
        approved interruption window, which is neither healthy nor a fault.
        """

        with self._lock:
            closed = installed_session_closed(self._session)
            rebuilding = self._rebuilding is not None
            if self._closed:
                state = "closed"
            elif self._session is None or self._degraded:
                state = "degraded"
            elif rebuilding:
                state = "rebuilding"
            elif closed:
                state = "closed"
            else:
                state = "open"
            return {
                "state": state,
                "closed": closed,
                "rebuilding": rebuilding,
                "rebuildingSinceMs": (
                    self._rebuilding_since_ms if rebuilding else None
                ),
                "degraded": self._degraded,
                "recoveryAttempts": self._recovery_attempts,
                "recoveryLastError": self._recovery_last_error,
                "generation": self._session_generation,
                "counters": {
                    "zenoh_link_delete": self._zenoh_link_delete_count,
                },
            }


