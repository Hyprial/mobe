"""Storage port for the PAC routine coordinator journal."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple, Protocol


@dataclass(frozen=True, slots=True)
class RoutineJournalRecord:
    """A journal row with its stored JSON text and nullable fields intact."""

    operation_id: str
    kind: str
    name: str
    request_digest: str
    payload_json: str
    state: str
    step: str
    receipts_json: str
    result_json: str | None
    error_code: str | None
    error_detail: str | None
    version: int


class LegacyRoutineJournalUpdate(NamedTuple):
    """Replacement fields computed from the old row by the coordinator.

    A remove migration supplies the step and receipts text together. An Agent
    compensation migration supplies only the request digest and payload text.
    """

    request_digest: str
    payload_json: str
    remove_step_and_receipts: tuple[str, str] | None = None


class RoutineJournal(Protocol):
    def load_all(
        self,
        prepare_migration: Callable[[RoutineJournalRecord], LegacyRoutineJournalUpdate | None] | None = None,
    ) -> tuple[list[RoutineJournalRecord], RoutineJournalRecord | None]:
        """Return committed rows, or an empty list and the conflicting row as loaded.

        The optional callback computes each legacy change without side effects.
        All changes compare against the loaded version and commit together.
        Storage and callback failures propagate after rolling back the batch.
        """
        ...

    def insert(
        self, *, operation_id: str, kind: str, name: str, request_digest: str,
        payload_json: str, state: str, step: str, receipts_json: str, result_json: str | None,
        error_code: str | None, error_detail: str | None,
    ) -> int:
        """Insert an operation and return its committed initial version of zero."""
        ...

    def update(
        self, *, operation_id: str, request_digest: str, expected_version: int,
        state: str, step: str, receipts_json: str, result_json: str | None,
        error_code: str | None, error_detail: str | None,
    ) -> int | None:
        """Update state and return the committed version, or None on a comparison miss."""
        ...
