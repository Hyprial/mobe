"""Which effect of a member may run now.

One start or restart of a member runs at a time, on the effect pool; a later one waits here and holds no worker. A
stop never waits: it is run at once. A start only does its work while it is the member's newest intent, so a stop or a
later start that arrives while it waits or runs makes it let go. Waiting intents are dropped when the daemon closes.

A stop's receipt must not say "stopped" while a start that was under way can still bring a program up, so it is handed
to that start, which releases it when it has ended what it started. No pool worker waits for it: the stop's own has
returned. ``left`` says the start could not tell that nothing of it is left; the member stays ``unclean`` until a later
effect has seen that.

The longest a receipt takes is what the overtaken start still does: the launcher call under way (bounded by the port
client, 65 s; it cannot be cancelled), one readiness slice, its removal call (65 s) and the wait for late launcher
calls (the harness start limit, 60 s). The release itself only looks, it does not wait. A closing daemon waits for the
launcher and removal calls under way, as it did before, but for no late call: the slices end and the receipt is
journalled as not confirmed.
"""

import threading
from collections import deque
from collections.abc import Callable
from typing import Any

MEMBER_SUPERSEDED = "MEMBER_SUPERSEDED"
MEMBER_STILL_RUNNING = "MEMBER_STILL_RUNNING"
MEMBER_STOP_UNCONFIRMED = "MEMBER_STOP_UNCONFIRMED"


class Turn:
    """One intent of a member, from its submission to its end."""

    def __init__(self, key: tuple[str, str], ordinal: int, stop: bool, job: Callable[["Turn"], None]) -> None:
        self.key, self.ordinal, self.stop, self.job = key, ordinal, stop, job
        self.left = False
        self.done = False
        self.after: list[Callable[[bool], None]] = []
        self.overlaps: Turn | None = None


class MemberEffectOrder:
    def __init__(self, pool: Any) -> None:
        self._pool = pool
        self._lock = threading.Lock()
        self._newest: dict[tuple[str, str], int] = {}
        self._stopped: dict[tuple[str, str], int] = {}
        self._running: dict[tuple[str, str], int] = {}
        self._starting: dict[tuple[str, str], Turn] = {}
        self._waiting: dict[tuple[str, str], deque[Turn]] = {}
        self._unclean: set[tuple[str, str]] = set()
        self.closed = False

    def submit(self, key: tuple[str, str], ordinal: int, stop: bool, job: Callable[[Turn], None]) -> None:
        turn = Turn(key, ordinal, stop, job)
        with self._lock:
            if self.closed:
                return
            self._newest[key] = ordinal
            if stop:
                self._stopped[key] = ordinal
                turn.overlaps = self._starting.get(key)
                self._dispatch(turn)
            elif self._running.get(key) or self._waiting.get(key):
                self._waiting.setdefault(key, deque()).append(turn)
            else:
                self._dispatch(turn)

    def newer(self, turn: Turn) -> bool:
        with self._lock:
            return self._newest.get(turn.key, 0) > turn.ordinal

    def stopped_since(self, turn: Turn) -> bool:
        with self._lock:
            return self._stopped.get(turn.key, 0) > turn.ordinal

    def unclean(self, key: tuple[str, str]) -> bool:
        with self._lock:
            return key in self._unclean

    def cleared(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._unclean.discard(key)

    def after_overlapped_start(self, turn: Turn, release: Callable[[bool], None]) -> None:
        """Call ``release(left)`` once the start under way when this stop arrived has ended."""

        with self._lock:
            start = turn.overlaps
            if start is not None and not start.done:
                start.after.append(release)
                return
        release(start is not None and start.left)

    def close(self) -> None:
        with self._lock:
            self.closed = True
            self._waiting.clear()

    def _dispatch(self, turn: Turn) -> None:
        self._running[turn.key] = self._running.get(turn.key, 0) + 1
        if not turn.stop:
            self._starting[turn.key] = turn
        self._pool.submit(self._run, turn)

    def _run(self, turn: Turn) -> None:
        try:
            turn.job(turn)
        finally:
            try:
                self._release(turn)
            finally:
                self._next(turn)

    def _release(self, turn: Turn) -> None:
        if turn.stop:
            return
        with self._lock:
            turn.done = True
            self._starting.pop(turn.key, None)
            if turn.left:
                self._unclean.add(turn.key)
            releases, turn.after = turn.after, []
        for release in releases:
            release(turn.left)

    def _next(self, turn: Turn) -> None:
        with self._lock:
            self._running[turn.key] -= 1
            waiting = self._waiting.get(turn.key)
            if not self.closed and not self._running[turn.key] and waiting:
                self._dispatch(waiting.popleft())
