"""Current organization is daemon-local state, never an OrgFS membership fact."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from uuid import uuid4

from mobe.kernel import DaemonRequestError, atomic_json_write, ipc_errors


class _Selection:
    def __init__(self) -> None:
        self.lock = Lock()
        self.revision = str(uuid4())


_homes_lock = Lock()
_homes: dict[Path, _Selection] = {}


def _selection(home: Path) -> _Selection:
    key = Path(home).resolve()
    with _homes_lock:
        if key not in _homes:
            _homes[key] = _Selection()
        return _homes[key]


class SelectionSnapshot:
    """Reject a stale directory write even if the user has switched away and back."""

    def __init__(self, home: Path) -> None:
        self._home = Path(home)
        self._state = _selection(self._home)
        with self._state.lock:
            self.value = read_current(self._home)
            self.revision = self._state.revision

    @contextmanager
    def unchanged(self) -> Iterator[bool]:
        current = read_current(self._home)
        if not self._state.lock.acquire(blocking=False):
            raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "current org is changing")
        try:
            yield self._state.revision == self.revision and current == self.value
        finally:
            self._state.lock.release()


def read_current(home: Path) -> str | None:
    try:
        value = json.loads((Path(home) / "state/org/current.json").read_text("utf-8"))
        if not isinstance(value, dict) or set(value) != {"current"}:
            raise ValueError("invalid current org settings")
        current = value["current"]
        if current is not None and not isinstance(current, str):
            raise ValueError("invalid current org value")
        return current
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "current org settings are unreadable") from error


def write_current(home: Path, current: str | None) -> None:
    try:
        state = _selection(home)
        with state.lock:
            state.revision = str(uuid4())
            atomic_json_write(Path(home) / "state/org/current.json", {"current": current})
    except OSError as error:
        raise DaemonRequestError(ipc_errors.DAEMON_NOT_READY, "cannot save current org") from error
