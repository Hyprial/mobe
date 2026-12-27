# Decision record (manysys/ipc/foreign, 2026-12-24):
# - Connects to a foreign local byte-stream endpoint (such as private hc 0.1.22)
#   that does not use mobe's own windows-pipe-v1 hint-file framing.
# - Dispatches lazily at call time to AF_UNIX on POSIX and to a direct Win32
#   named-pipe client behind Win32ForeignPipeApi on Windows, keeping the
#   post-install import surface of mobe.kernel unchanged.
"""Foreign local byte-stream IPC connection dispatch."""

from __future__ import annotations

import math
from pathlib import Path
import sys
from typing import Any

from mobe.kernel.impl.manysys.ipc.streams import LocalIpcStream

__all__ = ["connect_foreign_local_ipc", "validate_timeout"]


def validate_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout < 0
    ):
        raise ValueError("timeout must be a non-negative finite number")
    return float(timeout)


def connect_foreign_local_ipc(
    endpoint: Path | str,
    timeout: float,
    *,
    clock: Any | None = None,
    win32_api: Any | None = None,
) -> LocalIpcStream:
    """Connect to a foreign current-user local byte-stream endpoint within ``timeout``."""
    budget = validate_timeout(timeout)
    if sys.platform == "win32":
        from mobe.kernel.impl.manysys.ipc.foreign.windows import (
            connect_windows_foreign_pipe,
        )

        return connect_windows_foreign_pipe(
            endpoint, budget, clock=clock, api=win32_api
        )
    from mobe.kernel.impl.manysys.ipc.foreign.posix import (
        connect_posix_foreign_socket,
    )

    return connect_posix_foreign_socket(endpoint, budget, clock=clock)
