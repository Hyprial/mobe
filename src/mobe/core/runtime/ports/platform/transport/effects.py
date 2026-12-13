"""Transport effect ports: the platform adapters drive effects through these.

Decision block (platform boundary, slice A): the HTTP, WebSocket and sealed
media implementations used to sit next to their value types in
``edge/adapters/platform/common/transport``, so every platform adapter that
needed a type imported another platform module. The value types moved to
``types.py`` next to this file; the exception and the phase marker below moved
with them because they are stdlib-only. The implementations stay in the
adapter layer and are injected through ``PlatformTransportEffects``. Nothing in
this module imports httpx, websockets or sqlite3, so the ``runtime.ports`` face
stays free of them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

from ..driver import SealedProviderMediaRef
from .types import (
    HttpAccepted,
    HttpEffectObservation,
    HttpRequestPhase,
    NativeMediaScope,
    ResourceCloseOutcome,
    SealedNativeMedia,
    WebSocketCloseObservation,
    WebSocketLocalClose,
)


class NativeMediaDenied(ValueError):
    """Sealed native media was denied by scope, size, integrity or policy."""

    pass


class HttpEffectAttempt:
    """Mutable phase marker owned by one in-flight HTTP effect."""

    __slots__ = ("_phase",)

    def __init__(self) -> None:
        self._phase = HttpRequestPhase.PRE_SEND

    @property
    def phase(self) -> HttpRequestPhase:
        return self._phase

    def mark_may_have_sent(self) -> None:
        if self._phase is HttpRequestPhase.RESPONSE_RECEIVED:
            raise RuntimeError("HTTP effect phase cannot regress")
        self._phase = HttpRequestPhase.MAY_HAVE_SENT

    def mark_response_received(self) -> None:
        if self._phase is HttpRequestPhase.PRE_SEND:
            raise RuntimeError("response cannot precede request admission")
        self._phase = HttpRequestPhase.RESPONSE_RECEIVED


@runtime_checkable
class PlatformTransportEffects(Protocol):
    """HTTP effects, one-shot WebSocket opens and resource ownership.

    The response and close-error arguments are library objects owned by the
    implementation, so they are typed ``Any`` here to keep httpx and websockets
    out of this module.
    """

    async def execute_http_effect(
        self,
        operation: Callable[[HttpEffectAttempt], Awaitable[Any]],
        *,
        effecting: bool,
        parse_success: Callable[[Any], HttpAccepted],
        settle: Callable[[HttpEffectObservation], Awaitable[None]] | None = None,
    ) -> HttpEffectObservation: ...

    async def open_websocket_once(
        self,
        uri: str,
        *,
        generation: int,
        open_timeout: float,
        close_timeout: float,
        max_size: int = 1024 * 1024,
        additional_headers: Any = None,
    ) -> Any: ...

    def observe_connection_closed(
        self,
        error: Any,
        *,
        generation: int,
        local_intent: WebSocketLocalClose | None = None,
    ) -> WebSocketCloseObservation: ...

    def resource_owner(
        self, client: Any, *, owns_client: bool
    ) -> TransportResourcePort: ...


@runtime_checkable
class TransportResourcePort(Protocol):
    """One owned HTTP client and at most one socket generation at a time."""

    def bind_socket(
        self, socket: Any, *, generation: int, owns_socket: bool
    ) -> None: ...

    async def close_socket(
        self,
        *,
        generation: int,
        code: int | None,
        reason: str | None,
        timeout_at: float,
    ) -> ResourceCloseOutcome: ...

    async def aclose(self, timeout_at: float) -> ResourceCloseOutcome: ...


@runtime_checkable
class NativeMediaAuthority(Protocol):
    """A byte authority for sealed native media; never a delivery ledger."""

    def seal(
        self,
        *,
        scope: NativeMediaScope,
        body: bytes,
        name: str | None,
        media_type: str | None,
        native_metadata: object,
    ) -> SealedProviderMediaRef: ...

    def resolve(
        self, source: SealedProviderMediaRef, *, scope: NativeMediaScope
    ) -> SealedNativeMedia: ...

    def open(
        self,
        source: SealedProviderMediaRef,
        *,
        scope: NativeMediaScope,
        max_bytes: int,
    ) -> Any: ...

    def close(self) -> None: ...


__all__ = [
    "HttpEffectAttempt",
    "NativeMediaAuthority",
    "NativeMediaDenied",
    "PlatformTransportEffects",
    "TransportResourcePort",
]
