"""Wire form of the page entry: the handshake connection and the envelope of a call.

A page call carries ``version`` 2.  A daemon that does not know pages checks only that
``version`` is 1 and ignores other fields, so this number makes it refuse the call instead
of running it as an ordinary local request.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from mobe.kernel import DaemonRequestError, ipc_errors

from .sessions import PageSession, PageSessions

PAGE_VERSION = 2
OPEN_METHOD = "page.open"
WINDOW_POLL_SECONDS = 1.0
REPLY_DRAIN_SECONDS = 5.0


class _Stream(Protocol):
    def settimeout(self, timeout: float | None) -> None: ...
    def recv(self, size: int) -> bytes: ...


def page_request(line: bytes) -> dict[str, Any] | None:
    """The request when it belongs to the page entry, else ``None``."""

    if b'"page' not in line:
        return None
    try:
        request = json.loads(line)
    except (RecursionError, ValueError):
        return None
    if not isinstance(request, dict):
        return None
    return request if request.get("method") == OPEN_METHOD or "page" in request else None


def page_params(request: Mapping[str, Any], version: int) -> tuple[str, dict[str, Any]]:
    keys = {"version", "id", "method", "params"} | ({"page"} if version == PAGE_VERSION else set())
    if type(request.get("version")) is not int or request["version"] != version:
        raise DaemonRequestError(ipc_errors.VERSION_MISMATCH, "unsupported daemon IPC version")
    name, params = request.get("method"), request.get("params", {})
    if set(request) - keys or not isinstance(name, str) or not name or not isinstance(params, dict):
        raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "invalid page request")
    return name, params


def page_reply(request: Mapping[str, Any], version: int, answer: Callable[[], Any]) -> dict[str, Any]:
    envelope = {"version": version, "id": request.get("id")}
    try:
        return {**envelope, "result": answer()}
    except (NameError, ImportError):
        raise
    except Exception as error:  # noqa: BLE001 - stable daemon error boundary
        failure = {"code": str(getattr(error, "code", ipc_errors.DAEMON_ERROR)), "message": str(error)}
        data = getattr(error, "data", None)
        return {**envelope, "error": failure if data is None else {**failure, "data": data}}


def hold_window(
    connection: _Stream, session: PageSession, sessions: PageSessions, *, stopping: Callable[[], bool],
) -> None:
    """Keep the session while its connection lives; let admitted calls answer before closing."""

    connection.settimeout(WINDOW_POLL_SECONDS)
    try:
        while not session.ended.is_set() and not stopping():
            started = time.monotonic()
            try:
                connection.recv(1)
            except TimeoutError:
                if time.monotonic() - started < WINDOW_POLL_SECONDS / 2:
                    session.ended.wait(WINDOW_POLL_SECONDS)
                continue
            except OSError:
                pass
            return
        sessions.end(session)
        sessions.drain(session, REPLY_DRAIN_SECONDS)
    finally:
        sessions.end(session)


__all__ = ["OPEN_METHOD", "PAGE_VERSION", "hold_window", "page_params", "page_reply", "page_request"]
