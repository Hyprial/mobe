# Decision record (manysys/ipc/foreign/windows, 2026-12-24):
# - Pure-Python Windows foreign named-pipe client logic behind the small
#   Win32ForeignPipeApi seam so all validation, ownership checks, timeout loops,
#   and concurrent close/read settlement can be unit-tested on POSIX hosts.
# - Only local `\\.\pipe\<leaf>` endpoints (length <= 256, single segment, no
#   remote SMB host) are accepted.
# - Ownership verification is fail-closed, all on the open pipe handle:
#   (1) the pipe object's owner must be the current TokenUser or this process's
#       own TokenOwner; Administrators counts only when this process is
#       elevated. Windows lets no ordinary process name another account as
#       owner, so this still holds when the server's process number was reused;
#   (2) GetNamedPipeServerProcessId -> OpenProcess -> OpenProcessToken(TokenUser)
#       must equal the current TokenUser SID; and
#   (3) the DACL must be a non-empty list of ACCESS_ALLOWED_ACE entries for only
#       the current user SID and optional LOCAL_SYSTEM (S-1-5-18, matching hc
#       0.1.22 SDDL `D:P(A;;GA;;;SY)(A;;GA;;;{sid})S:(ML;;NRNW;;;{level})`), with
#       active read+write rights granted to the current user.
# - Only a server proven to belong to another account raises
#   ForeignLocalIpcOwnerError. A failed check, or Administrators as owner seen
#   from an unelevated process (possibly the user's own elevated hc), stays a
#   plain PermissionError.
# - Accepted limit: the pipe name is derived from the home path, so another
#   account can take it first and block terminals. Nothing is sent to it.
# - ForeignPipeStream runs one read or write at a time. CancelIoEx can only be
#   aimed at the whole handle here (pywin32 hides the OVERLAPPED address), so a
#   second operation waits its turn within its own time limit; a time-out can
#   then cancel nothing but its own operation.
# - close() and shutdown() set a flag before cancelling, and every operation
#   checks it after starting, so a request that starts late is cancelled too.
# - No wait is unbounded because a cancel failed. A waiting operation looks at the
#   stop flag every _WAIT_SLICE_SECONDS; once stopped or timed out it cancels
#   again and waits at most _CANCEL_WAIT_SECONDS.
# - An operation whose end is not proven is kept alive in _ABANDONED with its
#   event, its buffer and the pipe handle, since the system may still write to
#   them; the stream takes no further operation. The handle is not closed: the
#   documentation does not say that closing ends pending I/O on a pipe. Microsoft
#   describes the opposite, a read that stays outstanding because it holds its own
#   reference (devblogs.microsoft.com/oldnewthing/20210730-00/?p=105501). The WDK
#   asks drivers in general to cancel on IRP_MJ_CLEANUP, but its page for file
#   systems does not. This costs one handle, only after a cancel has failed.
# - An operation counts as running from before its start call until the system
#   reports an error or a result, and its buffer exists before that call. A
#   KeyboardInterrupt around the start or in the waits of the clean-up therefore
#   does not release memory the system may still use. If it lands before the system took
#   the request, the event is never signalled: the clean-up then waits
#   _CANCEL_WAIT_SECONDS and keeps the operation, because the cases look the same here.
# - close() leaves the handle to the last operation that returns if that takes
#   longer than _CANCEL_WAIT_SECONDS. A failed CloseHandle is logged, not raised: it
#   must not hide a result or the reason of a refusal.
"""Windows foreign named-pipe connector and overlapped stream behind a seam."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Protocol

from mobe.kernel.impl.manysys.ipc.foreign import validate_timeout
from mobe.kernel.impl.manysys.ipc.streams import (
    ForeignLocalIpcOwnerError,
    LocalIpcStream,
)

__all__ = [
    "ForeignPipeStream",
    "PipeClientIdentity",
    "Win32CallError",
    "Win32ForeignPipeApi",
    "connect_windows_foreign_pipe",
    "validate_windows_pipe_endpoint",
    "verify_pipe_server_owner",
]

_PIPE_PREFIX = "\\\\.\\pipe\\"
_MAX_WINDOWS_PIPE_PATH = 256
_LOCAL_SYSTEM_SID = "S-1-5-18"
_ADMINISTRATORS_SID = "S-1-5-32-544"
_ACCESS_ALLOWED_ACE_TYPE = 0
_INHERIT_ONLY_ACE = 0x8
_PIPE_READ_MASK = 0x1 | 0x80000000 | 0x10000000
_PIPE_WRITE_MASK = 0x2 | 0x40000000 | 0x10000000
_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5
_ERROR_PIPE_BUSY = 231
_ERROR_OPERATION_ABORTED = 995
_ERROR_IO_INCOMPLETE = 996
_BROKEN_PIPE_WINERRORS = frozenset({109, 232, 233})
_PIPE_BUSY_RETRY_SECONDS = 0.01
_CANCEL_WAIT_SECONDS = 5.0
_WAIT_SLICE_SECONDS = 0.25

_LOG = logging.getLogger(__name__)
_ABANDONED: list[tuple[Any, Any, Any]] = []


class Win32CallError(Exception):
    """Platform-neutral representation of a Win32 error code across the seam."""

    def __init__(self, winerror: int, message: str = "") -> None:
        self.winerror = int(winerror)
        self.message = message or f"winerror {self.winerror}"
        super().__init__(self.message)


class _PipeStopped(OSError):
    """An operation that ended because this stream was closed or shut down."""


@dataclass(frozen=True, slots=True)
class PipeClientIdentity:
    """The accounts this process may see as owner of its own user's pipes."""

    user_sid: str
    owner_sid: str
    elevated: bool


class Win32ForeignPipeApi(Protocol):
    """Minimal OS seam for opening, verifying, and streaming a Windows named pipe."""

    def open_pipe(self, name: str) -> Any: ...

    def close_handle(self, handle: Any) -> None: ...

    def client_identity(self) -> PipeClientIdentity: ...

    def pipe_server_user_sid(self, handle: Any) -> str: ...

    def pipe_security(
        self, handle: Any
    ) -> tuple[str | None, tuple[tuple[int, int, int, str], ...] | None]: ...

    def create_overlapped(self) -> Any: ...

    def close_overlapped(self, operation: Any) -> None: ...

    def create_read_buffer(self, size: int) -> Any: ...

    def start_read(self, handle: Any, buffer: Any, operation: Any) -> None: ...

    def start_write(self, handle: Any, data: bytes, operation: Any) -> None: ...

    def wait_overlapped(self, operation: Any, timeout: float | None) -> bool: ...

    def finish_overlapped(
        self, handle: Any, operation: Any, timeout: float
    ) -> int: ...

    def cancel_io(self, handle: Any) -> None: ...

    def peek_connected(self, handle: Any) -> bool: ...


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


def _verify_object_owner(owner_sid: str | None, identity: PipeClientIdentity) -> None:
    if owner_sid == _ADMINISTRATORS_SID:
        if not identity.elevated:
            raise PermissionError(
                errno.EACCES, "named pipe is owned by Administrators"
            )
        return
    if owner_sid is None:
        raise PermissionError(errno.EACCES, "named pipe has no owner")
    if owner_sid not in {identity.user_sid, identity.owner_sid}:
        raise ForeignLocalIpcOwnerError(
            errno.EACCES, "named pipe object belongs to another user"
        )


def verify_pipe_server_owner(handle: Any, api: Win32ForeignPipeApi) -> None:
    """Verify on ``handle`` that the pipe, its server and its DACL belong to the current user."""
    try:
        identity = api.client_identity()
        owner_sid, aces = api.pipe_security(handle)
    except (Win32CallError, OSError) as error:
        raise PermissionError(
            errno.EACCES, "cannot inspect named pipe owner and DACL"
        ) from error
    current_sid = identity.user_sid
    if not isinstance(current_sid, str) or not current_sid.startswith("S-1-"):
        raise PermissionError(errno.EACCES, "cannot read the current user SID")
    _verify_object_owner(owner_sid, identity)
    try:
        server_sid = api.pipe_server_user_sid(handle)
    except (Win32CallError, OSError) as error:
        raise PermissionError(
            errno.EACCES, "cannot verify named pipe server owner"
        ) from error
    if server_sid != current_sid:
        raise ForeignLocalIpcOwnerError(
            errno.EACCES, "named pipe server belongs to another user"
        )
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


def _close_quietly(what: str, close: Callable[[Any], None], target: Any) -> None:
    try:
        close(target)
    except (Win32CallError, OSError) as error:
        _LOG.warning("cannot close named pipe %s: %s", what, error)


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
        self._users = 0
        self._io_busy = False
        self._closing = False
        self._close_deferred = False
        self._shutdown = False
        self._handle_abandoned = False

    def settimeout(self, timeout: float | None) -> None:
        self._timeout = None if timeout is None else validate_timeout(timeout)

    def _deadline(self) -> float | None:
        timeout = self._timeout
        return None if timeout is None else self._clock.monotonic() + timeout

    def _remaining(self, deadline: float | None) -> float | None:
        return None if deadline is None else max(0.0, deadline - self._clock.monotonic())

    def _stopped(self) -> bool:
        return self._closing or self._shutdown

    @contextmanager
    def _pin_handle(self) -> Iterator[Any]:
        with self._cond:
            if self._closing or self._handle is None:
                raise OSError(errno.EBADF, "named pipe is closed")
            handle = self._handle
            self._users += 1
        try:
            yield handle
        finally:
            self._unpin()

    def _unpin(self) -> None:
        with self._cond:
            self._users -= 1
            self._cond.notify_all()
            last = self._close_deferred and self._users == 0
        if last:
            self._release_handle()

    def _release_handle(self) -> None:
        with self._cond:
            handle, self._handle = self._handle, None
            abandoned = self._handle_abandoned
        if handle is not None and not abandoned:
            _close_quietly("handle", self._api.close_handle, handle)

    @contextmanager
    def _own_io(self, verb: str, deadline: float | None) -> Iterator[Any]:
        with self._pin_handle() as handle:
            with self._cond:
                if not self._cond.wait_for(
                    lambda: self._stopped() or not self._io_busy,
                    self._remaining(deadline),
                ):
                    raise TimeoutError(f"named pipe {verb} timed out")
                if self._stopped():
                    raise _PipeStopped(errno.EBADF, "named pipe is closed")
                self._io_busy = True
            try:
                yield handle
            finally:
                with self._cond:
                    self._io_busy = False
                    self._cond.notify_all()

    def _cancel(self, handle: Any) -> None:
        try:
            self._api.cancel_io(handle)
        except (Win32CallError, OSError) as error:
            _LOG.warning("cannot cancel named pipe I/O: %s", error)

    def _settle(self, handle: Any, operation: Any) -> bool:
        self._cancel(handle)
        try:
            return self._api.wait_overlapped(operation, _CANCEL_WAIT_SECONDS)
        except (Win32CallError, OSError) as error:
            _LOG.warning("cannot wait for cancelled named pipe I/O: %s", error)
            return False

    def _wait(self, operation: Any, deadline: float | None) -> bool:
        """Wait until the operation ends, its time is up or the stream is stopped."""
        while not self._stopped():
            remaining = self._remaining(deadline)
            limit = (
                _WAIT_SLICE_SECONDS
                if remaining is None
                else min(_WAIT_SLICE_SECONDS, remaining)
            )
            if self._api.wait_overlapped(operation, limit):
                return True
            if remaining is not None and remaining <= _WAIT_SLICE_SECONDS:
                return False
        return False

    def _has_result(self, handle: Any, operation: Any) -> bool:
        try:
            self._api.finish_overlapped(handle, operation, 0.0)
        except Win32CallError as error:
            return error.winerror != _ERROR_IO_INCOMPLETE
        return True

    def _transfer(
        self,
        handle: Any,
        verb: str,
        start: Callable[[Any, Any, Any], None],
        buffer: Any,
        deadline: float | None,
    ) -> int:
        """Run one overlapped operation on ``buffer`` to its end and return its count."""
        operation = self._api.create_overlapped()
        pending = False
        timed_out = False
        unsettled = False
        try:
            pending = True
            try:
                start(handle, buffer, operation)
            except Win32CallError:
                pending = False
                raise
            if not self._wait(operation, deadline):
                timed_out = True
                unsettled = not self._settle(handle, operation)
                if unsettled:
                    raise OSError(
                        errno.EIO, f"named pipe {verb} did not end after cancellation"
                    )
            try:
                count = self._api.finish_overlapped(handle, operation, _CANCEL_WAIT_SECONDS)
                pending = False
                return count
            except Win32CallError as error:
                pending = unsettled = error.winerror == _ERROR_IO_INCOMPLETE
                if error.winerror != _ERROR_OPERATION_ABORTED:
                    raise
                if self._stopped():
                    raise _PipeStopped(errno.EBADF, "named pipe is closed") from error
                if timed_out:
                    raise TimeoutError(f"named pipe {verb} timed out") from error
                raise
        finally:
            ended = not pending
            try:
                if pending and not unsettled:
                    ended = self._settle(handle, operation) and self._has_result(
                        handle, operation
                    )
            finally:
                if ended:
                    _close_quietly("event", self._api.close_overlapped, operation)
                else:
                    _ABANDONED.append((handle, operation, buffer))
                    with self._cond:
                        self._shutdown = self._handle_abandoned = True

    def peer_disconnected(self) -> bool:
        try:
            with self._pin_handle() as handle:
                return self._shutdown or not self._api.peek_connected(handle)
        except OSError:
            return True

    def recv(self, size: int) -> bytes:
        if size <= 0:
            return b""
        deadline = self._deadline()
        try:
            with self._own_io("read", deadline) as handle:
                buffer = self._api.create_read_buffer(size)
                count = self._transfer(
                    handle, "read", self._api.start_read, buffer, deadline
                )
                return bytes(memoryview(buffer)[:count])
        except _PipeStopped:
            return b""
        except Win32CallError as error:
            if error.winerror in _BROKEN_PIPE_WINERRORS:
                return b""
            raise OSError(
                error.winerror, f"named pipe read failed: {error.message}"
            ) from error

    def _write_once(self, handle: Any, payload: bytes, deadline: float | None) -> int:
        try:
            count = self._transfer(
                handle, "write", self._api.start_write, payload, deadline
            )
        except Win32CallError as error:
            raise OSError(
                error.winerror, f"named pipe write failed: {error.message}"
            ) from error
        if count <= 0:
            raise BrokenPipeError("named pipe wrote zero bytes")
        if count > len(payload):
            raise OSError("named pipe returned an invalid write count")
        return count

    def send(self, data: bytes | bytearray | memoryview) -> int:
        payload = bytes(data)
        if not payload:
            return 0
        deadline = self._deadline()
        with self._own_io("write", deadline) as handle:
            return self._write_once(handle, payload, deadline)

    def sendall(self, data: bytes | bytearray | memoryview) -> None:
        payload = bytes(data)
        if not payload:
            return
        deadline = self._deadline()
        with self._own_io("write", deadline) as handle:
            offset = 0
            while offset < len(payload):
                if offset and self._remaining(deadline) == 0:
                    raise TimeoutError("named pipe write timed out")
                offset += self._write_once(handle, payload[offset:], deadline)

    def _stop_io(self) -> None:
        with self._cond:
            handle = self._handle if self._io_busy else None
            if handle is not None:
                self._users += 1
            self._cond.notify_all()
        if handle is not None:
            try:
                self._cancel(handle)
            finally:
                self._unpin()

    def shutdown(self, _how: int) -> None:
        """End both directions for good; a pipe cannot close only one."""
        with self._cond:
            if self._closing:
                return
            self._shutdown = True
        self._stop_io()

    def close(self) -> None:
        with self._cond:
            self._closing = True
        self._stop_io()
        with self._cond:
            if not self._cond.wait_for(lambda: self._users == 0, _CANCEL_WAIT_SECONDS):
                self._close_deferred = True
                _LOG.warning("named pipe close is left to an operation that has not ended")
                return
        self._release_handle()


def connect_windows_foreign_pipe(
    endpoint: Path | str,
    timeout: float,
    *,
    clock: Any | None = None,
    api: Win32ForeignPipeApi | None = None,
) -> LocalIpcStream:
    """Connect to a current-user foreign Windows named pipe within ``timeout``."""
    budget = validate_timeout(timeout)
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
        _close_quietly("handle", api.close_handle, handle)
        raise
