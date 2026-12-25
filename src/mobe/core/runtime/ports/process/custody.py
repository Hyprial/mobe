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

    def refresh(self) -> bool: ...

    def observe_facts(self) -> object: ...

    def detach(self, timeout: float = 1.0) -> bool: ...


PREVIOUS_SECONDS = 10.0
_AGAIN = "Start it again in two minutes; if this message comes back, restart the computer and start it again."
_REMAINS = {
    "running": ("its previous program ({0}) is still running and did not stop within 10 seconds.", _AGAIN),
    "closing": ("its previous program ({0}) was still being closed after 10 seconds.", _AGAIN),
    "unidentified": ("mobe cannot tell whether its previous program ({0}) still runs.", _AGAIN),
    "no-answer": ("its previous program ({0}) may still run in a terminal, and mobe's terminal service did not "
                  "answer.", _AGAIN),
    "other-terminal": ("its previous program ({0}) runs in a terminal that mobe did not open.",
                       "Close that terminal, or restart the computer, and start it again."),
}


class PreviousProgramRemains(RuntimeError):
    """An Agent is not started, because its previous program may still run."""

    def __init__(self, harness_id: str, pid: int | None, reason: str) -> None:
        self.reason = reason
        program, _, member = harness_id.partition(":")
        found, advice = _REMAINS[reason]
        named = f"{program}, process {pid if pid is not None else 'unknown'}"
        super().__init__(f"mobe did not start '{member}': {found.format(named)} Your messages are kept. {advice}")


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

    def end_previous(
        self, harness_id: str, *, stopping: Callable[[], bool], waited: float = 0.0,
    ) -> tuple[str, ...]:
        """End what an earlier daemon left of this member; what to tell the user.

        ``waited`` seconds of the ``PREVIOUS_SECONDS`` are already used.

        Raises ``PreviousProgramRemains`` when a new program must not start.
        """
        ...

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
