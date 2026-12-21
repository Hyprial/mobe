"""Return queued remote outcomes when they are written, with a fallback scan.

A daemon write submits a scan to a one-worker effect lane, which reads the
database and calls the peer. One scan runs at a time; a write during a scan
causes one more. When a scan ends, the lane arms the only timer: for the next
retry while a row still waits for its peer, otherwise after 30 seconds.

A row is sent again one second after its last unfinished attempt ended, whatever
asks for a scan. That time is kept in memory and not derived from
``attempted_at``, which marks the start of an attempt: a call that times out takes
longer than the second, and the system clock can be set back.

A timer needs an actor as its target. This one has its own, whose turn only
submits a scan, so commands that crash the workflow authority cannot stop retries.

The graph authority can answer "pending" under load and commit the row later,
without a signal. After a write that ends without a certain result, the next 30
timer scans therefore run one second apart, and rows they find are expected.

Every writer of the table runs in the daemon and announces its rows, so the 30
second scan should find none. A never attempted row (``attempted_at`` is 0) that a
timer scan does find is logged as ``fallback_scan.rows_found``, unless something
explains it: a daemon write overlapped the read, a scan was already requested, a
recent write is uncertain, or an earlier scan did not end normally or left new
rows behind. An explanation covers the whole scan, so it can hide a missed row
found at the same time; a logged row is never one that was announced.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import sqlite3
import threading
from time import monotonic
from typing import TYPE_CHECKING, Any

from mobe.identity import PacError
from mobe.kernel import ActorSpec, AdmissionResult, EffectCompleted, EffectRequest
from mobe.core.domain.pac.interface import PacGraphStore

if TYPE_CHECKING:
    from mobe.kernel import ActorHost

_LOOP = "pac-remote-outcomes"
_RETRY_SECONDS = 1.0
_FALLBACK_SECONDS = 30.0
_UNCERTAIN_SCANS = 30
_PAGE = 32


@dataclass(frozen=True, slots=True)
class OutboxScanDue:
    token: int


@dataclass(slots=True)
class OutboxWrite:
    """``committed``: a row exists. ``settled``: its outcome was returned inline."""

    committed: bool = False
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
        self._scanning = self._again = False
        self._armed: str | None = None
        self._token = self._jobs = 0
        self._lock = threading.Lock()
        self._writing = self._entered = 0
        self._uncertain_scans = 0
        self._left_behind = False
        self._retry_at: dict[str, float] = {}
        self._total = 0
        self._lane = actor_host.effect_lane(
            name=_LOOP, execute=self._scan, complete=self._finish, capacity=1, workers=1
        )
        try:
            self._timer = actor_host.spawn(
                ActorSpec(
                    name="remote-outbox-timer",
                    handler_factory=lambda: self._timer_due,
                    mailbox_capacity=4,
                    supervision_profile="state_authority",
                )
            )
        except BaseException:
            self._lane.close(1.0)
            raise

    @contextmanager
    def writing(self) -> Iterator[OutboxWrite]:
        """Cover one daemon write, then ask for a scan if a row may wait for its return.

        The request comes before the write stops counting as active, so no timer scan
        can find the row between the two.
        """

        write, uncertain = OutboxWrite(), False
        with self._lock:
            self._writing += 1
            self._entered += 1
        try:
            yield write
        except BaseException as error:
            refused = isinstance(error, PacError) and error.code != "PAC_GRAPH_PENDING"
            uncertain = not write.committed and not refused
            raise
        finally:
            if uncertain:
                with self._lock:
                    self._uncertain_scans = _UNCERTAIN_SCANS
            if uncertain or (write.committed and not write.settled):
                self.rows_written()
            with self._lock:
                self._writing -= 1

    def rows_written(self) -> None:
        with self._lock:
            self._request_locked()

    def attempted(self, request_id: str, *, settled: bool) -> None:
        """Record the end of one attempt; an unsettled row is not due for a second."""

        with self._lock:
            if settled:
                self._retry_at.pop(request_id, None)
            else:
                self._retry_at[request_id] = monotonic() + _RETRY_SECONDS

    def _timer_due(self, command: object) -> None:
        with self._lock:
            if isinstance(command, OutboxScanDue) and command.token == self._token:
                self._request_locked(by_timer=True)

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
            elif not self._stopping.is_set():
                self._armed = self._timers.send_after(
                    self._timer.handle, delay, OutboxScanDue(self._token)
                )
        return AdmissionResult.ACCEPTED

    def _disarm_locked(self) -> None:
        self._token += 1
        armed, self._armed = self._armed, None
        if armed is not None:
            self._timers.cancel_after(armed)

    def _scan(self, by_timer: bool) -> float:
        """Return the due rows of one page; the result is the time until the next scan.

        ``_left_behind`` stays set unless the scan reaches its end.
        """

        with self._lock:
            explained = self._left_behind or self._writing > 0 or self._uncertain_scans > 0
            self._left_behind = True
            entered = self._entered
            if by_timer and self._uncertain_scans:
                self._uncertain_scans -= 1
            now = monotonic()
            self._retry_at = {key: at for key, at in self._retry_at.items() if at > now}
        try:
            rows = self._pending_rows()
        except (OSError, sqlite3.Error):
            self._log(
                "warn", "pac", "workflow.remote_returns_deferred",
                reason="database unavailable",
            )
            return _RETRY_SECONDS
        with self._lock:
            explained = explained or self._again or self._entered != entered
        settled = unfinished = left_new = 0
        waiting: list[float] = []
        for request_id, attempted_at in rows:
            if self._stopping.is_set():
                return _RETRY_SECONDS
            with self._lock:
                retry_at = self._retry_at.get(request_id, 0.0)
            if retry_at > monotonic():
                waiting.append(retry_at)
                left_new += not attempted_at
                continue
            try:
                done = self._flush(request_id)["returnState"] != "pending"
            except Exception:
                done = False
                left_new += not attempted_at
            settled += done
            unfinished += not done
        full = len(rows) == _PAGE
        more = full and not rows[-1][1]
        if by_timer and not explained:
            self._report(sum(not attempted_at for _request, attempted_at in rows))
        with self._lock:
            self._left_behind = more or left_new > 0
            soon = full or unfinished > 0 or self._uncertain_scans > 0
        if more and settled:
            return 0.0
        now = monotonic()
        delays = [max(0.0, at - now) for at in waiting]
        return min([_RETRY_SECONDS if soon else _FALLBACK_SECONDS, *delays])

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
        deadline = monotonic() + max(0.0, timeout)
        with self._lock:
            self._disarm_locked()
        return (
            self._lane.close(timeout)
            and self._timer.drain(max(0.0, deadline - monotonic())).complete
        )
