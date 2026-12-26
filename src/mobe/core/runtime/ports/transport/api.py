# Decision record (file header; no inline comments by repository rule):
# - TransportSample.generation is local adapter metadata, never part of the wire payload.
# - Moved from core/edge/adapters/transport/transport/api.py into core/runtime/ports/transport
#   so domain/messaging and transport adapters share the port vocabulary through the public face.
"""Public transport seams consumed by daemon, messaging, and transport adapters.

The protocols deliberately expose bytes rather than protocol objects. The
``proto`` package owns IRC parsing/serialization; transport only moves frames.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable
import urllib.error

from .presence import ActorOnlineTransition, PresenceProjection


@dataclass(frozen=True, slots=True)
class TransportSample:
    key: str
    payload: bytes
    kind: str = "put"
    generation: int | None = None


@runtime_checkable
class Registration(Protocol):
    def close(self) -> None: ...


@runtime_checkable
class TransportSession(Protocol):
    """Minimal Zenoh-shaped API used outside ``mobe.transport``."""

    def put(self, key: str, payload: bytes, *, timeout: float | None = None) -> None:
        """Publish bytes, optionally bounding admission, queuing, and the reply.

        A nonpositive timeout refuses admission. The session authority fixes an
        absolute monotonic deadline before admission and passes it to the native
        port. A send starts at the last successful deadline check immediately
        before the native call. No further wait may intervene. If the caller
        receives TimeoutError, delivery is unknown.
        """
        ...

    def get_liveliness(
        self, key_expr: str, *, timeout: float = 1.0
    ) -> list[TransportSample]: ...

    def get(
        self,
        key_expr: str,
        *,
        timeout: float = 3.0,
        errors: list[str] | None = None,
        all_replies: bool = False,
    ) -> list[TransportSample]: ...

    def query(
        self,
        key_expr: str,
        payload: bytes,
        *,
        timeout: float = 3.0,
        errors: list[str] | None = None,
        all_replies: bool = False,
    ) -> list[TransportSample]: ...

    def subscribe(
        self, key_expr: str, callback: Callable[[TransportSample], None]
    ) -> Registration: ...

    def declare_queryable(
        self, key_expr: str, handler: Callable[[str], bytes | None]
    ) -> Registration: ...

    def declare_query_handler(
        self,
        key_expr: str,
        handler: Callable[[str, bytes | None], Iterable[tuple[str, bytes]]],
    ) -> Registration: ...

    def declare_liveliness(self, key: str) -> Registration: ...

    def observe_liveliness(
        self,
        key_expr: str,
        callback: Callable[[TransportSample], None],
        *,
        history: bool = True,
    ) -> Registration: ...

    def close(self) -> None: ...


class TransportClosed(RuntimeError):
    """The native transport session is already closed."""


class TransportTimeout(TimeoutError):
    """A native transport operation exceeded its deadline."""


class TransportOverloaded(RuntimeError):
    """The native transport callback or query pool has no capacity."""


class TransportKeyRejected(ValueError):
    """The native transport rejected a key expression or endpoint."""


class TransportConfigInvalid(ValueError):
    """The native transport configuration is invalid."""


class TransportNativeError(RuntimeError):
    """The native transport reported an implementation failure."""


class HttpTransportError(urllib.error.URLError):
    """An HTTP transport failure that can prove the request never left this device."""

    not_connected: bool = False


@runtime_checkable
class NativeTransport(Protocol):
    @property
    def config(self) -> object: ...

    @property
    def implementation(self) -> str: ...

    @property
    def implementation_source(self) -> str: ...

    @property
    def zenoh_version(self) -> str | None: ...

    def session_health(self) -> dict[str, object]: ...

    def set_endpoint_peers(self, peers: dict[str, str]) -> None: ...

    def link_diagnostic_counters(self) -> dict[str, int]: ...

    def put(self, key: str, payload: bytes, *, deadline: float | None = None) -> None:
        """Publish bytes; nothing is sent after ``deadline`` on ``time.monotonic``."""
        ...

    def get_liveliness(
        self, key_expr: str, *, timeout: float = 1.0
    ) -> list[TransportSample]: ...

    def get(
        self,
        key_expr: str,
        *,
        timeout: float = 3.0,
        errors: list[str] | None = None,
        all_replies: bool = False,
    ) -> list[TransportSample]: ...

    def query(
        self,
        key_expr: str,
        payload: bytes,
        *,
        timeout: float = 3.0,
        errors: list[str] | None = None,
        all_replies: bool = False,
    ) -> list[TransportSample]: ...

    def subscribe(
        self,
        key_expr: str,
        callback: Callable[[TransportSample], None],
        *,
        generation: int,
    ) -> Registration: ...

    def declare_queryable(
        self,
        key_expr: str,
        handler: Callable[[str], bytes | None],
        *,
        generation: int,
    ) -> Registration: ...

    def declare_query_handler(
        self,
        key_expr: str,
        handler: Callable[[str, bytes | None], Iterable[tuple[str, bytes]]],
        *,
        generation: int,
    ) -> Registration: ...

    def declare_liveliness(self, key: str, *, generation: int) -> Registration: ...

    def observe_liveliness(
        self,
        key_expr: str,
        callback: Callable[[TransportSample], None],
        *,
        history: bool = True,
        generation: int,
    ) -> Registration: ...

    def close(self, deadline: float | None = None) -> None: ...

    def callback_overflow_count(self) -> int: ...

    def lock_holder(self) -> dict[str, object] | None: ...

    def reconfigure_connect(self, endpoints: tuple[str, ...]) -> None: ...

    def on_rebuild(
        self, hook: Callable[[], None]
    ) -> Callable[[], None] | Registration: ...


@runtime_checkable
class TransportControl(Protocol):
    @property
    def config(self) -> object: ...

    def session_health(self) -> dict[str, object]: ...

    def set_endpoint_peers(self, peers: dict[str, str]) -> None: ...

    def link_diagnostic_counters(self) -> dict[str, int]: ...

    def reconfigure_connect(self, endpoints: tuple[str, ...]) -> None: ...

    def lock_holder(self) -> dict[str, object] | None: ...

    def on_rebuild(self, hook: Callable[[], None]) -> Callable[[], None]: ...

    def on_rebuild_complete(self, hook: Callable[[], None]) -> Callable[[], None]: ...


class ControlledTransportSession(TransportSession, TransportControl, Protocol):
    """Session operations and control for consumers that register rebuild hooks."""


@runtime_checkable
class PresenceView(Protocol):
    def actor_online(self, actor: str) -> bool: ...

    def online_mailboxes(self) -> tuple[str, ...]: ...


class PresenceDirectory(PresenceView, Protocol):
    """The presence a daemon composes, observes and closes."""

    def online_actors(self) -> tuple[str, ...]: ...

    def presence_projection(self) -> PresenceProjection: ...

    def set_actor_online_callback(self, callback: Callable[[str], None]) -> None: ...

    def observe_actor_online(
        self, observer: Callable[[ActorOnlineTransition], object]
    ) -> Callable[[], None]: ...

    def bind_actor_online(
        self, observer: Callable[[ActorOnlineTransition], object]
    ) -> Callable[[], None]: ...

    def close(self) -> None: ...


__all__ = [
    "HttpTransportError",
    "ControlledTransportSession",
    "NativeTransport",
    "PresenceDirectory",
    "PresenceView",
    "Registration",
    "TransportClosed",
    "TransportConfigInvalid",
    "TransportControl",
    "TransportKeyRejected",
    "TransportNativeError",
    "TransportOverloaded",
    "TransportSample",
    "TransportSession",
    "TransportTimeout",
]
