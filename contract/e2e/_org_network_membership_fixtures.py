"""Run-scoped device homes and authorization pacing for protected E2E-034."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Condition
from typing import Any

DEVICE_FLOW_LIMIT = 5
DEVICE_FLOW_WINDOW_SECONDS = 600
DEVICE_FLOW_SPACING_SECONDS = 1.0


class DeviceFlowPacer:
    """Leave a full idle window after the last flow in each BetterAuth bucket."""

    def __init__(self) -> None:
        self._changed = Condition()
        self._started = 0
        self.total_started = 0
        self._in_flight = 0
        self._next_start = 0.0
        self._last_finished = 0.0

    @contextmanager
    def slot(self) -> Iterator[None]:
        with self._changed:
            while self._started == DEVICE_FLOW_LIMIT and self._in_flight:
                self._changed.wait()
            if self._started == DEVICE_FLOW_LIMIT:
                self._next_start = max(
                    self._next_start, self._last_finished + DEVICE_FLOW_WINDOW_SECONDS + 1,
                )
                self._started = 0
            delay = self._next_start - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._started += 1
            self.total_started += 1
            self._in_flight += 1
            self._next_start = time.monotonic() + DEVICE_FLOW_SPACING_SECONDS
        try:
            yield
        finally:
            with self._changed:
                self._in_flight -= 1
                self._last_finished = time.monotonic()
                self._changed.notify_all()


class StagingFixtureRun:
    """Keep successful logins bound to their account and exact disposable home."""

    def __init__(self) -> None:
        self.pacer = DeviceFlowPacer()
        self.attempted: set[Path] = set()
        self.identities: dict[Path, Any] = {}
        self.login_windows: dict[Path, tuple[float, float]] = {}
        self.reused_homes: set[Path] = set()
        self.pending_clean_checks: set[Path] = set()
        self.creator_default_hidden: bool | None = None


_active_run: StagingFixtureRun | None = None


@contextmanager
def staging_fixture_run() -> Iterator[StagingFixtureRun]:
    global _active_run
    if _active_run is not None:
        raise RuntimeError("staging fixture run is already active")
    run = StagingFixtureRun()
    _active_run = run
    try:
        yield run
    finally:
        _active_run = None


def active_fixture_run() -> StagingFixtureRun | None:
    return _active_run


def fixture_home(root: Path, scenario_slot: str, device_slot: str) -> Path:
    """Use the run-owned device home in staging and independent homes in standalone controls."""

    if _active_run is None:
        return root / scenario_slot
    home = root / device_slot
    _active_run.reused_homes.add(home)
    return home


@contextmanager
def staging_device_flow_slot() -> Iterator[None]:
    if _active_run is None:
        yield
        return
    with _active_run.pacer.slot():
        yield
