"""The agent directory revision and its normalized ``agent.list`` rows (#1543, design §A.3).

Work happens only on demand, that is while a subscription asked for ``agents`` frames.
Without one a notice is dropped, nothing is recomputed and ``demanded(False)`` keeps the
row timer unarmed.  The first such subscription takes a full baseline before its open
frame is delivered, so the read a client makes after that frame is never older than the
baseline and every later change is compared against it.  The wait is bounded; a baseline
that finishes after a subscription went ahead without it bumps once by itself.

The group list uses the same owner over its own rows (group-list-notice-2026-12-23 §4).
A row the reader answers with ``UNREADABLE`` keeps its last digest and is read again, alone,
after 1 s doubling to 30 s while it stays unreadable; every other row counts at once.
A notice for a key that has no row and never had one reads the whole directory; the group
list turns that off with ``rescan_unknown``, because such a notice changes nothing there.

Threads: writers only mark under ``_lock``, a leaf lock.  ``demand`` runs on a stream
thread under ``_demand_lock``, which no writer takes.  The worker calls the reader and
the hub with no lock held.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
import hashlib
import json
import threading
import time
from types import MappingProxyType
from typing import Protocol

_BASELINE_SECONDS = 2.0
_UNREADABLE_SECONDS = (1.0, 30.0)
UNREADABLE: Mapping[str, object] = MappingProxyType({})


_READ_TIME_FIELDS = frozenset({"heartbeatAgeSeconds", "blockedAgeMs", "idleAgeMs"})
_READ_TIME_RUN_FIELDS = frozenset({"revision", "observedAtMs", "turnAgeMs"})


def normalized_agent_row(row: Mapping[str, object]) -> dict[str, object]:
    """One ``agent.list`` row without the fields that change with read time alone."""
    normal = {key: value for key, value in row.items() if key not in _READ_TIME_FIELDS}
    if isinstance(run := normal.get("runState"), Mapping):
        normal["runState"] = {key: value is not None if key == "lastActivityAtMs" else value
                              for key, value in run.items() if key not in _READ_TIME_RUN_FIELDS}
    if isinstance(hints := normal.get("activityHints"), Mapping):
        normal["activityHints"] = {key: value for key, value in hints.items() if key != "agentHomeMtimeMs"}
    if isinstance(status := normal.get("status"), str):
        normal["status"] = status.split(" (", 1)[0]
    return normal


def _row_digest(row: Mapping[str, object]) -> str:
    text = json.dumps(normalized_agent_row(row), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


AgentDirectoryRows = Callable[[frozenset[str] | None], Mapping[str, Mapping[str, object] | None]]


class AgentsHub(Protocol):
    agents_demand: Callable[[], None] | None

    def agents_changed(self) -> None: ...

    def agents_wanted(self) -> bool: ...


def _ignore_demand(_wanted: bool) -> None:
    return None


class AgentDirectoryRevision:
    """The agent directory revision; ``notice`` is the ``AgentDirectoryNotice`` port.

    ``rows(None)`` is the whole directory; ``rows(actors)`` those actors' rows (``None``
    when gone) plus the ``""`` routine row."""

    def __init__(self, rows: AgentDirectoryRows, hub: AgentsHub,
                 demanded: Callable[[bool], None] = _ignore_demand, *,
                 name: str = "agent-directory-revision", rescan_unknown: bool = True) -> None:
        self._rows, self._hub, self._demanded = rows, hub, demanded
        self._lock, self._demand_lock = threading.Condition(), threading.Lock()
        self._digests: dict[str, str] = {}
        self._actors, self._held = set[str](), set[str]()
        self._all = self._held_all = self._busy = self._closed = False
        self._wanted = self._baseline = self._late = False
        self._thread: threading.Thread | None = None
        self._depth = self._demands = self.revision = 0
        self._name, self._rescan_unknown = name, rescan_unknown
        self._unreadable = frozenset[str]()
        self._retry_at, self._retry_delay = 0.0, _UNREADABLE_SECONDS[0]

    def start(self) -> None:
        with self._lock:
            if self._closed or self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
            self._thread.start()
        self._hub.agents_demand = self.demand
        self.demand(timeout=0.0)

    def demand(self, timeout: float = _BASELINE_SECONDS) -> None:
        """An ``agents`` subscription opened or closed; an open waits for the baseline."""
        with self._demand_lock:
            wanted = self._hub.agents_wanted() and not self._closed
            if wanted != self._wanted:
                self._demanded(wanted)
                with self._lock:
                    self._demands += 1
                    self._wanted = self._all = self._baseline = wanted
                    self._late = False
                    self._actors, self._digests = set(), {}
                    self._unreadable = frozenset()
                    self._lock.notify_all()
        with self._lock:
            if wanted and not self._lock.wait_for(lambda: self._closed or not self._baseline, timeout):
                self._late = True

    def notice(self, actor: str | None = None) -> None:
        with self._lock:
            if self._closed or not self._wanted:
                return
            actors = () if actor is None else (actor,)
            if self._depth:
                self._held_all, _ = self._held_all or actor is None, self._held.update(actors)
            else:
                self._mark(actor is None, actors)

    def _mark(self, everything: bool, actors) -> None:
        self._all, _ = self._all or everything, self._actors.update(actors)
        self._lock.notify_all()

    @contextmanager
    def batch(self) -> Iterator[None]:
        with self._lock:
            self._depth += 1
        try:
            yield
        finally:
            with self._lock:
                self._depth -= 1
                if not self._depth and (self._held or self._held_all) and self._wanted:
                    self._mark(self._held_all, self._held)
                if not self._depth:
                    self._held, self._held_all = set(), False

    def flush(self, timeout: float = 5.0) -> bool:
        with self._lock:
            return self._lock.wait_for(lambda: self._closed or not (self._all or self._actors or self._busy), timeout)

    def close(self, timeout: float = 2.0) -> bool:
        with self._lock:
            self._closed = True
            self._lock.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return thread is None or not thread.is_alive()

    def _read(self, actors: frozenset[str] | None) -> tuple[dict[str, str | None], frozenset[str]] | None:
        try:
            rows = self._rows(actors)
        except Exception:  # noqa: BLE001 - a failed read is retried with the same pending set
            return None
        read = {str(key): None if row is None else _row_digest(row) for key, row in rows.items() if row is not UNREADABLE}
        return read, frozenset(str(key) for key, row in rows.items() if row is UNREADABLE)

    def _due(self) -> bool:
        if self._unreadable and time.monotonic() >= self._retry_at:
            self._actors.update(self._unreadable)
        return bool(self._all or self._actors)

    def _run(self) -> None:
        while True:
            with self._lock:
                while not (self._closed or self._due()):
                    self._lock.wait(1.0)
                if self._closed:
                    return
                demands, actors = self._demands, None if self._all else frozenset(self._actors)
                self._all, self._actors, self._busy = False, set(), True
            read = self._read(actors)
            if self._rescan_unknown and actors and read and any(
                row is None and key not in self._digests for key, row in read[0].items()
            ):
                actors, read = None, self._read(None)
            with self._lock:
                self._busy = False
                bumped = demands == self._demands and self._apply(actors, read)
                self._lock.notify_all()
            if bumped:
                self._hub.agents_changed()

    def _keep(self, actors: frozenset[str] | None, unreadable: frozenset[str]) -> None:
        if actors is not None and not unreadable and actors.isdisjoint(self._unreadable):
            return
        kept = unreadable if actors is None else (self._unreadable - actors) | unreadable
        first, last = _UNREADABLE_SECONDS
        self._retry_delay = min(self._retry_delay * 2, last) if kept and self._unreadable else first
        self._unreadable, self._retry_at = kept, time.monotonic() + self._retry_delay

    def _apply(self, actors: frozenset[str] | None, read: tuple[dict[str, str | None], frozenset[str]] | None) -> bool:
        if read is None:
            self._mark(actors is None, actors or ())
            self._lock.wait(1.0)
            return False
        rows, unreadable = read
        self._keep(actors, unreadable)
        kept = {key: self._digests[key] for key in unreadable if key in self._digests}
        digests = {**rows, **kept} if actors is None else {**self._digests, **rows}
        digests = {key: value for key, value in digests.items() if value is not None}
        changed = self._late if self._baseline else digests != self._digests
        self._baseline = self._late = False
        self._digests = digests
        bumped = changed and not self._closed
        self.revision += bumped
        return bumped
