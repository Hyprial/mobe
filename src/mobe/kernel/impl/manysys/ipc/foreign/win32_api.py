# Decision record (manysys/ipc/foreign/win32_api, 2026-12-24):
# - Thin Win32 binding adapter implementing Win32ForeignPipeApi with zero
#   import-time Win32 module access so W016 Windows import smoke passes on POSIX.
# - Passes SECURITY_SQOS_PRESENT (0x100000, SecurityAnonymous) to CreateFile so
#   an untrusted pipe server cannot impersonate the client before ownership
#   verification closes the handle.
# - Resolves server ownership via kernel32.GetNamedPipeServerProcessId +
#   win32api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) + TokenUser, and
#   reads the pipe's owner and DACL entries in one win32security.GetSecurityInfo
#   call on the open handle (supporting both pywin32 312 nested ACE tuples and
#   flat 4-tuples).
# - Microsoft documents GetNamedPipeServerProcessId for handles made by
#   CreateNamedPipe; here it gets a CreateFile handle. That worked on a hosted
#   Windows runner (run 51504273402). If it fails, every connection is refused.
# - A pipe is a kernel object, so the object type is SE_KERNEL_OBJECT: Microsoft
#   lists "Pipe" under Kernel Objects (win32/sysinfo/kernel-objects) and says of
#   SE_KERNEL_OBJECT that GetSecurityInfo supports all kernel objects.
#   SE_FILE_OBJECT is described only as "a file or directory".
# - A result is read without waiting. "Incomplete" is retried up to the caller's
#   limit and then reported, so the caller never releases a running operation.
# - A positive wait is rounded up to whole milliseconds: rounded down, a wait
#   shorter than one millisecond would be no wait and end an operation early.
# - Every pywintypes.error crosses the seam as Win32CallError: it is not an
#   OSError, so callers above the seam would not catch it.
"""Lazy Win32 bindings implementing ``Win32ForeignPipeApi``."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import errno
import math
import time
from typing import Any

from mobe.kernel.impl.manysys.ipc.foreign.windows import (
    PipeClientIdentity,
    Win32CallError,
    Win32ForeignPipeApi,
)

__all__ = ["load_win32_pipe_api"]

_SECURITY_SQOS_ANONYMOUS = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_IO_INCOMPLETE = 996
_ERROR_IO_PENDING = 997
_ERROR_NOT_FOUND = 1168


def _ace_fields(ace: Any) -> tuple[int, int, int, Any]:
    if len(ace) == 3 and isinstance(ace[0], tuple):
        (ace_type, ace_flags), access_mask, sid = ace
        return int(ace_type), int(ace_flags), int(access_mask), sid
    ace_type, ace_flags, access_mask, sid = ace[:4]
    return int(ace_type), int(ace_flags), int(access_mask), sid


def _default_kernel32() -> Any:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetNamedPipeServerProcessId.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.ULONG),
    ]
    kernel.GetNamedPipeServerProcessId.restype = wintypes.BOOL
    kernel.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.CancelIoEx.restype = wintypes.BOOL
    return kernel


class _RealWin32ForeignPipeApi:
    def __init__(
        self,
        *,
        pywintypes: Any,
        win32api: Any,
        win32con: Any,
        win32event: Any,
        win32file: Any,
        win32pipe: Any,
        win32security: Any,
        kernel32: Any,
    ) -> None:
        self._pywintypes = pywintypes
        self._win32api = win32api
        self._win32con = win32con
        self._win32event = win32event
        self._win32file = win32file
        self._win32pipe = win32pipe
        self._win32security = win32security
        self._kernel32 = kernel32

    @contextmanager
    def _translated(self) -> Iterator[None]:
        try:
            yield
        except self._pywintypes.error as error:
            raise Win32CallError(int(error.winerror), str(error)) from error

    def open_pipe(self, name: str) -> Any:
        with self._translated():
            return self._win32file.CreateFile(
                name,
                self._win32con.GENERIC_READ | self._win32con.GENERIC_WRITE,
                0,
                None,
                self._win32con.OPEN_EXISTING,
                self._win32file.FILE_FLAG_OVERLAPPED | _SECURITY_SQOS_ANONYMOUS,
                None,
            )

    def close_handle(self, handle: Any) -> None:
        with self._translated():
            handle.Close()

    @contextmanager
    def _process_token(self, process_handle: Any) -> Iterator[Any]:
        with self._translated():
            token = self._win32security.OpenProcessToken(
                process_handle, self._win32con.TOKEN_QUERY
            )
            try:
                yield token
            finally:
                token.Close()

    def _sid_text(self, sid: Any) -> str:
        return str(self._win32security.ConvertSidToStringSid(sid))

    def _token_user_sid(self, token: Any) -> str:
        security = self._win32security
        return self._sid_text(security.GetTokenInformation(token, security.TokenUser)[0])

    def client_identity(self) -> PipeClientIdentity:
        security = self._win32security
        with self._process_token(self._win32api.GetCurrentProcess()) as token:
            return PipeClientIdentity(
                user_sid=self._token_user_sid(token),
                owner_sid=self._sid_text(
                    security.GetTokenInformation(token, security.TokenOwner)
                ),
                elevated=bool(
                    security.GetTokenInformation(token, security.TokenElevation)
                ),
            )

    def pipe_server_user_sid(self, handle: Any) -> str:
        server_pid = wintypes.ULONG(0)
        if not self._kernel32.GetNamedPipeServerProcessId(
            int(handle), ctypes.byref(server_pid)
        ):
            error = ctypes.get_last_error()
            raise Win32CallError(int(error), "GetNamedPipeServerProcessId failed")
        pid = int(server_pid.value)
        if pid <= 0:
            raise Win32CallError(errno.ESRCH, "invalid named pipe server PID")
        with self._translated():
            process_handle = self._win32api.OpenProcess(
                _PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
        if process_handle is None:
            raise Win32CallError(errno.EACCES, "OpenProcess returned no handle")
        try:
            with self._process_token(process_handle) as token:
                return self._token_user_sid(token)
        finally:
            with self._translated():
                process_handle.Close()

    def pipe_security(
        self, handle: Any
    ) -> tuple[str | None, tuple[tuple[int, int, int, str], ...] | None]:
        security = self._win32security
        with self._translated():
            descriptor = security.GetSecurityInfo(
                handle,
                security.SE_KERNEL_OBJECT,
                security.OWNER_SECURITY_INFORMATION
                | security.DACL_SECURITY_INFORMATION,
            )
            owner = descriptor.GetSecurityDescriptorOwner()
            owner_sid = None if owner is None else self._sid_text(owner)
            dacl = descriptor.GetSecurityDescriptorDacl()
            if dacl is None:
                return owner_sid, None
            entries: list[tuple[int, int, int, str]] = []
            for index in range(dacl.GetAceCount()):
                ace_type, ace_flags, access_mask, sid = _ace_fields(
                    dacl.GetAce(index)
                )
                entries.append((ace_type, ace_flags, access_mask, self._sid_text(sid)))
            return owner_sid, tuple(entries)

    def create_overlapped(self) -> Any:
        with self._translated():
            operation = self._pywintypes.OVERLAPPED()
            operation.hEvent = self._win32event.CreateEvent(None, True, False, None)
            return operation

    def close_overlapped(self, operation: Any) -> None:
        if getattr(operation, "hEvent", None) is not None:
            with self._translated():
                operation.hEvent.Close()

    def create_read_buffer(self, size: int) -> Any:
        with self._translated():
            return self._win32file.AllocateReadBuffer(size)

    def start_read(self, handle: Any, buffer: Any, operation: Any) -> None:
        with self._translated():
            self._win32file.ReadFile(handle, buffer, operation)

    def start_write(self, handle: Any, data: bytes, operation: Any) -> None:
        try:
            self._win32file.WriteFile(handle, data, operation)
        except self._pywintypes.error as error:
            if int(error.winerror) != _ERROR_IO_PENDING:
                raise Win32CallError(int(error.winerror), str(error)) from error

    def wait_overlapped(self, operation: Any, timeout: float | None) -> bool:
        milliseconds = (
            self._win32event.INFINITE
            if timeout is None
            else max(0, math.ceil(timeout * 1000))
        )
        with self._translated():
            state = self._win32event.WaitForSingleObject(
                operation.hEvent, milliseconds
            )
        if state == self._win32event.WAIT_OBJECT_0:
            return True
        if state == self._win32event.WAIT_TIMEOUT:
            return False
        raise OSError("named pipe overlapped wait failed")

    def finish_overlapped(self, handle: Any, operation: Any, timeout: float) -> int:
        deadline = time.monotonic() + timeout
        while True:
            try:
                return int(
                    self._win32file.GetOverlappedResult(handle, operation, False)
                )
            except self._pywintypes.error as error:
                code = int(error.winerror)
                if code == _ERROR_IO_INCOMPLETE and time.monotonic() < deadline:
                    time.sleep(0.001)
                    continue
                raise Win32CallError(code, str(error)) from error

    def cancel_io(self, handle: Any) -> None:
        if not self._kernel32.CancelIoEx(int(handle), None):
            error = int(ctypes.get_last_error())
            if error != _ERROR_NOT_FOUND:
                raise Win32CallError(error, "CancelIoEx failed")

    def peek_connected(self, handle: Any) -> bool:
        try:
            self._win32pipe.PeekNamedPipe(handle, 1)
        except (OSError, self._pywintypes.error):
            return False
        return True


def load_win32_pipe_api(
    *, kernel32_loader: Callable[[], Any] | None = None
) -> Win32ForeignPipeApi:
    """Import pywin32 and kernel32 lazily and return the foreign pipe seam."""
    import pywintypes
    import win32api
    import win32con
    import win32event
    import win32file
    import win32pipe
    import win32security

    kernel32 = (
        _default_kernel32() if kernel32_loader is None else kernel32_loader()
    )
    return _RealWin32ForeignPipeApi(
        pywintypes=pywintypes,
        win32api=win32api,
        win32con=win32con,
        win32event=win32event,
        win32file=win32file,
        win32pipe=win32pipe,
        win32security=win32security,
        kernel32=kernel32,
    )
