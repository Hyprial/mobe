# Decision record (B6d worker relay callback, 2026-12-12):
# - Keeps the named callback _handle_worker_channel_request thin: it delegates
#   directly to DaemonApplication.dispatch_worker_relay without altering
#   envelope validation, WorkerBinding, bound_request allowlist, fence order,
#   or _trusted_message_origin="worker" injection.
# - Preserves raw WorkerChannelError from the outer producer so existing
#   exception serialization remains authoritative.
"""Request-catalog declaration and binding builder for worker.channel.request."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from mobe.kernel import MethodSpec

from ...ports import WorkerRelayPort
from .declaration import (
    OUTER_ERRORS,
    PARAMS_SCHEMA,
    RELAY_METHOD,
    RESULT_SCHEMA,
    build_worker_relay_spec,
)


def _handle_worker_channel_request(
    app: WorkerRelayPort,
    params: Mapping[str, Any],
    *,
    trusted_message_origin: str | None = None,
) -> Any:
    """Serve ``worker.channel.request`` through the existing daemon producer."""

    del trusted_message_origin
    return app.dispatch_worker_relay(params)


def build_worker_relay_binding(
    inner_entries: Iterable[Any],
    allowed_methods: Iterable[str],
) -> tuple[MethodSpec, Callable[..., Any]]:
    """Build the ``(MethodSpec, handler)`` binding for ``worker.channel.request``."""

    spec = build_worker_relay_spec(inner_entries, allowed_methods)
    return (spec, _handle_worker_channel_request)


__all__ = [
    "OUTER_ERRORS",
    "PARAMS_SCHEMA",
    "RELAY_METHOD",
    "RESULT_SCHEMA",
    "_handle_worker_channel_request",
    "build_worker_relay_binding",
    "build_worker_relay_spec",
]
