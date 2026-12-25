"""Page windows on the local socket: who is open, and what each window started.

A window keeps one handshake connection open and its session lives as long as that
connection.  ``window`` is stable across handshakes and ``session`` is new each time, so a
window that comes back after a sign-in still owns the operations it started, while a call
that carries the old session is refused before anything runs.

The table is in memory.  The first sign-in replaces the ownerless server by the full
daemon in the same process, and both use one table.  After a process restart the table is
empty: a sign-in nobody remembers has an unknown outcome, never a refused or failed one,
and the window learns from ``owner`` in the handshake answer whether it succeeded.

A closed window keeps its operations while it is among the last ``MAX_KNOWN_WINDOWS``.  Of
one window the last ``MAX_OPERATIONS_PER_WINDOW`` are kept; a sign-in goes last.

A paired app has one session for each verified connection, apart from the windows and their
limit.  Its window is a ``PairedWindow`` made from the pairing, which no window name equals, so
it finds its own operations after a reconnect and shares none with a window or another app.

A session separates windows.  It is no barrier against other programs of the same user,
which may use the local socket directly.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors

from .compat import PAGE_COMPAT

MAX_PAGE_SESSIONS = 32
MAX_KNOWN_WINDOWS = 128
MAX_OPERATIONS_PER_WINDOW = 64
_MAX_TEXT = 256
_OPEN_KEYS = {"compat", "appVersion", "window"}


@dataclass(frozen=True, slots=True)
class PairedWindow:
    binding_id: str


@dataclass(eq=False, slots=True)
class PageSession:
    id: str
    window: str | PairedWindow
    ended: threading.Event = field(default_factory=threading.Event)
    active: int = 0


class PageSessions:
    def __init__(self, *, capacity: int = MAX_PAGE_SESSIONS,
                 new_id: Callable[[], str] = lambda: secrets.token_urlsafe(32)) -> None:
        self._capacity = capacity
        self._new_id = new_id
        self._changed = threading.Condition()
        self._sessions: dict[str, PageSession] = {}
        self._paired: set[PageSession] = set()
        self._operations: OrderedDict[str | PairedWindow, OrderedDict[str, bool]] = OrderedDict()

    def __len__(self) -> int:
        with self._changed:
            return len(self._sessions)

    def open(self, params: Mapping[str, Any], *, daemon_version: str) -> PageSession:
        """Admit one window; opening it again ends its earlier session."""

        window = _check_open(params, daemon_version)
        with self._changed:
            earlier = next((item for item in self._sessions.values() if item.window == window), None)
            if earlier is None and len(self._sessions) >= self._capacity:
                raise DaemonRequestError(
                    ipc_errors.PAGE_SESSION_LIMIT, "too many windows are open; close one first",
                    {"limit": self._capacity},
                )
            if earlier is not None:
                self._end(earlier)
            session = PageSession(self._new_id(), window)
            self._sessions[session.id] = session
            self._know(window)
            return session

    def open_paired(self, binding_id: str) -> PageSession:
        """One more connection of a verified pairing; its other connections stay open."""

        with self._changed:
            session = PageSession(self._new_id(), PairedWindow(binding_id))
            self._paired.add(session)
            self._know(session.window)
            return session

    def end(self, session: PageSession) -> None:
        with self._changed:
            self._end(session)

    @contextmanager
    def call(self, session_id: object) -> Iterator[PageSession]:
        """Admit one call.  Only a refusal here proves that nothing ran.

        A session that ends later does not touch an admitted call: it finishes and reports
        its true result.  The caller leaves this block after the reply was written.
        """

        with self._changed:
            session = self._sessions.get(session_id) if isinstance(session_id, str) else None
            if session is None:
                raise DaemonRequestError(
                    ipc_errors.PAGE_SESSION_ENDED, "this window must connect again; nothing was done",
                )
            session.active += 1
        try:
            yield session
        finally:
            with self._changed:
                session.active -= 1
                self._changed.notify_all()

    def drain(self, session: PageSession, timeout: float) -> bool:
        """Wait until the admitted calls of an ended session have written their replies."""

        deadline = time.monotonic() + timeout
        with self._changed:
            return self._changed.wait_for(lambda: session.active == 0, max(0.0, deadline - time.monotonic()))

    def started(self, session: PageSession, operation: str, *, sign_in: bool = False) -> None:
        """Remember who started this; call it before the window learns the id.

        The daemon answers a repeated operation key with the same sign-in, so an id that
        another window already has is refused instead of being shared.
        """

        with self._changed:
            if any(operation in owned for window, owned in self._operations.items() if window != session.window):
                raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "this window did not start that operation")
            owned = self._operations.setdefault(session.window, OrderedDict())
            self._forget_windows(keep=session.window)
            owned[operation] = sign_in
            owned.move_to_end(operation)
            while len(owned) > MAX_OPERATIONS_PER_WINDOW:
                del owned[next((item for item, kept in owned.items() if not kept), next(iter(owned)))]

    def owns(self, session: PageSession, operation: object) -> bool:
        with self._changed:
            return isinstance(operation, str) and operation in self._operations.get(session.window, ())

    def remembered(self, operation: object) -> bool:
        with self._changed:
            return any(operation in owned for owned in self._operations.values())

    def _end(self, session: PageSession) -> None:
        self._sessions.pop(session.id, None)
        self._paired.discard(session)
        session.ended.set()

    def _know(self, window: str | PairedWindow) -> None:
        self._operations.setdefault(window, OrderedDict())
        self._operations.move_to_end(window)
        self._forget_windows()

    def _forget_windows(self, *, keep: str | PairedWindow | None = None) -> None:
        live = {keep, *(session.window for session in (*self._sessions.values(), *self._paired))}
        for window in tuple(self._operations):
            if len(self._operations) <= MAX_KNOWN_WINDOWS:
                return
            if window not in live:
                del self._operations[window]


def _check_open(params: Mapping[str, Any], daemon_version: str) -> str:
    compat = params.get("compat")
    if type(compat) is not int or compat < 1:
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "compat must be a positive integer")
    if compat != PAGE_COMPAT:
        raise DaemonRequestError(
            ipc_errors.PAGE_INCOMPATIBLE, "this page and this daemon do not work together",
            {"compat": PAGE_COMPAT, "daemonVersion": daemon_version, "update": "app" if compat < PAGE_COMPAT else "daemon"},
        )
    texts = [params.get(name) for name in ("appVersion", "window")]
    if set(params) != _OPEN_KEYS or not all(isinstance(text, str) and 0 < len(text) <= _MAX_TEXT for text in texts):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "page.open takes compat, appVersion and window")
    return params["window"]


__all__ = ["PageSession", "PageSessions", "PairedWindow"]
