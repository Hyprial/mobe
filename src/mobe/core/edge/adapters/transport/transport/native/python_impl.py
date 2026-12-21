"""NativeTransport implementation backed by the existing Python Zenoh adapter."""

from __future__ import annotations

from dataclasses import replace

import mobe.core.edge.adapters.transport.transport as transport_boundary
from mobe.core.edge.adapters.transport.transport.api import TransportSample

ZenohTransport = transport_boundary.ZenohTransport


class PythonTransport(ZenohTransport):
    """Adapt declaration generations and the close signature for NativeTransport."""

    implementation = "python"
    implementation_source = "default"
    zenoh_version = None

    @staticmethod
    def _callback(callback, generation):
        if generation is None:
            return callback

        def deliver(sample: TransportSample):
            callback(replace(sample, generation=generation))

        return deliver

    def subscribe(self, key_expr, callback, *, generation=None):
        return super().subscribe(key_expr, self._callback(callback, generation))

    def observe_liveliness(self, key_expr, callback, *, history=True, generation=None):
        return super().observe_liveliness(
            key_expr,
            self._callback(callback, generation),
            history=history,
        )

    def declare_queryable(self, key_expr, handler, *, generation=None):
        return super().declare_queryable(key_expr, handler)

    def declare_query_handler(self, key_expr, handler, *, generation=None):
        return super().declare_query_handler(key_expr, handler)

    def declare_liveliness(self, key, *, generation=None):
        return super().declare_liveliness(key)

    def close(self, deadline=None):
        super().close()
