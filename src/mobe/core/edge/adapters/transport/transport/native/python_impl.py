"""NativeTransport implementation backed by the existing Python Zenoh adapter."""

from __future__ import annotations

import time
from dataclasses import replace

import mobe.core.edge.adapters.transport.transport as transport_boundary
from mobe.core.edge.adapters.transport.transport.api import TransportSample

ZenohTransport = transport_boundary.ZenohTransport


class PythonTransport:
    """Adapt ZenohTransport to the NativeTransport protocol."""

    implementation = "python"
    implementation_source = "default"
    zenoh_version = None

    def __init__(self, config, *, event_sink=None, actor_host=None):
        options = {}
        if event_sink is not None:
            options["event_sink"] = event_sink
        if actor_host is not None:
            options["actor_host"] = actor_host
        self._native = ZenohTransport(config, **options)

    @property
    def config(self):
        return self._native.config

    def put(self, key, payload):
        return self._native.put(key, payload)

    def get_liveliness(self, key_expr, *, timeout=1.0):
        return self._native.get_liveliness(key_expr, timeout=timeout)

    def get(self, key_expr, *, timeout=3.0, errors=None, all_replies=False):
        return self._native.get(
            key_expr, timeout=timeout, errors=errors, all_replies=all_replies
        )

    def query(self, key_expr, payload, *, timeout=3.0, errors=None, all_replies=False):
        return self._native.query(
            key_expr,
            payload,
            timeout=timeout,
            errors=errors,
            all_replies=all_replies,
        )

    @staticmethod
    def _callback(callback, generation):
        def deliver(sample: TransportSample):
            callback(replace(sample, generation=generation))

        return deliver

    def subscribe(self, key_expr, callback, *, generation):
        return self._native.subscribe(
            key_expr, self._callback(callback, generation)
        )

    def observe_liveliness(self, key_expr, callback, *, history=True, generation):
        return self._native.observe_liveliness(
            key_expr,
            self._callback(callback, generation),
            history=history,
        )

    def declare_queryable(self, key_expr, handler, *, generation):
        return self._native.declare_queryable(key_expr, handler)

    def declare_query_handler(self, key_expr, handler, *, generation):
        return self._native.declare_query_handler(key_expr, handler)

    def declare_liveliness(self, key, *, generation):
        return self._native.declare_liveliness(key)

    def session_health(self):
        return self._native.session_health()

    def set_endpoint_peers(self, peers):
        return self._native.set_endpoint_peers(peers)

    def link_diagnostic_counters(self):
        return self._native.link_diagnostic_counters()

    def reconfigure_connect(self, endpoints):
        return self._native.reconfigure_connect(endpoints)

    def close(self, deadline=None):
        started = time.monotonic()
        self._native.close()
        if deadline is not None and time.monotonic() - started > max(0.0, deadline):
            raise TimeoutError("native transport close exceeded deadline")
