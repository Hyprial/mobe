"""Transport authority control operations independent of a native backend.

The signature-based compatibility shim remains only until S6 updates the
transport fakes under ``tests/daemon/transport/**``. S6 removes this shim.
"""

from __future__ import annotations

import inspect
import time

from mobe.core.runtime.ports import TransportSample
from mobe.kernel import AdmissionResult


class SessionRecoveryMixin:
    """Expose control state and replay declarations through NativeTransport."""

    def transport_info(self) -> dict[str, object]:
        implementation = self._native.implementation
        return {
            "impl": implementation,
            "source": self._native.implementation_source,
            "zenohVersion": self._native.zenoh_version,
            "runtime": implementation,
        }

    def session_health(self) -> dict[str, object]:
        try:
            return dict(self._native.session_health())
        except Exception:
            return {"state": "unknown"}

    def set_endpoint_peers(self, peers) -> None:
        self._native.set_endpoint_peers(peers)

    def link_diagnostic_counters(self) -> dict[str, int]:
        return dict(self._native.link_diagnostic_counters())

    def _recovery_allowed(self) -> bool:
        try:
            state = self._native.session_health()
        except Exception:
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
        try:
            parameters = inspect.signature(native.close).parameters.values()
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

    def _close_native(self, native, deadline):
        remaining = (
            None
            if deadline is None
            else max(0.0, deadline - time.monotonic())
        )
        if self._native_accepts_deadline:
            return native.close(remaining)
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
