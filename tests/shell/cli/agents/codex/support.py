"""PR1 public seams for the Codex app-server/TUI interactive launcher."""

from __future__ import annotations


from pathlib import Path


import mobe.cli.runtime.entry  # noqa: F401  (installs the explicit CLI composition)

THREAD_ID = "thread-11111111-2222-3333-4444-555555555555"


def candidate(cwd: Path) -> dict[str, object]:
    return {
        "id": THREAD_ID,
        "cwd": str(cwd.resolve()),
        "canAcceptDirectInput": True,
        "source": "cli",
    }
