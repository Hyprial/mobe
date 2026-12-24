"""Bounded observation only: no new deadline and no retry decisions."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import time

from mobe.core.runtime.ports.interface import summarize_stderr


def report_wait(logger, stage: str, elapsed: float) -> None:
    if logger is not None:
        with suppress(OSError):
            logger.info("worker.readiness.waiting", stage=stage, elapsedSeconds=round(elapsed, 3))


async def observe_readiness(awaitable, *, logger, stage: str):
    started = time.monotonic()
    report_wait(logger, stage, 0)

    async def diagnostic():
        for delay in (10, 20, 30):
            await asyncio.sleep(delay)
            report_wait(logger, stage, time.monotonic() - started)

    observer = asyncio.create_task(diagnostic())
    try:
        return await awaitable
    finally:
        observer.cancel()
        with suppress(asyncio.CancelledError):
            await observer


_STARTUP_STDERR_TAIL_LINES = 32
_STARTUP_STDERR_TAIL_BYTES = 16 * 1024


def startup_stderr_tail(raw: bytes) -> str:
    """Larger stderr budget for startup timeouts and unexpected worker exits.

    A rate-limit error body the CLI kept retrying against must not be
    truncated away from the explaining line.
    """

    return summarize_stderr(
        raw,
        max_lines=_STARTUP_STDERR_TAIL_LINES,
        max_bytes=_STARTUP_STDERR_TAIL_BYTES,
    )
