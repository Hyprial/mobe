"""Bounded, redacted harness startup diagnostics.

Moved to mobe.core.runtime.ports.harness.diagnostics; re-exported here for
existing runtime callers.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar

from mobe.core.runtime.ports.interface import (
    STDERR_TAIL_BYTES as STDERR_TAIL_BYTES,
    STDERR_TAIL_LINES as STDERR_TAIL_LINES,
    STDERR_TRUNCATION_MARKER as STDERR_TRUNCATION_MARKER,
    HarnessStartError as HarnessStartError,
    summarize_stderr as summarize_stderr,
)

BEFORE_CREATION: ContextVar[Callable[[], None]] = ContextVar("before_creation", default=lambda: None)

__all__ = [
    "BEFORE_CREATION",
    "STDERR_TAIL_BYTES",
    "STDERR_TAIL_LINES",
    "STDERR_TRUNCATION_MARKER",
    "HarnessStartError",
    "summarize_stderr",
]
