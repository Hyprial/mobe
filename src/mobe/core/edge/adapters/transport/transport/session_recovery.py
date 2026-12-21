"""Small recovery helpers shared by the transport session actor.

Kept out of ``session_actor.py`` so that module stays under the structural
line gate; these are pure functions over the native transport.

``SessionRecoveryMixin`` also carries the generation-aware declaration and
close calls to the native transport. S6 removes the signature-based
compatibility shim (``_supports_generation`` / ``_supports_deadline``) and
the defaults in ``transport_info``, ``set_endpoint_peers``,
``link_diagnostic_counters`` and ``session_health`` together after updating
the minimal test doubles that need them. The capability check runs once at
construction without requiring ``close``; teardown still requires it.
"""

from __future__ import annotations

import inspect
import threading
import time
from typing import TYPE_CHECKING

import zenoh

from mobe.core.runtime.ports import TransportSample
from mobe.kernel import AdmissionResult

if TYPE_CHECKING:
    from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig

_FALLBACK_REOPEN_LOCK = threading.Lock()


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


def reopen_native_once(native, *, failed=None) -> bool:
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
        from mobe.core.edge.adapters.transport.transport.session_actor import CallbackObserved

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


