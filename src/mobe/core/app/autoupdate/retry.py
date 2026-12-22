"""Daemon-owned retry journal. All disk operations run outside actor turns."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from mobe.kernel import ProcessFileLock, atomic_json_write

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


def _local_time(value: Any, reference: datetime) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is not None:
        return moment.astimezone(reference.tzinfo) if reference.tzinfo else moment.astimezone().replace(tzinfo=None)
    return moment.replace(tzinfo=reference.tzinfo)


class RetryJournal:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.path = directory / "autoupdate-schedule.json"

    @contextmanager
    def locked(self) -> Iterator[dict[str, Any]]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with ProcessFileLock(self.directory / "autoupdate-schedule.lock") as lock:
            lock.acquire(1.0)
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                state = {"revision": 0}
            if not isinstance(state, dict) or not isinstance(state.get("revision"), int):
                raise ValueError("invalid auto-update schedule record")
            yield state

    def _write(self, state: dict[str, Any]) -> None:
        state["revision"] += 1
        atomic_json_write(self.path, state)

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

    def observe(self, enabled: bool, now: datetime, *, recover: bool = False) -> RetryView:
        if not self.path.exists():
            return self._view({"revision": 0}, now)
        with self.locked() as state:
            changed = False
            attempt = state.get("attempt")
            active = attempt and attempt["finishedAt"] is None
            if not enabled and attempt and active and not attempt.get("cancelled"):
                attempt["cancelled"] = True
                changed = True
            retry = state.get("retry")
            if retry and (not enabled or now >= _local_time(retry["expiresAt"], now)):
                state.pop("retry")
                changed = True
            if recover and active:
                self._settle(state, now, result_missing=True, recovering=True)
                changed = True
            if changed:
                self._write(state)
            return self._view(state, now)

    def begin(self, trigger: str, now: datetime, next_slot: datetime) -> str | None:
        with self.locked() as state:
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
            return run_id

    def finish(self, run_id: str, now: datetime, *, enabled: bool, result_missing: bool) -> RetryView:
        with self.locked() as state:
            attempt = state.get("attempt")
            if attempt and attempt["runId"] == run_id and attempt["finishedAt"] is None:
                if not enabled:
                    state.pop("retry", None)
                    attempt["cancelled"] = True
                self._settle(state, now, result_missing=result_missing)
                self._write(state)
            return self._view(state, now)

    def _settle(self, state: dict[str, Any], now: datetime, *, result_missing: bool, recovering: bool = False) -> None:
        from . import _write_last_run, read_last_run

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
                _write_last_run(self.directory, record)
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
            first = _local_time(record["at"], now)
        at = first + _RETRY_DELAYS[count]
        expires_at = _local_time(attempt["expiresAt"], now)
        if max(at, now) < expires_at:
            state["retry"] = {
                "at": at.isoformat(), "count": count + 1,
                "firstFailedAt": first.isoformat(), "expiresAt": expires_at.isoformat(),
            }
