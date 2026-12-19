"""Bounded, redacted harness startup diagnostics.

Moved to mobe.core.runtime.ports.harness.diagnostics; re-exported here for
existing runtime callers.
"""

from __future__ import annotations

from mobe.core.runtime.ports.interface import (
    STDERR_TAIL_BYTES as STDERR_TAIL_BYTES,
    STDERR_TAIL_LINES as STDERR_TAIL_LINES,
    STDERR_TRUNCATION_MARKER as STDERR_TRUNCATION_MARKER,
    HarnessStartError as HarnessStartError,
    summarize_stderr as summarize_stderr,
)

__all__ = [
    "STDERR_TAIL_BYTES",
    "STDERR_TAIL_LINES",
    "STDERR_TRUNCATION_MARKER",
    "HarnessStartError",
    "summarize_stderr",
]
