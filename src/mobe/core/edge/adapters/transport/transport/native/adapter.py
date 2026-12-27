"""Rust binding adapter for the NativeTransport protocol.

``on_rebuild`` registers the binding's completion hook. The binding's own
``on_rebuild`` runs before the new session is installed; the Python transport
runs its hook after that, and the authority answers it by declaring again.
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

from mobe.core.runtime.ports import (
    TransportClosed,
    TransportConfigInvalid,
    TransportKeyRejected,
    TransportNativeError,
    TransportOverloaded,
    TransportSample,
    TransportTimeout,
)

from .loader import load_rust_transport


class _Registration:
    def __init__(self, inner):
        self._inner = inner

    def close(self):
        return self._inner.close()


def _sample(value: Any) -> TransportSample:
    if isinstance(value, TransportSample):
        return value
    key, payload, kind, generation = value
    return TransportSample(str(key), bytes(payload), str(kind), int(generation))


class RustTransport:
    """Translate the stable Rust binding contract into Python port values."""

    implementation = "rust"
    implementation_source = "env"

    def __init__(self, config, *, event_sink=None, actor_host=None, module=None):
        del actor_host
        self._config = config
        self._module = load_rust_transport() if module is None else module
        self.zenoh_version = self._module.ZENOH_VERSION
        self.zenoh_runtime = os.environ.get("ZENOH_RUNTIME")
        tuning = config.runtime_tuning()
        self._native = self._call(
            self._module.Transport,
            listen=list(config.listen),
            connect=list(config.connect),
            mode=config.mode,
            lease_ms=config.lease_ms,
            keep_alive=config.keep_alive,
            connect_retry_initial_ms=config.connect_retry_initial_ms,
            connect_retry_max_ms=config.connect_retry_max_ms,
            connect_retry_multiplier=config.connect_retry_multiplier,
            multicast_enabled=config.multicast_scouting,
            gossip_enabled=config.gossip_scouting,
            shared_memory=config.shared_memory,
            lock_wait_seconds=tuning.lock_wait_seconds,
            put_slow_seconds=tuning.put_slow_seconds,
            callback_queue_capacity=tuning.callback_queue_capacity,
            query_queue_capacity=tuning.query_queue_capacity,
            event_sink=event_sink,
        )

    @property
    def config(self):
        return self._config

    @staticmethod
    def _map_error(error: Exception) -> Exception:
        name = type(error).__name__
        target = {
            "TransportClosed": TransportClosed,
            "TransportTimeout": TransportTimeout,
            "TransportOverloaded": TransportOverloaded,
            "TransportKeyRejected": TransportKeyRejected,
            "TransportConfigInvalid": TransportConfigInvalid,
            "TransportNativeError": TransportNativeError,
        }.get(name)
        if target is None:
            return error
        mapped = target(str(error))
        for note in getattr(error, "__notes__", ()):
            mapped.add_note(note)
        return mapped

    def _call(self, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Exception as error:
            mapped = self._map_error(error)
            if mapped is error:
                raise
            raise mapped from error

    @staticmethod
    def _callback(callback, generation):
        def deliver(*args):
            if len(args) == 1:
                sample = args[0]
            else:
                sample = args
            callback(_sample(sample))

        return deliver

    def put(self, key, payload, *, deadline=None):
        options = {} if deadline is None else {"deadline": float(deadline)}
        return self._call(self._native.put, str(key), bytes(payload), **options)

    def get(self, key_expr, *, timeout=3.0, errors=None, all_replies=False):
        samples, error_replies = self._call(
            self._native.get,
            str(key_expr),
            None,
            float(timeout),
            bool(all_replies),
        )
        if errors is not None:
            errors.extend(str(error) for error in error_replies)
        return [_sample(sample) for sample in samples]

    def query(self, key_expr, payload, *, timeout=3.0, errors=None, all_replies=False):
        samples, error_replies = self._call(
            self._native.get,
            str(key_expr),
            bytes(payload),
            float(timeout),
            bool(all_replies),
        )
        if errors is not None:
            errors.extend(str(error) for error in error_replies)
        return [_sample(sample) for sample in samples]

    def get_liveliness(self, key_expr, *, timeout=1.0):
        values = self._call(
            self._native.get_liveliness, str(key_expr), float(timeout)
        )
        return [_sample(value) for value in values]

    def subscribe(self, key_expr, callback, *, generation):
        registration = self._call(
            self._native.subscribe,
            str(key_expr),
            self._callback(callback, int(generation)),
            int(generation),
        )
        return _Registration(registration)

    def observe_liveliness(self, key_expr, callback, *, history=True, generation):
        registration = self._call(
            self._native.observe_liveliness,
            str(key_expr),
            self._callback(callback, int(generation)),
            bool(history),
            int(generation),
        )
        return _Registration(registration)

    def declare_queryable(self, key_expr, handler, *, generation):
        registration = self._call(
            self._native.declare_queryable,
            str(key_expr),
            handler,
            int(generation),
        )
        return _Registration(registration)

    def declare_query_handler(self, key_expr, handler, *, generation):
        registration = self._call(
            self._native.declare_query_handler,
            str(key_expr),
            handler,
            int(generation),
        )
        return _Registration(registration)

    def declare_liveliness(self, key, *, generation):
        registration = self._call(
            self._native.declare_liveliness, str(key), int(generation)
        )
        return _Registration(registration)

    def session_health(self):
        return self._native.session_health()

    def set_endpoint_peers(self, peers):
        return self._native.set_endpoint_peers(peers)

    def link_diagnostic_counters(self):
        return self._native.link_diagnostic_counters()

    def callback_overflow_count(self):
        return self._native.callback_overflow_count()

    def lock_holder(self):
        return self._call(self._native.lock_holder)

    def close(self, deadline=None):
        return self._call(self._native.close, deadline)

    def on_rebuild(self, hook):
        return _Registration(self._call(self._native.on_rebuild_complete, hook))

    def validate_endpoints(self, endpoints):
        return self._call(self._native.validate_endpoints, list(endpoints))

    def drain_queries(self):
        return self._call(self._native.drain_queries)

    def resume_queries(self):
        return self._call(self._native.resume_queries)

    def reconfigure_connect(self, endpoints):
        result = self._call(self._native.reconfigure_connect, list(endpoints))
        self._config = replace(self._config, connect=tuple(endpoints))
        return result
