"""Wire admission and bounded framing for the dedicated subscription IPC."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any

from mobe.kernel import DaemonRequestError, LocalIpcPeer, current_uid, ipc_errors

METHOD = "daemon.subscribe"
_MAX_FRAME = 4096
_REQUEST_KEYS = {"version", "id", "method", "params", "serverStream"}
_PUBLIC_ERRORS = {
    ipc_errors.CONVERSATION_NOT_MEMBER: "Conversation is not available to this caller",
    ipc_errors.DAEMON_NOT_READY: "Daemon is not ready for this subscription",
    ipc_errors.DAEMON_UNAVAILABLE: "Subscription is temporarily unavailable",
    ipc_errors.INVALID_ARGUMENT: "Invalid subscription request",
    ipc_errors.SENDER_NOT_AUTHENTICATED: "Subscription caller is not authenticated",
    ipc_errors.VERSION_MISMATCH: "Unsupported daemon IPC version",
}


def ipc_request_metadata(line: bytes) -> tuple[object, str | None]:
    try:
        request = json.loads(line)
    except (RecursionError, ValueError):
        return None, None
    if not isinstance(request, dict):
        return None, None
    method = request.get("method")
    return request.get("id"), method if isinstance(method, str) else None


def peer_pid(peer: LocalIpcPeer | None) -> int | None:
    if peer is None or peer.uid_unreadable:
        return None
    if peer.same_user_enforced:
        return peer.pipe_client_pid
    uid = current_uid()
    return peer.pid if uid is not None and peer.uid == uid else None


def local_operator(app: Any, pid: int | None, params: Mapping[str, Any], *, desktop: bool = False) -> bool:
    if pid is None:
        return False
    scope = app._ipc_peer
    previous_pid = getattr(scope, "pid", None)
    try:
        scope.pid = pid
        if desktop:
            from mobe.kernel import manysys

            return app._is_local_operator(params, "ipc", desktop_shell_pid=manysys.desktop_shell_pid())
        return app._is_local_operator(params, "ipc")
    finally:
        scope.pid = previous_pid


def serve_subscription(
    line: bytes, *, pipelined: bool,
    open_subscription: Callable[..., AbstractContextManager[Any]],
    write: Callable[[bytes, Callable[[], bool]], bool],
    cancelled: Callable[[], bool],
) -> None:
    request = json.loads(line)
    request_id = request.get("id")
    envelope = {"version": 1, "id": request_id if isinstance(request_id, str) and len(request_id) <= 256 else None}

    def encode(fields: dict[str, Any]) -> bytes:
        return json.dumps({**envelope, **fields}, separators=(",", ":")).encode("ascii") + b"\n"

    started = False
    try:
        if type(request.get("version")) is not int or request["version"] != 1:
            raise DaemonRequestError(ipc_errors.VERSION_MISMATCH, "Unsupported daemon IPC version")
        if (pipelined or set(request) - {"internal"} != _REQUEST_KEYS or len(line) + 1 > _MAX_FRAME
                or not envelope["id"] or request["serverStream"] is not True
                or request.get("internal", True) is not True):
            raise DaemonRequestError(ipc_errors.INVALID_ARGUMENT, "Expected one dedicated subscription request")
        with open_subscription(request["params"], internal="internal" in request) as subscription:
            while (fields := subscription.next_frame(cancelled)) is not None:
                frame = encode(fields)
                if len(frame) > _MAX_FRAME:
                    break
                started = True
                if not write(frame, subscription.should_abort_write):
                    break
    except (ConnectionError, TimeoutError):
        return
    except Exception as error:
        if started or cancelled():
            return
        code = getattr(error, "code", ipc_errors.DAEMON_ERROR)
        if code not in _PUBLIC_ERRORS:
            code = ipc_errors.DAEMON_UNAVAILABLE
        write(encode({"error": {"code": code, "message": _PUBLIC_ERRORS[code]}}), cancelled)
