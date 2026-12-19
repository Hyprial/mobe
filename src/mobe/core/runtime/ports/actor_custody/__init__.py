# Decision record (file header; no inline comments by repository rule):
# - P4 B3: a module outside the engine region must not construct the engine.
#   It takes cells, effect lanes and timers from an injected ActorHost; this
#   package answers "who owns that host?".
# - Core boundary slice 1 (#1332, injection ruling 2026-12-20): ActorHostCustody
#   and its Protocols live in mobe.core.runtime.ports without importing
#   core/app or holding any module-level registry. Callers inject an ActorHost
#   or an explicit zero-argument fallback factory; omitting both raises
#   ValueError at construction.
"""Custody for an injected or privately owned ``ActorHost``."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mobe.kernel import ActorHost


class ActorHostRegistryPort(Protocol):
    """Protocol for a standalone actor-host registry owned by custody."""

    def host_for(self, owner: str) -> ActorHost: ...

    def shutdown(self, timeout: float = 5.0) -> bool: ...


class ActorHostCustodyPort(Protocol):
    """Protocol for an injected or privately owned actor-host custody."""

    @property
    def owned(self) -> bool: ...

    @property
    def host(self) -> ActorHost: ...

    def shutdown(self, timeout: float = 5.0) -> bool: ...


class ActorHostCustody:
    """An injected ``ActorHost``, or a privately owned one from a fallback factory."""

    __slots__ = ("_fallback", "_host", "_lock", "_owner", "_registry")

    def __init__(
        self,
        host: ActorHost | None = None,
        *,
        owner: str,
        fallback: Callable[[], ActorHostRegistryPort] | None = None,
    ) -> None:
        if not owner.strip():
            raise ValueError("owner must not be blank")
        if host is None and fallback is None:
            raise ValueError(
                f"ActorHostCustody({owner!r}) requires an actor_host or a fallback factory"
            )
        self._host = host
        self._owner = owner
        self._fallback = fallback
        self._registry: ActorHostRegistryPort | None = None
        self._lock = threading.Lock()

    @property
    def owned(self) -> bool:
        """True when this custody created the host and must close it."""

        return self._registry is not None

    @property
    def host(self) -> ActorHost:
        with self._lock:
            if self._host is None:
                assert self._fallback is not None
                registry = self._fallback()
                self._registry = registry
                self._host = registry.host_for(self._owner)
            return self._host

    def shutdown(self, timeout: float = 5.0) -> bool:
        """Close the private registry, if any.  A borrowed host is untouched."""

        with self._lock:
            registry = self._registry
        if registry is None:
            return True
        if not registry.shutdown(timeout):
            return False
        with self._lock:
            if self._registry is registry:
                self._registry = None
                self._host = None
        return True


__all__ = [
    "ActorHostCustody",
    "ActorHostCustodyPort",
    "ActorHostRegistryPort",
]
