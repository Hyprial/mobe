"""Return queued remote outcomes when they are written, with a fallback scan.

A daemon write submits a scan to a one-worker effect lane, which reads the
database and calls the peer. One scan runs at a time; a write during a scan
causes one more. When a scan ends, the lane arms the only timer: after one second
while a row still waits for its peer, otherwise after 30 seconds. The timer needs
an actor as its target, so it reaches the remote workflow authority, whose turn
only submits the next scan.

The graph authority can answer "pending" under load and commit the row later,
without a signal. After a write that ends without a certain result, the next 30
timer scans therefore run one second apart, and rows they find are expected.

Every writer of the table runs in the daemon and announces its rows, so the 30
second scan should find none. A row it does find is logged as
``fallback_scan.rows_found``. A row counts only if the timer found it, it was
never attempted (``attempted_at`` is 0), no daemon write is running, uncertain or
has ended since the previous scan began, and the previous scan left no new rows
behind.

After a crash the engine calls the handler factory before it raises the
generation, and it drops timers of the old generation. A scan started from the
factory could arm such a timer, so the first turn of the new generation asks for
the scan instead.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import sqlite3
import threading
from typing import TYPE_CHECKING, Any

from mobe.identity import PacError
from mobe.kernel import AdmissionResult, EffectCompleted, EffectRequest
from mobe.core.domain.pac.interface import PacGraphStore

if TYPE_CHECKING:
    from mobe.kernel import ActorCell, ActorHost

_LOOP = "pac-remote-outcomes"
_RETRY_SECONDS = 1.0
_FALLBACK_SECONDS = 30.0
_UNCERTAIN_SCANS = 30
_PAGE = 32


@dataclass(frozen=True, slots=True)
class OutboxScanDue:
    token: int


@dataclass(frozen=True, slots=True)
class OutboxRestarted:
    """Gives a new generation a first turn when nothing else does."""


@dataclass(slots=True)
class OutboxWrite:
    """Set ``settled`` when the write left nothing to return."""

    settled: bool = False


class RemoteOutbox:
    def __init__(
        self,
        *,
        actor_host: ActorHost,
        database: Any,
        flush: Callable[[str], dict[str, Any]],
        log: Callable[..., None],
        stopping: threading.Event,
    ) -> None:
        self._database, self._flush, self._log = database, flush, log
        self._stopping = stopping
        self._timers = actor_host.timers()
        self._cell: ActorCell | None = None
        self._scanning = self._again = self._resume = False
        self._armed: str | None = None
        self._token = self._jobs = 0
        self._lock = threading.Lock()
        self._writing = self._writes = self._writes_scanned = 0
        self._uncertain_scans = 0
        self._left_behind = False
        self._total = 0
        self._lane = actor_host.effect_lane(
            name=_LOOP, execute=self._scan, complete=self._finish, capacity=1, workers=1
        )

    def start(self, cell: ActorCell) -> None:
        """Return what an earlier run left behind and begin the timer."""

        self._cell = cell
        self.rows_written()

    @contextmanager
    def writing(self) -> Iterator[OutboxWrite]:
        """Cover one daemon write, then ask for a scan unless it left nothing to return."""

        write, uncertain = OutboxWrite(), False
        with self._lock:
            self._writing += 1
        try:
            yield write
        except BaseException as error:
            uncertain = not isinstance(error, PacError) or error.code == "PAC_GRAPH_PENDING"
            raise
        finally:
            with self._lock:
                self._writing -= 1
                self._writes += 1
                if uncertain:
                    self._uncertain_scans = _UNCERTAIN_SCANS
            if not write.settled:
                self.rows_written()

    def rows_written(self) -> None:
        with self._lock:
            self._request_locked()

    def restarted(self) -> None:
        """Called by the handler factory, before the new generation takes its first turn."""

        cell = self._cell
        if cell is not None:
            self._resume = True
            cell.tell(OutboxRestarted())

    def receive(self, command: object) -> bool:
        """Handle this owner's commands inside the authority's turn; never waits for a scan.

        Any command serves as the first turn after a restart, so a full mailbox that
        refused ``OutboxRestarted`` does not lose the scan.
        """

        if self._resume:
            self._resume = False
            self.rows_written()
        if isinstance(command, OutboxScanDue):
            with self._lock:
                if command.token == self._token:
                    self._request_locked(by_timer=True)
            return True
        return isinstance(command, OutboxRestarted)

    def _request_locked(self, *, by_timer: bool = False) -> None:
        if self._stopping.is_set():
            return
        if self._scanning:
            self._again = True
            return
        self._disarm_locked()
        self._again = False
        self._jobs += 1
        admission = self._lane.submit(
            EffectRequest(f"{_LOOP}:{self._jobs}", 0, by_timer)
        )
        self._scanning = admission is AdmissionResult.ACCEPTED

    def _finish(self, completion: EffectCompleted[float]) -> AdmissionResult:
        """Free the lane slot, then scan again or arm the timer. Runs on the lane worker."""

        self._lane.acknowledge(completion.operation_id, completion.generation)
        delay = _RETRY_SECONDS if completion.result is None else completion.result
        with self._lock:
            self._scanning = False
            if self._again or not delay:
                self._request_locked()
            elif not self._stopping.is_set() and self._cell is not None:
                self._armed = self._timers.send_after(
                    self._cell.handle, delay, OutboxScanDue(self._token)
                )
        return AdmissionResult.ACCEPTED

    def _disarm_locked(self) -> None:
        self._token += 1
        armed, self._armed = self._armed, None
        if armed is not None:
            self._timers.cancel_after(armed)

    def _scan(self, by_timer: bool) -> float:
        """Return one page of rows; the result is the time until the next scan."""

        with self._lock:
            known, self._writes_scanned = self._writes_scanned, self._writes
            uncertain = self._uncertain_scans > 0
            if by_timer and uncertain:
                self._uncertain_scans -= 1
        try:
            rows = self._pending_rows()
        except (OSError, sqlite3.Error):
            self._left_behind = True
            self._log(
                "warn", "pac", "workflow.remote_returns_deferred",
                reason="database unavailable",
            )
            return _RETRY_SECONDS
        settled = failed = 0
        for request_id, attempted_at in rows:
            if self._stopping.is_set():
                return _RETRY_SECONDS
            try:
                settled += self._flush(request_id)["returnState"] != "pending"
            except Exception:
                failed += not attempted_at
        full = len(rows) == _PAGE
        more = full and not rows[-1][1]
        expected, self._left_behind = self._left_behind, more or bool(failed)
        with self._lock:
            expected = expected or uncertain or bool(self._writing) or self._writes != known
            waiting = self._uncertain_scans > 0
        if by_timer and not expected:
            self._report(sum(not attempted_at for _request, attempted_at in rows))
        if more and settled:
            return 0.0
        waiting = waiting or full or settled < len(rows)
        return _RETRY_SECONDS if waiting else _FALLBACK_SECONDS

    def _pending_rows(self) -> list[tuple[str, int]]:
        store = PacGraphStore(self._database, read_only=True)
        try:
            return [
                (row[0], row[1])
                for row in store._db.execute(
                    "SELECT request_id,attempted_at FROM remote_workflow_outbox "
                    "WHERE result_json IS NULL ORDER BY attempted_at,rowid LIMIT ?",
                    (_PAGE,),
                )
            ]
        finally:
            store.close()

    def _report(self, rows: int) -> None:
        if rows:
            self._total += rows
            self._log(
                "info", "pac", "fallback_scan.rows_found",
                loop=_LOOP, rows=rows, total=self._total,
            )

    def close(self, timeout: float) -> bool:
        with self._lock:
            self._disarm_locked()
        return self._lane.close(timeout)
