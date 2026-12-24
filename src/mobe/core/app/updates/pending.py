"""The installed wheel's restart obligation, shared by CLI apply and daemon startup."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mobe.kernel import ProcessFileLock

from .receipt import _replace_atomically

PENDING_RESTART_FILE = "autoupdate-pending-restart.json"


@contextmanager
def restart_state_lock(state_dir: Path):
    with ProcessFileLock(state_dir / "autoupdate-restart.lock") as lock:
        lock.acquire(timeout=1.0)
        yield


def read_pending_restart(state_dir: Path) -> dict[str, Any] | None:
    try:
        value = json.loads((state_dir / PENDING_RESTART_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def write_pending_restart(state_dir: Path, record: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with restart_state_lock(state_dir):
        _replace_atomically(state_dir / PENDING_RESTART_FILE, record)


def clear_pending_restart(state_dir: Path, expected: dict[str, Any]) -> bool:
    """Remove the record only while it is still ``expected``; say whether it was removed."""

    with restart_state_lock(state_dir):
        if read_pending_restart(state_dir) != expected:
            return False
        (state_dir / PENDING_RESTART_FILE).unlink(missing_ok=True)
        return True


def running_target_matches(pending: dict[str, Any], running: dict[str, Any]) -> bool:
    target = pending.get("version")
    before = pending.get("before")
    if not isinstance(target, str) or not target or target != running.get("version"):
        return False
    if not isinstance(before, dict):
        return False
    pid, old_pid = running.get("pid"), before.get("pid")
    if type(pid) is not int or pid <= 0 or type(old_pid) is not int or old_pid <= 0:
        return False
    old_epoch = before.get("epoch")
    epoch = running.get("epoch")
    if old_epoch is None:
        return pid != old_pid
    return (
        isinstance(old_epoch, str) and bool(old_epoch)
        and isinstance(epoch, str) and bool(epoch) and epoch != old_epoch
    )
