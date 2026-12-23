"""Fault injection for an unconfirmed creation that leaves its space on disk."""

from collections import Counter
import os
from pathlib import Path

from mobe.core.edge.adapters.storage.replicated_spaces.state.fileops import FileOps

FIRST = "2026-12-22T00:00:00.000001Z"
SECOND = "2026-12-22T00:00:00.000002Z"


def space_path(state_dir: Path, space_id: str) -> Path:
    return state_dir / "orgfs" / "spaces" / space_id


def fail_create_and_cleanup(monkeypatch, target: Path) -> Counter[str]:
    fired: Counter[str] = Counter()
    replace = os.replace

    def fail_delta(_ops, step):
        if step == "delta.write":
            fired[step] += 1
            raise OSError("injected delta.write")

    def fail_cleanup(source, destination, *args, **kwargs):
        if Path(source) == target:
            fired["discard.rename"] += 1
            raise OSError("injected discard rename")
        return replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(FileOps, "before", fail_delta)
    monkeypatch.setattr(os, "replace", fail_cleanup)
    return fired
