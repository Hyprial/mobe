"""Process custody and ownership port contracts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from mobe.kernel import ActorHost, ManagedHarnessProcess


@dataclass(frozen=True, slots=True)
class ProcessFactsObserved:
    harness_id: str
    process_token: str
    running: bool


@runtime_checkable
class OwnedHarnessProcess(Protocol):
    """Runtime port for a harness process wrapped by core/app's ProcessOwner."""

    process_token: str

    def facts(self) -> object: ...

    def ended(self) -> bool: ...

    def refresh(self) -> bool: ...

    def observe_facts(self) -> object: ...

    def detach(self, timeout: float = 1.0, *, ended: bool = False) -> bool: ...


class OrphanProcessPort(Protocol):
    """Runtime port for persistent custody of detached harness processes."""

    def observe_start(
        self,
        harness_id: str,
        process: ManagedHarnessProcess,
        *,
        pid: int | None,
        marker: str | None,
    ) -> str: ...

    def refresh_pid(
        self,
        harness_id: str,
        process: ManagedHarnessProcess,
        *,
        pid: int,
        marker: str | None,
    ) -> None: ...

    def refresh_active_pid(
        self,
        harness_id: str,
        process: ManagedHarnessProcess,
        *,
        pid: int,
        marker: str | None,
    ) -> None: ...

    def observe_stop(
        self,
        harness_id: str,
        process: ManagedHarnessProcess,
        *,
        pid: int | None,
        marker: str | None,
    ) -> str: ...

    def retire_harness(self, harness_id: str) -> int: ...

    def collect_once(self) -> int: ...

    def final_cleanup(self, timeout: float) -> bool: ...

    def status(self) -> tuple[dict[str, object], ...]: ...

    def persistence_stats(self) -> dict[str, object]: ...

    def close(self, timeout: float = 1.0) -> bool: ...


class ProcessOwnerFactory(Protocol):
    def __call__(
        self,
        process: object,
        *,
        observer: Callable[[str, object], object] | None = None,
        actor_host: object = None,
        actor: str | None = None,
    ) -> object: ...


class OrphanProcessFactory(Protocol):
    def __call__(
        self,
        path: Path | None = None,
        *,
        identity_reader: Callable[[int], str | None],
        logger: Callable[..., None] | None = None,
        actor_host: object = None,
    ) -> OrphanProcessPort: ...


class StandaloneActorHostHandle(Protocol):
    @property
    def host(self) -> ActorHost: ...

    def shutdown(self, timeout: float = 5.0) -> bool: ...


StandaloneActorHostFactory = Callable[[], StandaloneActorHostHandle]
