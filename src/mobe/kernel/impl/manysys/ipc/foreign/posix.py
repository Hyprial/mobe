# Decision record (manysys/ipc/foreign/posix, 2026-12-24):
# - Connects to a foreign AF_UNIX SOCK_STREAM endpoint with deadline-bounded
#   EAGAIN/EWOULDBLOCK backlog retries and verifies on the connected socket
#   descriptor that the listening peer's effective UID equals os.geteuid().
"""POSIX AF_UNIX connector for foreign current-user byte-stream endpoints."""

from __future__ import annotations

import errno
import math
import os
from pathlib import Path
import socket
import time
from typing import Any

from mobe.kernel.impl.manysys.ipc.posix import read_peer_uid
from mobe.kernel.impl.manysys.ipc.streams import LocalIpcStream

__all__ = ["connect_posix_foreign_socket"]

_CONNECT_BACKLOG_ERRNOS = frozenset({errno.EAGAIN, errno.EWOULDBLOCK})
_CONNECT_BACKLOG_RETRY_INTERVAL = 0.01


def _validate_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout < 0
    ):
        raise ValueError("timeout must be a non-negative finite number")
    return float(timeout)


def _validate_unix_endpoint(endpoint: Path | str) -> str:
    if not isinstance(endpoint, (str, os.PathLike)):
        raise OSError(errno.EINVAL, "invalid local Unix socket endpoint")
    raw = os.fspath(endpoint)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise OSError(errno.EINVAL, "invalid local Unix socket endpoint")
    return raw


def _verify_posix_server_uid(connection: socket.socket) -> None:
    try:
        peer_uid = read_peer_uid(connection)
    except OSError as error:
        raise PermissionError(
            errno.EACCES, "cannot verify Unix socket peer owner"
        ) from error
    if peer_uid is None:
        raise PermissionError(
            errno.EACCES, "Unix socket peer owner is unavailable"
        )
    if peer_uid != os.geteuid():
        raise PermissionError(
            errno.EACCES, "Unix socket server belongs to another user"
        )


def connect_posix_foreign_socket(
    endpoint: Path | str,
    timeout: float,
    *,
    clock: Any | None = None,
) -> LocalIpcStream:
    """Connect to a current-user AF_UNIX stream socket within ``timeout``."""
    budget = _validate_timeout(timeout)
    address = _validate_unix_endpoint(endpoint)
    if not hasattr(socket, "AF_UNIX"):
        raise OSError(
            errno.EAFNOSUPPORT, "AF_UNIX sockets are unavailable on this platform"
        )
    active = time if clock is None else clock
    deadline = active.monotonic() + budget
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        while True:
            remaining = max(0.0, deadline - active.monotonic())
            client.settimeout(remaining)
            try:
                client.connect(address)
                break
            except TimeoutError:
                raise
            except OSError as error:
                if error.errno in _CONNECT_BACKLOG_ERRNOS:
                    remaining = deadline - active.monotonic()
                    if remaining > 0:
                        active.sleep(
                            min(_CONNECT_BACKLOG_RETRY_INTERVAL, remaining)
                        )
                        continue
                    raise TimeoutError(
                        "local Unix socket connect timed out"
                    ) from error
                raise
        _verify_posix_server_uid(client)
        client.settimeout(max(0.0, deadline - active.monotonic()))
        return LocalIpcStream(client)
    except BaseException:
        client.close()
        raise
