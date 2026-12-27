# Decision record (fake_hc raw_pipe, 2026-12-24):
# - hc serves a raw named pipe on Windows, not the descriptor file written by
#   ``listen_local_ipc``. This listener gives the fake core the same access rule
#   (this account and SYSTEM, no lower integrity level) and the same modes.
# - Only imported for a pipe endpoint, so pywin32 is not needed elsewhere.
# - recv() and accept() poll in short steps outside the lock. No read is ever
#   left pending, so a waiting reader never delays or cancels a broadcast.
# - A closed name can stay visible until the last client handle is gone; the
#   first instance is therefore retried for a short time.
# - Microsoft documents only FlushFileBuffers as a way to be sure that the client
#   has read everything before the server end goes. It waits for the client, so
#   it runs in its own thread. A client that has not read everything after
#   _FLUSH_SECONDS is disconnected: DisconnectNamedPipe is documented to discard
#   unread data, which leaves the flush nothing to wait for. That this ends a
#   flush already in progress is inferred, so its end is checked. ctypes releases
#   the interpreter lock during the call; the client may live in this process.
# - A handle, event or buffer is released only after its operation has ended. If
#   that cannot be confirmed they stay in _UNFINISHED and the caller gets an error.
"""Raw Windows named-pipe listener for the fake hc server."""

from __future__ import annotations

from contextlib import suppress
import ctypes
from ctypes import wintypes
import threading
import time
from typing import Any

import pywintypes
import win32api
import win32con
import win32event
import win32file
import win32pipe
import win32security

_ACCESS_DENIED = 5
_CLIENT_GONE = frozenset({109, 232, 233})
_IO_PENDING = 997
_PIPE_CONNECTED = 535
_FIRST_INSTANCE = 0x00080000
_REJECT_REMOTE = 0x8
_STEP_SECONDS = 0.001
_NAME_REUSE_SECONDS = 2.0
_WRITE_MILLISECONDS = 5000
_FLUSH_SECONDS = 2.0

_open_listeners: dict[str, RawPipeListener] = {}
_UNFINISHED: list[tuple[Any, ...]] = []


def close_listener(name: str) -> None:
    """Take a served pipe name away, as a crashed core would."""
    _open_listeners[name.lower()].close()


def _hc_security() -> Any:
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        elevated = win32security.GetTokenInformation(token, win32security.TokenElevation)
    finally:
        token.Close()
    user = win32security.ConvertSidToStringSid(sid)
    level = "HI" if elevated else "ME"
    attributes = win32security.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"D:P(A;;GA;;;SY)(A;;GA;;;{user})S:(ML;;NRNW;;;{level})",
            win32security.SDDL_REVISION_1,
        )
    )
    return attributes


def _operation() -> Any:
    operation = pywintypes.OVERLAPPED()
    operation.hEvent = win32event.CreateEvent(None, True, False, None)
    return operation


def _ended_after_cancel(handle: Any, operation: Any) -> bool:
    cancel = ctypes.WinDLL("kernel32", use_last_error=True).CancelIoEx
    cancel.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
    cancel.restype = wintypes.BOOL
    cancel(int(handle), None)
    state = win32event.WaitForSingleObject(operation.hEvent, _WRITE_MILLISECONDS)
    return state == win32event.WAIT_OBJECT_0


def _flush(handle: Any) -> None:
    flush = ctypes.WinDLL("kernel32", use_last_error=True).FlushFileBuffers
    flush.argtypes = [wintypes.HANDLE]
    flush.restype = wintypes.BOOL
    flush(int(handle))


class RawPipeStream:
    def __init__(self, handle: Any) -> None:
        self._handle: Any | None = handle
        self._lock = threading.Lock()
        self._timeout: float | None = None

    def settimeout(self, timeout: float | None) -> None:
        self._timeout = timeout

    def _live_handle(self) -> Any:
        if self._handle is None:
            raise OSError("fake hc pipe is closed")
        return self._handle

    def recv(self, size: int) -> bytes:
        timeout = self._timeout
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._lock:
                handle = self._live_handle()
                try:
                    _, available, _ = win32pipe.PeekNamedPipe(handle, 0)
                    if available:
                        return self._read(handle, min(size, available))
                except pywintypes.error as error:
                    if error.winerror in _CLIENT_GONE:
                        return b""
                    raise OSError(error.winerror, "fake hc pipe read failed") from error
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("fake hc pipe read timed out")
            time.sleep(_STEP_SECONDS)

    def _read(self, handle: Any, size: int) -> bytes:
        operation = _operation()
        try:
            _, buffer = win32file.ReadFile(handle, win32file.AllocateReadBuffer(size), operation)
            count = win32file.GetOverlappedResult(handle, operation, True)
            return bytes(buffer[:count])
        finally:
            operation.hEvent.Close()

    def sendall(self, data: bytes) -> None:
        with self._lock:
            handle = self._live_handle()
            operation = _operation()
            ended = True
            try:
                win32file.WriteFile(handle, data, operation)
                ended = False
                waited = win32event.WaitForSingleObject(operation.hEvent, _WRITE_MILLISECONDS)
                ended = waited == win32event.WAIT_OBJECT_0 or _ended_after_cancel(
                    handle, operation
                )
                if not ended:
                    raise OSError("fake hc pipe write did not end after cancellation")
                if win32file.GetOverlappedResult(handle, operation, True) != len(data):
                    raise OSError("fake hc pipe write was cut short")
            except pywintypes.error as error:
                raise OSError(error.winerror, "fake hc pipe write failed") from error
            finally:
                if ended:
                    operation.hEvent.Close()
                else:
                    self._handle = None
                    _UNFINISHED.append((handle, operation, data))

    def close(self) -> None:
        with self._lock:
            handle, self._handle = self._handle, None
        if handle is None:
            return
        flusher = threading.Thread(target=_flush, args=(handle,), daemon=True)
        flusher.start()
        flusher.join(_FLUSH_SECONDS)
        if flusher.is_alive():
            with suppress(pywintypes.error):
                win32pipe.DisconnectNamedPipe(handle)
            flusher.join(_FLUSH_SECONDS)
        if flusher.is_alive():
            _UNFINISHED.append((handle,))
            raise OSError("fake hc pipe flush did not end after disconnecting")
        handle.Close()

    def abort(self) -> None:
        """End the pipe at once, unread data included, as when its process ends."""
        with self._lock:
            handle, self._handle = self._handle, None
        if handle is not None:
            with suppress(pywintypes.error):
                win32pipe.DisconnectNamedPipe(handle)
            handle.Close()


class RawPipeListener:
    def __init__(self, name: str) -> None:
        self._name = name
        self._lock = threading.Lock()
        self._timeout: float | None = None
        self._security = _hc_security()
        self._waiting: tuple[Any, Any] | None = self._first_instance()
        _open_listeners[name.lower()] = self

    @property
    def alive(self) -> bool:
        with self._lock:
            return self._waiting is not None

    def settimeout(self, timeout: float | None) -> None:
        self._timeout = timeout

    def _first_instance(self) -> tuple[Any, Any]:
        deadline = time.monotonic() + _NAME_REUSE_SECONDS
        while True:
            try:
                return self._instance(_FIRST_INSTANCE)
            except pywintypes.error as error:
                if error.winerror != _ACCESS_DENIED or time.monotonic() >= deadline:
                    raise OSError(error.winerror, "fake hc pipe cannot be created") from error
            time.sleep(_STEP_SECONDS)

    def _instance(self, flags: int = 0) -> tuple[Any, Any]:
        handle = win32pipe.CreateNamedPipe(
            self._name,
            win32pipe.PIPE_ACCESS_DUPLEX | win32file.FILE_FLAG_OVERLAPPED | flags,
            win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_READMODE_BYTE | _REJECT_REMOTE,
            win32pipe.PIPE_UNLIMITED_INSTANCES,
            65536, 65536, 0, self._security,
        )
        operation = _operation()
        try:
            started = win32pipe.ConnectNamedPipe(handle, operation)
        except pywintypes.error as error:
            started = error.winerror
        if started in _CLIENT_GONE or started == _PIPE_CONNECTED:
            win32event.SetEvent(operation.hEvent)
        elif started not in {0, _IO_PENDING}:
            operation.hEvent.Close()
            handle.Close()
            raise pywintypes.error(started, "ConnectNamedPipe", "fake hc pipe cannot listen")
        return handle, operation

    def accept(self) -> tuple[RawPipeStream, None]:
        timeout = self._timeout
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._lock:
                if self._waiting is None:
                    raise OSError("fake hc pipe is closed")
                handle, operation = self._waiting
                state = win32event.WaitForSingleObject(operation.hEvent, 0)
                if state == win32event.WAIT_OBJECT_0:
                    try:
                        self._waiting = self._instance()
                    except pywintypes.error as error:
                        raise OSError(error.winerror, "fake hc pipe cannot listen") from error
                    operation.hEvent.Close()
                    return RawPipeStream(handle), None
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("fake hc pipe accept timed out")
            time.sleep(_STEP_SECONDS)

    def close(self) -> None:
        with self._lock:
            waiting, self._waiting = self._waiting, None
            if waiting is None:
                return
            if _open_listeners.get(self._name.lower()) is self:
                del _open_listeners[self._name.lower()]
            handle, operation = waiting
            state = win32event.WaitForSingleObject(operation.hEvent, 0)
            if state != win32event.WAIT_OBJECT_0 and not _ended_after_cancel(handle, operation):
                _UNFINISHED.append((handle, operation))
                raise OSError("fake hc pipe connect did not end after cancellation")
            operation.hEvent.Close()
            handle.Close()
