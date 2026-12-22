"""Daemon-owned retry journal. All disk operations run outside actor turns."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any, TypeGuard
from uuid import uuid4

from mobe.kernel import FileLockBusy, ProcessFileLock, atomic_json_write

UPGRADE_INTERRUPTED = "UPGRADE_INTERRUPTED"
_RETRY_CODES = frozenset({"UPGRADE_CHECK_FAILED", "UPGRADE_FAILED", UPGRADE_INTERRUPTED})
_RETRY_DELAYS = (timedelta(minutes=15), timedelta(hours=1))


@dataclass(frozen=True, slots=True)
class RetryView:
    revision: int
    retry_at: datetime | None
    last_run: bytes
    started_at: datetime | None
    trigger: str | None


def _local_time(value: str, reference: datetime) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is not None:
        return moment.astimezone(reference.tzinfo) if reference.tzinfo else moment.astimezone().replace(tzinfo=None)
    return moment.replace(tzinfo=reference.tzinfo)


def _valid_record(state: object, reference: datetime) -> TypeGuard[dict[str, Any]]:
    """Check every field that the reader consumes and allow future fields."""
    if not isinstance(state, dict) or type(state.get("revision")) is not int or state["revision"] < 0:
        return False
    try:
        if "attempt" in state:
            attempt = state["attempt"]
            trigger = attempt["trigger"]
            count = attempt["retryCount"]
            if (
                not isinstance(attempt["runId"], str) or not attempt["runId"]
                or not isinstance(trigger, str) or not trigger
                or type(count) is not int or not 0 <= count <= len(_RETRY_DELAYS)
                or not isinstance(attempt.get("cancelled", False), bool)
            ):
                return False
            _local_time(attempt["startedAt"], reference)
            if attempt["finishedAt"] is not None:
                _local_time(attempt["finishedAt"], reference)
            if trigger in {"schedule", "retry"}:
                _local_time(attempt["expiresAt"], reference)
            if trigger == "retry" or "firstFailedAt" in attempt:
                _local_time(attempt["firstFailedAt"], reference)
        if "retry" in state:
            retry = state["retry"]
            count = retry["count"]
            if type(count) is not int or not 1 <= count <= len(_RETRY_DELAYS):
                return False
            for key in ("at", "firstFailedAt", "expiresAt"):
                _local_time(retry[key], reference)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return True


class RetryJournal:
    def __init__(self, directory: Path, emit: Callable[[str, str], None] | None = None) -> None:
        self.directory = directory
        self.path = directory / "autoupdate-schedule.json"
        self._emit = emit
        self._revision = 0
        self._active_run: str | None = None
        self._cancel_pending = Event()

    @contextmanager
    def locked(self, now: datetime | None = None) -> Iterator[dict[str, Any]]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with ProcessFileLock(self.directory / "autoupdate-schedule.lock") as lock:
            lock.acquire(timeout=1.0)
            yield self._read(now if now is not None else datetime.now(UTC))

    def _read(self, now: datetime) -> dict[str, Any]:
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"revision": self._revision}
        except (ValueError, RecursionError):
            state = None
        if not _valid_record(state, now):
            if self._emit is None:
                logging.getLogger(__name__).warning("autoupdate.schedule.invalid")
            else:
                self._emit("warning", "autoupdate.schedule.invalid")
            self.path.replace(self.path.with_suffix(".invalid"))
            self._revision += 1
            return {"revision": self._revision}
        self._revision = max(self._revision, state["revision"])
        state["revision"] = self._revision
        return state

    def _write(self, state: dict[str, Any]) -> None:
        state["revision"] += 1
        atomic_json_write(self.path, state)
        self._revision = state["revision"]

    def unavailable(self, now: datetime, error: OSError) -> RetryView:
        if self._emit is not None and not isinstance(error, FileLockBusy):
            self._emit("warning", "autoupdate.schedule.unavailable")
        return self._view({"revision": self._revision}, now)

    def _view(self, state: dict[str, Any], now: datetime) -> RetryView:
        from . import read_last_run

        retry, attempt = state.get("retry"), state.get("attempt")
        last_run = read_last_run(self.directory)
        if last_run is not None:
            last_run.pop("runId", None)
        return RetryView(
            state["revision"],
            _local_time(retry["at"], now) if retry else None,
            json.dumps(last_run).encode(),
            _local_time(attempt["startedAt"], now) if attempt else None,
            attempt["trigger"] if attempt else None,
        )

    def _reconcile(self, state: dict[str, Any], now: datetime, *, disabled: bool = False) -> None:
        changed = False
        attempt = state.get("attempt")
        cancel = disabled or self._cancel_pending.is_set()
        retry = state.get("retry")
        if retry and (cancel or now >= _local_time(retry["expiresAt"], now)):
            state.pop("retry")
            changed = True
        if attempt is not None and attempt["finishedAt"] is None:
            if cancel and not attempt.get("cancelled"):
                attempt["cancelled"] = True
                changed = True
            if attempt["runId"] != self._active_run:
                self._settle(state, now, result_missing=True, recovering=True)
                changed = True
        if changed:
            self._write(state)
        if cancel:
            self._cancel_pending.clear()

    def observe(self, enabled: bool, now: datetime) -> RetryView:
        if not enabled:
            self._cancel_pending.set()
        try:
            try:
                self.path.lstat()
            except FileNotFoundError:
                return self._view({"revision": self._revision}, now)
            with self.locked(now) as state:
                self._reconcile(state, now, disabled=not enabled)
                return self._view(state, now)
        except OSError as error:
            return self.unavailable(now, error)

    def begin(self, trigger: str, now: datetime, next_slot: datetime) -> str | None:
        with self.locked(now) as state:
            self._reconcile(state, now)
            previous = state.get("attempt")
            if previous and previous["finishedAt"] is None:
                raise RuntimeError("auto-update run is already recorded as active")
            plan = state.get("retry")
            if trigger == "retry" and (
                not plan or not _local_time(plan["at"], now) <= now < _local_time(plan["expiresAt"], now)
            ):
                return None
            run_id = uuid4().hex
            attempt = {
                "runId": run_id,
                "startedAt": now.isoformat(),
                "trigger": trigger,
                "finishedAt": None,
                "retryCount": 0,
            }
            if trigger == "schedule":
                state.pop("retry", None)
                attempt["expiresAt"] = next_slot.isoformat()
            elif trigger == "retry":
                assert plan is not None
                state.pop("retry")
                attempt.update(
                    retryCount=plan["count"], firstFailedAt=plan["firstFailedAt"],
                    expiresAt=plan["expiresAt"],
                )
            state["attempt"] = attempt
            self._write(state)
            self._active_run = run_id
            return run_id

    def finish(self, run_id: str, now: datetime, *, enabled: bool, result_missing: bool) -> RetryView:
        if not enabled:
            self._cancel_pending.set()
        try:
            with self.locked(now) as state:
                self._reconcile(state, now, disabled=not enabled)
                attempt = state.get("attempt")
                if attempt and attempt["runId"] == run_id and attempt["finishedAt"] is None:
                    self._settle(state, now, result_missing=result_missing)
                    self._write(state)
                return self._view(state, now)
        except OSError as error:
            return self.unavailable(now, error)
        finally:
            self._active_run = None

    def _settle(self, state: dict[str, Any], now: datetime, *, result_missing: bool, recovering: bool = False) -> None:
        from . import LAST_RUN_FILENAME, read_last_run

        attempt = state["attempt"]
        run_id = attempt["runId"]
        record = read_last_run(self.directory) or {}
        if record.get("runId") != run_id:
            record = {}
            if result_missing:
                record = {
                    "ok": False, "at": now.isoformat(), "code": UPGRADE_INTERRUPTED,
                    "error": "upgrade ended before reporting a result", "runId": run_id,
                }
                atomic_json_write(self.directory / LAST_RUN_FILENAME, record)
        attempt["finishedAt"] = now.isoformat()
        count = attempt["retryCount"]
        code = record.get("code")
        if (
            attempt["trigger"] not in {"schedule", "retry"}
            or attempt.get("cancelled")
            or record.get("ok") is not False
            or not isinstance(code, str)
            or code not in _RETRY_CODES
            or count >= len(_RETRY_DELAYS)
        ):
            return
        first = now
        if "firstFailedAt" in attempt:
            first = _local_time(attempt["firstFailedAt"], now)
        elif recovering and isinstance(record.get("at"), str):
            try:
                first = _local_time(record["at"], now)
            except (ValueError, OverflowError):
                pass
        expires_at = _local_time(attempt["expiresAt"], now)
        delay = _RETRY_DELAYS[count]
        if now < expires_at and expires_at - first > delay:
            state["retry"] = {
                "at": (first + delay).isoformat(), "count": count + 1,
                "firstFailedAt": first.isoformat(), "expiresAt": expires_at.isoformat(),
            }
