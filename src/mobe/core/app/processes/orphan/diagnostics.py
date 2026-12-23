"""Diagnostic helpers for process custody records."""

from __future__ import annotations

from mobe.kernel import ManagedHarnessProcess


def freeze_rows(
    rows: tuple[dict[str, object], ...],
) -> tuple[tuple[tuple[str, object], ...], ...]:
    return tuple(tuple(sorted(row.items())) for row in rows)


def process_error(process: ManagedHarnessProcess | None) -> str | None:
    """Best-effort child-process failure text for a retirement record.

    A retirement says only that the probe observed ``dead``; without the
    managed process's own last error the log cannot distinguish "the
    harness crashed" from "the harness never launched". Reading it here
    keeps the custody registry free of any harness-specific knowledge.
    """

    if process is None:
        return None
    error = getattr(process, "last_error", None)
    if error is None:
        return None
    text = str(error)
    return text[:400] if text else None
