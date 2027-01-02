# Decision record (file header; no inline comments by repository rule):
# - ActorCell is a thin identity plus the engine calls it needs. It adds no
#   queue and no thread: tell/ask/snapshot/stop/reset/drain all resolve through
#   the one engine that minted the handle, preserving the P2a/P2b mailbox.
# - A cell minted for a worker pool still exposes stop/snapshot/drain, while
#   tell returns CLOSED and ask raises ActorAdmissionError("closed"), matching
#   the native ABI's pool target rule (10).
from __future__ import annotations

from typing import cast

from mobe.core.engine.contracts import (
    ActorHandle,
    ActorSnapshot,
    ActorState,
    AdmissionResult,
    DrainReport,
)
from mobe.core.engine.port.config import ActorBackendUnavailableError
from mobe.core.engine.port.contracts import ActorEngine


class ActorCell:
    """Business-facing handle for one logical actor on an engine."""

    __slots__ = ("_engine", "handle", "kind")

    def __init__(self, engine: ActorEngine, handle: ActorHandle, kind: str) -> None:
        self._engine = engine
        self.handle = handle
        self.kind = kind

    def tell(self, command: object, *, require_retained_mailbox: bool = False) -> AdmissionResult:
        """Submit a command, optionally refusing admission until isolation recovery has re-entered."""
        if not require_retained_mailbox:
            return self._engine.tell(self.handle, command)
        submit = getattr(self._engine, "tell_to_retained_mailbox", None)
        if not callable(submit):
            raise ActorBackendUnavailableError("actor backend lacks retained mailbox admission support")
        return cast(AdmissionResult, submit(self.handle, command))

    def ask(self, command: object, *, timeout: float = 5.0) -> object:
        return self._engine.ask(self.handle, command, timeout)

    def snapshot(self) -> ActorSnapshot:
        return self._engine.snapshot(self.handle)

    def supervision_status(self) -> tuple[ActorState, int, int | None]:
        """Read a serial actor's state, generation and last isolation generation atomically.

        Isolation evidence survives stop and clears on successful handler re-entry.
        """
        query = getattr(self._engine, "supervision_status", None)
        if not callable(query):
            raise ActorBackendUnavailableError("actor backend lacks supervision_status support")
        return cast(tuple[ActorState, int, int | None], query(self.handle))

    def stop(self, timeout: float = 1.0) -> bool:
        return self._engine.stop(self.handle, timeout)

    def reset(self) -> bool:
        return self._engine.reset(self.handle)

    def drain(self, timeout: float = 5.0) -> DrainReport:
        return self._engine.drain((self.handle,), timeout)
