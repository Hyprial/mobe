# Decision record (manysys/ipc/foreign/windows, 2026-12-24):
# - Pure-Python Windows foreign named-pipe client logic behind the small
#   Win32ForeignPipeApi seam so all validation, ownership checks, timeout loops,
#   and concurrent close/read settlement can be unit-tested on POSIX hosts.
# - Only local `\\.\pipe\<leaf>` endpoints (length <= 256, single segment, no
#   remote SMB host) are accepted.
# - Ownership verification is fail-closed on the open pipe handle:
#   (1) GetNamedPipeServerProcessId -> OpenProcess -> OpenProcessToken(TokenUser)
#       must equal the current process TokenUser SID, defeating cross-user pipe
#       squatters even if a squatter forged a DACL naming only the victim; and
#   (2) GetSecurityInfo(..., SE_KERNEL_OBJECT, DACL_SECURITY_INFORMATION) must
#       contain a non-empty DACL of ACCESS_ALLOWED_ACE entries restricted to the
#       current user SID and optional LOCAL_SYSTEM (S-1-5-18, matching hc 0.1.22
#       SDDL `D:P(A;;GA;;;SY)(A;;GA;;;{sid})S:(ML;;NRNW;;;{level})`), with
#       active read+write rights granted to the current user.
# - ForeignPipeStream coordinates concurrent recv/sendall and close() via a
#   Condition (_active_io and _cancelling refcounts plus post-start _closing
#   cancellation) so close() from another thread wakes blocked overlapped reads
#   and waits for settlement before closing the Win32 handle without raising
#   BlockingIOError.
"""Windows foreign named-pipe connector and overlapped stream behind a seam."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import errno
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Protocol

from mobe.kernel.impl.manysys.ipc.streams import LocalIpcStream

__all__ = [
    "ForeignPipeStream",
    "Win32CallError",
    "Win32ForeignPipeApi",
    "connect_windows_foreign_pipe",
    "validate_windows_pipe_endpoint",
    "verify_pipe_server_owner",
]

_PIPE_PREFIX = "\\\\.\\pipe\\"
_MAX_WINDOWS_PIPE_PATH = 256
_LOCAL_SYSTEM_SID = "S-1-5-18"
_ACCESS_ALLOWED_ACE_TYPE = 0
_INHERIT_ONLY_ACE = 0x8
_PIPE_READ_MASK = 0x1 | 0x80000000 | 0x10000000
_PIPE_WRITE_MASK = 0x2 | 0x40000000 | 0x10000000
_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5
_ERROR_PIPE_BUSY = 231
_ERROR_OPERATION_ABORTED = 995
_BROKEN_PIPE_WINERRORS = frozenset({109, 232, 233})
_PIPE_BUSY_RETRY_SECONDS = 0.01


class Win32CallError(Exception):
    """Platform-neutral representation of a Win32 error code across the seam."""

    def __init__(self, winerror: int, message: str = "") -> None:
        self.winerror = int(winerror)
        self.message = message or f"winerror {self.winerror}"
        super().__init__(self.message)


class Win32ForeignPipeApi(Protocol):
    """Minimal OS seam for opening, verifying, and streaming a Windows named pipe."""

    def open_pipe(self, name: str) -> Any: ...

    def close_handle(self, handle: Any) -> None: ...

    def current_user_sid(self) -> str: ...

    def pipe_server_user_sid(self, handle: Any) -> str: ...

    def pipe_dacl_aces(
        self, handle: Any
    ) -> tuple[tuple[int, int, int, str], ...] | None: ...

    def create_overlapped(self) -> Any: ...

    def close_overlapped(self, operation: Any) -> None: ...

    def start_read(self, handle: Any, size: int, operation: Any) -> Any: ...

    def start_write(self, handle: Any, data: bytes, operation: Any) -> None: ...

    def wait_overlapped(self, operation: Any, timeout: float | None) -> bool: ...

    def finish_overlapped(self, handle: Any, operation: Any) -> int: ...

    def cancel_io(self, handle: Any) -> None: ...

    def peek_connected(self, handle: Any) -> bool: ...


def _validate_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout < 0
    ):
        raise ValueError("timeout must be a non-negative finite number")
    return float(timeout)


def validate_windows_pipe_endpoint(endpoint: Path | str) -> str:
    """Validate and canonicalize a local ``\\\\.\\pipe\\<name>`` endpoint."""
    if not isinstance(endpoint, (str, os.PathLike)):
        raise OSError(errno.EINVAL, "invalid local Windows named pipe endpoint")
    raw = os.fspath(endpoint)
    if (
        not isinstance(raw, str)
        or not raw
        or len(raw) > _MAX_WINDOWS_PIPE_PATH
        or "\x00" in raw
        or raw[: len(_PIPE_PREFIX)].lower() != _PIPE_PREFIX
    ):
        raise OSError(errno.EINVAL, "invalid local Windows named pipe endpoint")
    leaf = raw[len(_PIPE_PREFIX) :]
    if not leaf or leaf in {".", ".."} or "\\" in leaf or "/" in leaf:
        raise OSError(errno.EINVAL, "invalid local Windows named pipe endpoint")
    return _PIPE_PREFIX + leaf


def verify_pipe_server_owner(handle: Any, api: Win32ForeignPipeApi) -> None:
    """Verify on ``handle`` that the pipe server process and DACL belong to the current user."""
    try:
        current_sid = api.current_user_sid()
        server_sid = api.pipe_server_user_sid(handle)
    except (Win32CallError, OSError) as error:
        raise PermissionError(
            errno.EACCES, "cannot verify named pipe server owner"
        ) from error
    if (
        not isinstance(current_sid, str)
        or not current_sid.startswith("S-1-")
        or server_sid != current_sid
    ):
        raise PermissionError(
            errno.EACCES, "named pipe server belongs to another user"
        )
    try:
        aces = api.pipe_dacl_aces(handle)
    except (Win32CallError, OSError) as error:
        raise PermissionError(
            errno.EACCES, "cannot inspect named pipe DACL"
        ) from error
    if not aces:
        raise PermissionError(
            errno.EACCES, "named pipe has an unsafe empty or null DACL"
        )
    allowed_trustees = {current_sid, _LOCAL_SYSTEM_SID}
    granted_read = False
    granted_write = False
    for ace_type, ace_flags, access_mask, trustee_sid in aces:
        if ace_type != _ACCESS_ALLOWED_ACE_TYPE or trustee_sid not in allowed_trustees:
            raise PermissionError(
                errno.EACCES, "named pipe DACL grants an untrusted principal"
            )
        if trustee_sid == current_sid and not (ace_flags & _INHERIT_ONLY_ACE):
            if access_mask & _PIPE_READ_MASK:
                granted_read = True
            if access_mask & _PIPE_WRITE_MASK:
                granted_write = True
    if not (granted_read and granted_write):
        raise PermissionError(
            errno.EACCES,
            "named pipe DACL does not grant current user read and write access",
        )


class ForeignPipeStream:
    """Overlapped byte-stream transport over a verified foreign Windows named pipe."""

    def __init__(
        self,
        handle: Any,
        api: Win32ForeignPipeApi,
        *,
        clock: Any | None = None,
    ) -> None:
        self._handle: Any | None = handle
        self._api = api
        self._clock = time if clock is None else clock
        self._timeout: float | None = None
        self._cond = threading.Condition()
        self._active_io = 0
        self._cancelling = 0
        self._closing = False
        self._closed = False

    def settimeout(self, timeout: float | None) -> None:
        if timeout is not None:
            _validate_timeout(timeout)
        self._timeout = None if timeout is None else float(timeout)

    @contextmanager
    def _pin_handle(self) -> Iterator[Any]:
        with self._cond:
            if self._closing or self._closed or self._handle is None:
                raise OSError(errno.EBADF, "named pipe is closed")
            handle = self._handle
            self._active_io += 1
        try:
            yield handle
        finally:
            with self._cond:
                self._active_io -= 1
                if self._active_io == 0:
                    self._cond.notify_all()

    def _safe_cancel(self, handle: Any) -> None:
        try:
            self._api.cancel_io(handle)
        except (Win32CallError, OSError):
            pass

    def peer_disconnected(self) -> bool:
        try:
            with self._pin_handle() as handle:
                return not self._api.peek_connected(handle)
        except OSError:
            return True

    def recv(self, size: int) -> bytes:
        if size <= 0:
            return b""
        with self._pin_handle() as handle:
            operation = self._api.create_overlapped()
            settled = False
            try:
                try:
                    buffer = self._api.start_read(handle, size, operation)
                except Win32CallError as error:
                    settled = True
                    if error.winerror in _BROKEN_PIPE_WINERRORS:
                        return b""
                    raise OSError(
                        error.winerror, f"named pipe read failed: {error.message}"
                    ) from error
                with self._cond:
                    closing = self._closing
                if closing:
                    self._safe_cancel(handle)
                signaled = self._api.wait_overlapped(operation, self._timeout)
                timed_out = not signaled
                if timed_out:
                    self._safe_cancel(handle)
                try:
                    count = self._api.finish_overlapped(handle, operation)
                    settled = True
                except Win32CallError as error:
                    settled = True
                    if error.winerror in _BROKEN_PIPE_WINERRORS:
                        return b""
                    if error.winerror == _ERROR_OPERATION_ABORTED:
                        with self._cond:
                            was_closing = self._closing
                        if timed_out and not was_closing:
                            raise TimeoutError("named pipe read timed out") from error
                        return b""
                    raise OSError(
                        error.winerror, f"named pipe read failed: {error.message}"
                    ) from error
                return bytes(memoryview(buffer)[:count])
            finally:
                if not settled:
                    self._safe_cancel(handle)
                    try:
                        self._api.finish_overlapped(handle, operation)
                    except (Win32CallError, OSError):
                        pass
                self._api.close_overlapped(operation)

    def _write_once(
        self, handle: Any, payload: bytes, timeout: float | None
    ) -> int:
        operation = self._api.create_overlapped()
        settled = False
        try:
            try:
                self._api.start_write(handle, payload, operation)
            except Win32CallError as error:
                settled = True
                raise OSError(
                    error.winerror, f"named pipe write failed: {error.message}"
                ) from error
            with self._cond:
                closing = self._closing
            if closing:
                self._safe_cancel(handle)
            signaled = self._api.wait_overlapped(operation, timeout)
            timed_out = not signaled
            if timed_out:
                self._safe_cancel(handle)
            try:
                count = self._api.finish_overlapped(handle, operation)
                settled = True
            except Win32CallError as error:
                settled = True
                if error.winerror == _ERROR_OPERATION_ABORTED:
                    with self._cond:
                        was_closing = self._closing
                    if timed_out and not was_closing:
                        raise TimeoutError("named pipe write timed out") from error
                    raise OSError(errno.EBADF, "named pipe is closed") from error
                raise OSError(
                    error.winerror, f"named pipe write failed: {error.message}"
                ) from error
            if count <= 0:
                raise BrokenPipeError("named pipe wrote zero bytes")
            if count > len(payload):
                raise OSError("named pipe returned an invalid write count")
            return count
        finally:
            if not settled:
                self._safe_cancel(handle)
                try:
                    self._api.finish_overlapped(handle, operation)
                except (Win32CallError, OSError):
                    pass
            self._api.close_overlapped(operation)

    def send(self, data: bytes | bytearray | memoryview) -> int:
        payload = bytes(data)
        if not payload:
            return 0
        with self._pin_handle() as handle:
            return self._write_once(handle, payload, self._timeout)

    def sendall(self, data: bytes | bytearray | memoryview) -> None:
        remaining_bytes = memoryview(bytes(data))
        if not remaining_bytes:
            return
        timeout = self._timeout
        deadline = None if timeout is None else self._clock.monotonic() + timeout
        with self._pin_handle() as handle:
            offset = 0
            while offset < len(remaining_bytes):
                budget = (
                    None
                    if deadline is None
                    else deadline - self._clock.monotonic()
                )
                if budget is not None and budget <= 0:
                    raise TimeoutError("named pipe write timed out")
                written = self._write_once(
                    handle, bytes(remaining_bytes[offset:]), budget
                )
                offset += written

    def shutdown(self, _how: int) -> None:
        with self._cond:
            handle = self._handle
            if self._closed or handle is None:
                return
            self._cancelling += 1
        try:
            self._safe_cancel(handle)
        finally:
            with self._cond:
                self._cancelling -= 1
                self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            was_closing = self._closing
            self._closing = True
            handle = self._handle
            need_cancel = (
                not was_closing and handle is not None and self._active_io > 0
            )
            if need_cancel:
                self._cancelling += 1
        if need_cancel:
            try:
                self._safe_cancel(handle)
            finally:
                with self._cond:
                    self._cancelling -= 1
                    self._cond.notify_all()
        with self._cond:
            while self._active_io > 0 or self._cancelling > 0:
                self._cond.wait()
            if self._closed:
                return
            handle = self._handle
            self._handle = None
            self._closed = True
            self._cond.notify_all()
        if handle is not None:
            self._api.close_handle(handle)


def connect_windows_foreign_pipe(
    endpoint: Path | str,
    timeout: float,
    *,
    clock: Any | None = None,
    api: Win32ForeignPipeApi | None = None,
) -> LocalIpcStream:
    """Connect to a current-user foreign Windows named pipe within ``timeout``."""
    budget = _validate_timeout(timeout)
    pipe_name = validate_windows_pipe_endpoint(endpoint)
    if api is None:
        from mobe.kernel.impl.manysys.ipc.foreign.win32_api import (
            load_win32_pipe_api,
        )

        api = load_win32_pipe_api()
    active = time if clock is None else clock
    deadline = active.monotonic() + budget
    while True:
        try:
            handle = api.open_pipe(pipe_name)
            break
        except Win32CallError as error:
            if error.winerror == _ERROR_FILE_NOT_FOUND:
                raise FileNotFoundError(
                    errno.ENOENT, "named pipe not found", pipe_name
                ) from error
            if error.winerror == _ERROR_ACCESS_DENIED:
                raise PermissionError(
                    errno.EACCES, "named pipe access denied", pipe_name
                ) from error
            if error.winerror != _ERROR_PIPE_BUSY:
                raise OSError(
                    error.winerror,
                    f"named pipe connect failed: {error.message}",
                ) from error
            remaining = deadline - active.monotonic()
            if remaining <= 0:
                raise TimeoutError("named pipe connect timed out") from error
            active.sleep(min(_PIPE_BUSY_RETRY_SECONDS, remaining))
    try:
        verify_pipe_server_owner(handle, api)
        stream = ForeignPipeStream(handle, api, clock=active)
        stream.settimeout(max(0.0, deadline - active.monotonic()))
        return LocalIpcStream(stream)
    except BaseException:
        api.close_handle(handle)
        raise
