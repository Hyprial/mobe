"""Default transport effects: HTTPX, websockets and the resource owner.

Decision block (platform boundary, slice A): the platform adapters receive
``PlatformTransportEffects`` and no longer import the effect functions from
this package directly. This class is the adapter-layer implementation they are
given at assembly time; a future application wiring constructs it in core/app.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from mobe.core.runtime.ports import (
    HttpAccepted,
    HttpEffectAttempt,
    HttpEffectObservation,
    TransportResourcePort,
    WebSocketCloseObservation,
    WebSocketLocalClose,
)

from .http import execute_http_effect
from .lifecycle import TransportResourceOwner
from .websocket import observe_connection_closed, open_websocket_once


class HttpxTransportEffects:
    """Delegate each effect to the module function of the same name."""

    async def execute_http_effect(
        self,
        operation: Callable[[HttpEffectAttempt], Awaitable[Any]],
        *,
        effecting: bool,
        parse_success: Callable[[Any], HttpAccepted],
        settle: Callable[[HttpEffectObservation], Awaitable[None]] | None = None,
    ) -> HttpEffectObservation:
        return await execute_http_effect(
            operation, effecting=effecting, parse_success=parse_success, settle=settle
        )

    async def open_websocket_once(
        self,
        uri: str,
        *,
        generation: int,
        open_timeout: float,
        close_timeout: float,
        max_size: int = 1024 * 1024,
        additional_headers: Any = None,
    ) -> Any:
        return await open_websocket_once(
            uri,
            generation=generation,
            open_timeout=open_timeout,
            close_timeout=close_timeout,
            max_size=max_size,
            additional_headers=additional_headers,
        )

    def observe_connection_closed(
        self,
        error: Any,
        *,
        generation: int,
        local_intent: WebSocketLocalClose | None = None,
    ) -> WebSocketCloseObservation:
        return observe_connection_closed(
            error, generation=generation, local_intent=local_intent
        )

    def resource_owner(
        self, client: Any, *, owns_client: bool
    ) -> TransportResourcePort:
        return TransportResourceOwner(client, owns_client=owns_client)


__all__ = ["HttpxTransportEffects"]
