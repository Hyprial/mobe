"""The Windows named-pipe backend behind the local IPC seam.

The four end-to-end cases need a real Windows host: the default backend there
is the current-user named pipe (DACL-restricted, no OS peer credentials), and
the endpoint file keeps its ``windows-pipe-v1`` document format.

Decision record (2026-11-26): the deterministic ``PipeListener``
accept/close concurrency tests load ``windows_pipe.py`` in isolation with fake
Win32 modules and ``threading.Event`` barriers so they run on Linux as well as
Windows without sleeping for races.

Decision record (2026-11-27): ``fake_pipe_module`` scopes its ``sys.modules``
fake Win32 entries to module load time with ``monkeypatch.context()`` so later
fixtures such as ``tmp_path`` and any subsequent imports see the real module
table instead of incomplete stubs.
"""

from __future__ import annotations

import errno
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import time
import types
from typing import Any

import pytest

from mobe.kernel import (
    LocalIpcPeer,
    connect_local_ipc,
    listen_local_ipc,
    local_ipc_path_limit,
    mkdir_private_directory,
    private_metadata_violation,
)
from mobe.kernel.impl.manysys.ipc.windows import WindowsPipeBackend

from .test_contract import close_pair, connect_pair, read_frame

_WIN32_ONLY = pytest.mark.skipif(
    sys.platform != "win32", reason="the real named-pipe backend is Windows only"
)
_CLOSE_BOUND_SECONDS = 2.0
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_INFINITE = 0xFFFFFFFF


class _FakeWinError(Exception):
    def __init__(self, code: int) -> None:
        self.winerror = code
        super().__init__(code)


class _FakeEvent:
    def __init__(self, io: _FakePipeWin32, *, initial_state: bool = False) -> None:
        self._io = io
        self._signal = threading.Event()
        if initial_state:
            self._signal.set()
        self._operation: _FakeOverlapped | None = None
        self.closed = False
        self.close_count = 0

    def Close(self) -> None:
        with self._io._lock:
            if self._io.listener_closed:
                self._io._record("event closed after listener.close returned")
            self.close_count += 1
            if self.closed:
                self._io._record("event closed more than once")
                raise AssertionError("event closed more than once")
            if self._operation is not None and self._operation.pending:
                self._io._record("event closed while overlapped operation was pending")
                raise AssertionError(
                    "event closed while overlapped operation was pending"
                )
            self.closed = True


class _FakeOverlapped:
    def __init__(self) -> None:
        self.hEvent: _FakeEvent | None = None
        self.pending = False
        self.canceled = False
        self.connected = False
        self.result_calls = 0


class _FakeHandle:
    def __init__(self, io: _FakePipeWin32) -> None:
        self._io = io
        self.operation: _FakeOverlapped | None = None
        self.closed = False
        self.close_count = 0
        self.accepted_stream = False

    def Close(self) -> None:
        with self._io._lock:
            if self._io.listener_closed and not self.accepted_stream:
                self._io._record(
                    "listener handle closed after listener.close returned"
                )
            self.close_count += 1
            if self.closed:
                self._io._record("handle closed more than once")
                raise AssertionError("handle closed more than once")
            if self.operation is not None and self.operation.pending:
                self._io._record(
                    "handle closed while overlapped operation was pending"
                )
                raise AssertionError(
                    "handle closed while overlapped operation was pending"
                )
            self.closed = True


class _FakeToken:
    def Close(self) -> None:
        return None


class _FakeAcl:
    def __init__(self) -> None:
        self.aces: list[tuple[int, int, object]] = []

    def AddAccessAllowedAce(self, rev: int, access: int, sid: object) -> None:
        self.aces.append((rev, access, sid))


class _FakeSecurityDescriptor:
    def __init__(self) -> None:
        self.dacl: Any = None

    def SetSecurityDescriptorDacl(self, _present: bool, dacl: object, _defaulted: bool) -> None:
        self.dacl = dacl


class _FakeSecurityAttributes:
    def __init__(self) -> None:
        self.SECURITY_DESCRIPTOR: object = None


class _FakePipeWin32:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.handles: list[_FakeHandle] = []
        self.create_calls: list[tuple[Any, ...]] = []
        self.operations: list[_FakeOverlapped] = []
        self.events: list[_FakeEvent] = []
        self.violations: list[str] = []
        self.listener_closed = False
        self.on_wait_enter: Any = None
        self.on_wait_exit: Any = None
        self.on_get_result: Any = None
        self.on_cancel_exit: Any = None

    def _record(self, message: str) -> None:
        with self._lock:
            self.violations.append(message)

    def mark_listener_closed(
        self, accepted_handles: tuple[_FakeHandle, ...] = ()
    ) -> None:
        with self._lock:
            for handle in accepted_handles:
                handle.accepted_stream = True
            self.listener_closed = True

    def create_event(
        self,
        _sa: object,
        _manual_reset: bool,
        initial_state: bool,
        _name: object,
    ) -> _FakeEvent:
        event = _FakeEvent(self, initial_state=bool(initial_state))
        with self._lock:
            self.events.append(event)
        return event

    def set_event(self, event: _FakeEvent | None) -> None:
        with self._lock:
            if self.listener_closed:
                self._record("SetEvent called after listener.close returned")
                raise AssertionError("SetEvent called after listener.close returned")
            if event is None or event.closed:
                self._record("SetEvent called on closed or None event")
                raise AssertionError("SetEvent called on closed or None event")
            event._signal.set()

    def create_overlapped(self) -> _FakeOverlapped:
        operation = _FakeOverlapped()
        with self._lock:
            self.operations.append(operation)
        return operation

    def create_named_pipe(self, *args: object) -> _FakeHandle:
        handle = _FakeHandle(self)
        with self._lock:
            self.create_calls.append(args)
            self.handles.append(handle)
        return handle

    def connect_named_pipe(
        self, handle: _FakeHandle | None, operation: _FakeOverlapped | None
    ) -> int:
        with self._lock:
            if handle is None or handle.closed:
                self._record("ConnectNamedPipe called on closed or None handle")
                raise AssertionError("ConnectNamedPipe called on closed or None handle")
            if operation is None or operation.hEvent is None or operation.hEvent.closed:
                self._record("ConnectNamedPipe called on closed or None event")
                raise AssertionError("ConnectNamedPipe called on closed or None event")
            handle.operation = operation
            operation.hEvent._operation = operation
            operation.pending = True
        return 997

    def complete_connect(self, operation: _FakeOverlapped) -> None:
        with self._lock:
            operation.connected = True
            assert operation.hEvent is not None
            operation.hEvent._signal.set()

    def cancel(self, handle: _FakeHandle | None) -> None:
        with self._lock:
            if self.listener_closed:
                self._record("CancelIoEx called after listener.close returned")
                raise AssertionError(
                    "CancelIoEx called after listener.close returned"
                )
            if handle is None or handle.closed:
                self._record("CancelIoEx called on closed or None handle")
                raise AssertionError("CancelIoEx called on closed or None handle")
            operation = handle.operation
            if operation is not None and operation.pending and not operation.connected:
                operation.canceled = True
                assert operation.hEvent is not None
                operation.hEvent._signal.set()
        if self.on_cancel_exit is not None:
            self.on_cancel_exit(handle)

    def wait(self, event: _FakeEvent | None, milliseconds: int) -> int:
        with self._lock:
            if self.listener_closed:
                self._record("WaitForSingleObject called after listener.close returned")
                raise AssertionError(
                    "WaitForSingleObject called after listener.close returned"
                )
            if event is None or event.closed:
                self._record("WaitForSingleObject called on closed or None event")
                raise AssertionError(
                    "WaitForSingleObject called on closed or None event"
                )
        if self.on_wait_enter is not None:
            self.on_wait_enter(event)
        timeout_s = (
            10.0 if milliseconds == _INFINITE else max(0.0, milliseconds / 1000.0)
        )
        signaled = event._signal.wait(timeout_s)
        state = _WAIT_OBJECT_0 if signaled else _WAIT_TIMEOUT
        if self.on_wait_exit is not None:
            state = self.on_wait_exit(event, state)
        with self._lock:
            if self.listener_closed:
                self._record(
                    "WaitForSingleObject finished after listener.close returned"
                )
                raise AssertionError(
                    "WaitForSingleObject finished after listener.close returned"
                )
            if event.closed:
                self._record("event closed while WaitForSingleObject was active")
                raise AssertionError(
                    "event closed while WaitForSingleObject was active"
                )
        return state

    def get_overlapped_result(
        self,
        handle: _FakeHandle | None,
        operation: _FakeOverlapped | None,
        wait: bool,
    ) -> int:
        assert wait is True
        with self._lock:
            if self.listener_closed:
                self._record(
                    "GetOverlappedResult called after listener.close returned"
                )
                raise AssertionError(
                    "GetOverlappedResult called after listener.close returned"
                )
            if handle is None or handle.closed:
                self._record("GetOverlappedResult called on closed or None handle")
                raise AssertionError(
                    "GetOverlappedResult called on closed or None handle"
                )
            if operation is None or operation.hEvent is None or operation.hEvent.closed:
                self._record("GetOverlappedResult called on closed or None event")
                raise AssertionError(
                    "GetOverlappedResult called on closed or None event"
                )
        if self.on_get_result is not None:
            self.on_get_result(handle, operation)
        with self._lock:
            if self.listener_closed:
                self._record(
                    "GetOverlappedResult settled after listener.close returned"
                )
                raise AssertionError(
                    "GetOverlappedResult settled after listener.close returned"
                )
            if handle.closed:
                self._record("handle closed during GetOverlappedResult")
                raise AssertionError("handle closed during GetOverlappedResult")
            assert operation.hEvent is not None
            if operation.hEvent.closed:
                self._record("event closed during GetOverlappedResult")
                raise AssertionError("event closed during GetOverlappedResult")
            operation.result_calls += 1
            if operation.result_calls > 1:
                self._record(
                    "GetOverlappedResult called more than once on same OVERLAPPED"
                )
                raise AssertionError(
                    "GetOverlappedResult called more than once on same OVERLAPPED"
                )
            if operation.canceled:
                operation.pending = False
                raise _FakeWinError(995)
            if operation.connected:
                operation.pending = False
                return 0
            signal = operation.hEvent._signal
        assert signal.wait(2.0), "GetOverlappedResult waited on an unsignaled operation"
        with self._lock:
            if self.listener_closed:
                self._record(
                    "GetOverlappedResult completed after listener.close returned"
                )
                raise AssertionError(
                    "GetOverlappedResult completed after listener.close returned"
                )
            if handle.closed:
                self._record("handle closed while GetOverlappedResult waited")
                raise AssertionError("handle closed while GetOverlappedResult waited")
            assert operation.hEvent is not None
            if operation.hEvent.closed:
                self._record("event closed while GetOverlappedResult waited")
                raise AssertionError("event closed while GetOverlappedResult waited")
            if operation.canceled:
                operation.pending = False
                raise _FakeWinError(995)
            if operation.connected:
                operation.pending = False
                return 0
            raise AssertionError("operation signaled without connect or cancel")


@pytest.fixture
def fake_pipe_module(monkeypatch: pytest.MonkeyPatch):
    io = _FakePipeWin32()
    with monkeypatch.context() as mp:
        for name in (
            "pywintypes",
            "win32api",
            "win32con",
            "win32event",
            "win32file",
            "win32pipe",
            "win32security",
        ):
            mp.setitem(sys.modules, name, types.ModuleType(name))

        pywintypes: Any = sys.modules["pywintypes"]
        pywintypes.error = _FakeWinError
        pywintypes.OVERLAPPED = io.create_overlapped
        pywintypes.SECURITY_ATTRIBUTES = _FakeSecurityAttributes

        win32api: Any = sys.modules["win32api"]
        win32api.GetCurrentProcess = lambda: 1

        win32con: Any = sys.modules["win32con"]
        win32con.TOKEN_QUERY = 8
        win32con.GENERIC_ALL = 0x10000000
        win32con.GENERIC_READ = 0x80000000
        win32con.GENERIC_WRITE = 0x40000000
        win32con.OPEN_EXISTING = 3

        win32event: Any = sys.modules["win32event"]
        win32event.INFINITE = _INFINITE
        win32event.WAIT_OBJECT_0 = _WAIT_OBJECT_0
        win32event.WAIT_TIMEOUT = _WAIT_TIMEOUT
        win32event.CreateEvent = io.create_event
        win32event.SetEvent = io.set_event
        win32event.WaitForSingleObject = io.wait

        win32file: Any = sys.modules["win32file"]
        win32file.FILE_FLAG_OVERLAPPED = 0x40000000
        win32file.GetOverlappedResult = io.get_overlapped_result

        win32pipe: Any = sys.modules["win32pipe"]
        win32pipe.PIPE_ACCESS_DUPLEX = 3
        win32pipe.PIPE_TYPE_BYTE = 0
        win32pipe.PIPE_READMODE_BYTE = 0
        win32pipe.PIPE_WAIT = 0
        win32pipe.CreateNamedPipe = io.create_named_pipe
        win32pipe.ConnectNamedPipe = io.connect_named_pipe

        win32security: Any = sys.modules["win32security"]
        win32security.ACL_REVISION = 2
        win32security.TokenUser = 1
        win32security.OpenProcessToken = lambda _proc, _access: _FakeToken()
        win32security.GetTokenInformation = lambda _token, _cls: ("S-1-5-21-fake", 0)
        win32security.ACL = _FakeAcl
        win32security.SECURITY_DESCRIPTOR = _FakeSecurityDescriptor
        win32security.ConvertStringSidToSid = lambda sid: sid

        path = (
            Path(__file__).resolve().parents[4]
            / "src/mobe/kernel/impl/manysys/ipc/windows_pipe.py"
        )
        spec = importlib.util.spec_from_file_location("_isolated_windows_pipe_listener", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_cancel", io.cancel)
    return module, io


@_WIN32_ONLY
def test_one_frame_round_trips_over_the_named_pipe(tmp_path) -> None:
    pair = connect_pair(tmp_path / "daemon.sock")
    try:
        pair.client.sendall(b'{"version":1,"id":"w1","method":"ping"}\n')
        assert read_frame(pair.stream)["id"] == "w1"
        reply = b'{"version":1,"id":"w1","result":{"ok":true}}\n'
        assert pair.stream.send_response(
            reply, timeout=2.0, poll_interval=0.05, should_stop=lambda: False
        ) is True
        assert read_frame(pair.client)["result"] == {"ok": True}
    finally:
        close_pair(pair)


@_WIN32_ONLY
def test_the_endpoint_file_keeps_the_pipe_document_format(tmp_path) -> None:
    listener = listen_local_ipc(tmp_path / "daemon.sock")
    try:
        document = json.loads((tmp_path / "daemon.sock").read_text(encoding="utf-8"))
        assert document["transport"] == "windows-pipe-v1"
        assert isinstance(document["pipe"], str)
    finally:
        listener.close()


@_WIN32_ONLY
def test_pipe_reports_os_client_pid_separately_from_unix_credentials(tmp_path) -> None:
    pair = connect_pair(tmp_path / "daemon.sock")
    try:
        assert pair.peer == LocalIpcPeer(
            pid=None, uid=None, same_user_enforced=True, pipe_client_pid=os.getpid()
        )
    finally:
        close_pair(pair)


@pytest.mark.parametrize("code", [109, 232, 233])
def test_pipe_hangup_probe_preserves_pending_bytes(fake_pipe_module, monkeypatch, code):
    from mobe.kernel import LocalIpcStream

    module, _ = fake_pipe_module
    handle = object()
    stream = LocalIpcStream(module.PipeStream(handle))
    calls = []

    def peek(current, size):
        calls.append((current, size))
        if len(calls) > 1:
            raise _FakeWinError(code)
        return b"x", 1, 0

    monkeypatch.setattr(module.win32pipe, "PeekNamedPipe", peek, raising=False)
    assert not stream.peer_disconnected()
    assert stream.peer_disconnected()
    assert calls == [(handle, 1), (handle, 1)]


@_WIN32_ONLY
def test_native_pipe_hangup(tmp_path):
    pair = connect_pair(tmp_path / "daemon.sock")
    try:
        assert not pair.stream.peer_disconnected()
        pair.client.close()
        deadline = time.monotonic() + 2
        while not pair.stream.peer_disconnected():
            assert time.monotonic() < deadline
            time.sleep(0.01)
    finally:
        close_pair(pair)


def test_pipe_client_pid_fails_closed_on_unavailable_or_invalid_identity(
    fake_pipe_module, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, _ = fake_pipe_module
    stream = module.PipeStream(object())
    assert stream.client_pid() is None

    def unreadable(_handle):
        raise OSError("client disconnected")

    monkeypatch.setattr(module.win32pipe, "GetNamedPipeClientProcessId", unreadable, raising=False)
    assert stream.client_pid() is None
    for invalid in (None, False, 0, 1, -1, "123"):
        monkeypatch.setattr(module.win32pipe, "GetNamedPipeClientProcessId", lambda _, p=invalid: p)
        assert stream.client_pid() is None


@_WIN32_ONLY
def test_the_pipe_backend_has_no_path_limit() -> None:
    assert local_ipc_path_limit() is None


def test_close_interrupts_waiting_accept_within_bound(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, io = fake_pipe_module
    listener = module.PipeListener(tmp_path / "daemon.sock")
    listener.settimeout(0.25)
    accept_in_wait = threading.Event()
    io.on_wait_enter = lambda _event: accept_in_wait.set()

    errors: list[BaseException] = []

    def run_accept() -> None:
        try:
            listener.accept()
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=run_accept)
    worker.start()
    try:
        assert accept_in_wait.wait(_CLOSE_BOUND_SECONDS)
        started = time.monotonic()
        listener.close()
        elapsed = time.monotonic() - started
        io.mark_listener_closed()
        worker.join(_CLOSE_BOUND_SECONDS)
        assert not worker.is_alive()
        assert elapsed < _CLOSE_BOUND_SECONDS
        assert len(errors) == 1
        assert isinstance(errors[0], OSError)
        assert errors[0].errno == errno.EBADF
        assert not isinstance(errors[0], TimeoutError)
        assert io.violations == []
        assert len(io.handles) == 1 and io.handles[0].close_count == 1
        assert len(io.events) == 1 and io.events[0].close_count == 1
        assert io.operations[0].result_calls == 1
    finally:
        if worker.is_alive():
            listener.close()
            worker.join(_CLOSE_BOUND_SECONDS)


def test_close_waits_for_in_flight_accept_settlement_before_returning(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, io = fake_pipe_module
    listener = module.PipeListener(tmp_path / "daemon.sock")
    listener.settimeout(0.25)
    first_handle = io.handles[0]
    first_event = io.events[0]

    accept_in_wait = threading.Event()
    in_get_result = threading.Event()
    wake_main = threading.Event()
    release_get_result = threading.Event()
    close_done = threading.Event()
    accept_errors: list[BaseException] = []
    close_errors: list[BaseException] = []

    def run_accept() -> None:
        try:
            listener.accept()
        except BaseException as error:
            accept_errors.append(error)
        finally:
            wake_main.set()

    def run_close() -> None:
        try:
            listener.close()
        except BaseException as error:
            close_errors.append(error)
        finally:
            close_done.set()

    accept_thread = threading.Thread(target=run_accept)
    close_thread = threading.Thread(target=run_close)

    def on_get_result(_handle: _FakeHandle, _operation: _FakeOverlapped) -> None:
        if threading.current_thread() is accept_thread:
            in_get_result.set()
            wake_main.set()
            assert release_get_result.wait(_CLOSE_BOUND_SECONDS)

    io.on_wait_enter = lambda _event: accept_in_wait.set()
    io.on_get_result = on_get_result

    accept_thread.start()
    try:
        assert accept_in_wait.wait(_CLOSE_BOUND_SECONDS)
        started = time.monotonic()
        close_thread.start()
        assert wake_main.wait(_CLOSE_BOUND_SECONDS)
        assert in_get_result.is_set(), (
            f"accept did not reach settlement cleanly: violations={io.violations!r}, "
            f"errors={accept_errors!r}"
        )
        assert not first_handle.closed
        assert not first_event.closed
        assert not close_done.is_set()
        release_get_result.set()
        close_thread.join(_CLOSE_BOUND_SECONDS)
        elapsed = time.monotonic() - started
        io.mark_listener_closed()
        accept_thread.join(_CLOSE_BOUND_SECONDS)
        assert not close_thread.is_alive()
        assert not accept_thread.is_alive()
        assert close_done.is_set()
        assert elapsed < _CLOSE_BOUND_SECONDS
        assert close_errors == []
        assert len(accept_errors) == 1
        assert isinstance(accept_errors[0], OSError)
        assert accept_errors[0].errno == errno.EBADF
        assert io.violations == []
        assert first_handle.close_count == 1
        assert first_event.close_count == 1
    finally:
        release_get_result.set()
        close_thread.join(_CLOSE_BOUND_SECONDS)
        accept_thread.join(_CLOSE_BOUND_SECONDS)


def test_close_racing_successful_accept_never_uses_closed_handles(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, io = fake_pipe_module
    listener = module.PipeListener(tmp_path / "daemon.sock")
    io.complete_connect(io.operations[0])

    in_get_result = threading.Event()
    release_get_result = threading.Event()
    cancel_called = threading.Event()
    accepted_streams: list[Any] = []
    accept_errors: list[BaseException] = []
    close_errors: list[BaseException] = []

    def run_accept() -> None:
        try:
            stream, _addr = listener.accept()
            accepted_streams.append(stream)
        except BaseException as error:
            accept_errors.append(error)

    def run_close() -> None:
        try:
            listener.close()
        except BaseException as error:
            close_errors.append(error)

    accept_thread = threading.Thread(target=run_accept)
    close_thread = threading.Thread(target=run_close)

    def on_get_result(_handle: _FakeHandle, _operation: _FakeOverlapped) -> None:
        if threading.current_thread() is accept_thread:
            in_get_result.set()
            assert release_get_result.wait(_CLOSE_BOUND_SECONDS)

    io.on_get_result = on_get_result
    io.on_cancel_exit = lambda _handle: cancel_called.set()

    accept_thread.start()
    try:
        assert in_get_result.wait(_CLOSE_BOUND_SECONDS)
        close_thread.start()
        assert cancel_called.wait(_CLOSE_BOUND_SECONDS)
        release_get_result.set()
        close_thread.join(_CLOSE_BOUND_SECONDS)
        accept_thread.join(_CLOSE_BOUND_SECONDS)
        assert not close_thread.is_alive()
        assert not accept_thread.is_alive()
        assert close_errors == []
        if accepted_streams:
            assert accept_errors == []
            stream = accepted_streams[0]
            assert not stream.handle.closed
            io.mark_listener_closed(accepted_handles=(stream.handle,))
            stream.close()
        else:
            assert len(accept_errors) == 1
            assert isinstance(accept_errors[0], OSError)
            assert accept_errors[0].errno == errno.EBADF
            io.mark_listener_closed()
        assert io.violations == []
        assert all(event.close_count == 1 for event in io.events)
        assert all(handle.close_count == 1 for handle in io.handles)
    finally:
        release_get_result.set()
        close_thread.join(_CLOSE_BOUND_SECONDS)
        accept_thread.join(_CLOSE_BOUND_SECONDS)


def test_close_after_accept_keeps_accepted_stream_open_and_closes_next_pipe(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, io = fake_pipe_module
    listener = module.PipeListener(tmp_path / "daemon.sock")
    io.complete_connect(io.operations[0])
    stream, addr = listener.accept()
    assert addr is None
    assert len(io.handles) == 2
    assert io.events[0].close_count == 1
    assert not io.handles[0].closed
    listener.close()
    io.mark_listener_closed(accepted_handles=(stream.handle,))
    assert not stream.handle.closed
    assert io.handles[1].close_count == 1
    assert io.events[1].close_count == 1
    stream.close()
    assert io.handles[0].close_count == 1
    assert io.violations == []


def test_accept_after_close_raises_oserror_and_close_is_idempotent(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, io = fake_pipe_module
    listener = module.PipeListener(tmp_path / "daemon.sock")
    listener.close()
    listener.close()
    io.mark_listener_closed()
    with pytest.raises(OSError):
        listener.accept()
    assert io.violations == []
    assert len(io.handles) == 1 and io.handles[0].close_count == 1
    assert len(io.events) == 1 and io.events[0].close_count == 1


def test_accept_timeout_reuses_pending_pipe_and_race_with_close_disposes_once(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, io = fake_pipe_module
    listener = module.PipeListener(tmp_path / "daemon.sock")
    listener.settimeout(0.01)
    with pytest.raises(TimeoutError):
        listener.accept()
    assert len(io.handles) == 1 and io.handles[0].close_count == 0
    assert len(io.events) == 1 and io.events[0].close_count == 0

    wait_timed_out = threading.Event()
    cancel_called = threading.Event()
    accept_errors: list[BaseException] = []

    def on_wait_exit(_event: _FakeEvent, _state: int) -> int:
        wait_timed_out.set()
        assert cancel_called.wait(_CLOSE_BOUND_SECONDS)
        return _WAIT_TIMEOUT

    io.on_wait_exit = on_wait_exit
    io.on_cancel_exit = lambda _handle: cancel_called.set()

    def run_accept() -> None:
        try:
            listener.accept()
        except BaseException as error:
            accept_errors.append(error)

    worker = threading.Thread(target=run_accept)
    worker.start()
    try:
        assert wait_timed_out.wait(_CLOSE_BOUND_SECONDS)
        started = time.monotonic()
        listener.close()
        elapsed = time.monotonic() - started
        io.mark_listener_closed()
        worker.join(_CLOSE_BOUND_SECONDS)
        assert not worker.is_alive()
        assert elapsed < _CLOSE_BOUND_SECONDS
        assert len(accept_errors) == 1
        assert isinstance(accept_errors[0], OSError)
        assert accept_errors[0].errno == errno.EBADF
        assert not isinstance(accept_errors[0], TimeoutError)
        assert io.violations == []
        assert io.handles[0].close_count == 1
        assert io.events[0].close_count == 1
    finally:
        cancel_called.set()
        worker.join(_CLOSE_BOUND_SECONDS)


@pytest.mark.parametrize("replace_hint", [False, True], ids=["owned", "replacement"])
def test_exclusive_pipe_hint_is_private_and_only_removes_its_own_file(
    fake_pipe_module, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace_hint: bool,
) -> None:
    module, _io = fake_pipe_module
    monkeypatch.setitem(sys.modules, "mobe.kernel.impl.manysys.ipc.windows_pipe", module)
    directory = tmp_path / "relay"
    mkdir_private_directory(directory)
    endpoint = directory / "daemon.sock"
    backend = WindowsPipeBackend()
    listener = backend.listen(endpoint, backlog=4, gui_write_sid=None, exclusive=True)
    try:
        assert private_metadata_violation(endpoint, endpoint.lstat(), mode=0o600) is None
        document = json.loads(endpoint.read_text(encoding="utf-8"))
        assert document["transport"] == "windows-pipe-v1"
        with pytest.raises(FileExistsError):
            backend.listen(endpoint, backlog=4, gui_write_sid=None, exclusive=True)
        assert json.loads(endpoint.read_text(encoding="utf-8")) == document
        if replace_hint:
            endpoint.rename(endpoint.with_name("original.sock"))
            endpoint.write_text("replacement", encoding="utf-8")
    finally:
        listener.close()
    if not replace_hint:
        assert not endpoint.exists()
        endpoint.write_text("replacement", encoding="utf-8")
    listener.close()
    assert endpoint.read_text(encoding="utf-8") == "replacement"


def test_init_endpoint_write_failure_closes_prepared_pipe_once(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, io = fake_pipe_module
    with pytest.raises(OSError):
        module.PipeListener(tmp_path)
    assert io.violations == []
    assert len(io.handles) == 1 and io.handles[0].close_count == 1
    assert len(io.events) == 1 and io.events[0].close_count == 1


def test_fake_pipe_module_restores_sys_modules_before_tmp_path(
    fake_pipe_module, tmp_path: Path
) -> None:
    module, _io = fake_pipe_module
    assert tmp_path.is_dir()
    stub_names = (
        "pywintypes",
        "win32api",
        "win32con",
        "win32event",
        "win32file",
        "win32pipe",
        "win32security",
    )
    for name in stub_names:
        assert sys.modules.get(name) is not getattr(module, name)
    if sys.platform != "win32":
        assert "win32security" not in sys.modules
        for name in stub_names:
            assert name not in sys.modules
    else:
        real = importlib.import_module("win32security")
        assert real is not module.win32security
        assert hasattr(real, "PROTECTED_DACL_SECURITY_INFORMATION")
        assert hasattr(real.ACL(), "AddAccessAllowedAceEx")


def test_mobile_pipe_has_distinct_rotating_target_and_private_hint(
    fake_pipe_module, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.kernel.impl.manysys.ipc import local_ipc_backend, local_ipc_listen_supported, windows as ipc_windows

    module, io = fake_pipe_module
    monkeypatch.setitem(sys.modules, "mobe.kernel.impl.manysys.ipc.windows_pipe", module)
    directory = tmp_path / "ingress"
    mkdir_private_directory(directory)
    endpoint = directory / "mobile.sock"
    endpoint.write_text("stale-fixed-hint", encoding="utf-8")
    stale_old = directory / ("mobile-" + ("0" * 32) + ".hint")
    stale_old.write_text("stale-crashed-hint", encoding="utf-8")
    targets = set()
    with local_ipc_backend(WindowsPipeBackend()):
        assert local_ipc_listen_supported() is True
        for _ in range(2):
            listener = listen_local_ipc(endpoint, exclusive=True, mobile=True)
            try:
                target = listener.forwarding_target
                actual = listener.endpoint
                assert target is not None and target.startswith("local:") and len(target) == 38
                assert actual is not None and actual.parent == directory and actual != endpoint and target[6:] in actual.name
                doc = json.loads(actual.read_text(encoding="utf-8"))
                assert doc == {"transport": "windows-mobile-pipe-v1", "pipe": r"\\.\pipe\mobe-mobile-" + target[6:]}
                assert private_metadata_violation(actual, actual.lstat(), mode=0o600) is None
                pipe_name, open_mode, pipe_mode, *_rest, security = io.create_calls[-1]
                assert pipe_name == doc["pipe"] and (open_mode & 0x00080000) and (pipe_mode & 8)
                assert security.SECURITY_DESCRIPTOR.dacl.aces == [(2, 0x10000000, "S-1-5-21-fake")]
                with monkeypatch.context() as mp:
                    mp.setattr(ipc_windows.secrets, "token_hex", lambda _n=16, n=target[6:]: n)
                    with pytest.raises(FileExistsError):
                        listen_local_ipc(endpoint, exclusive=True, mobile=True)
                targets.add(target)
            finally:
                listener.close()
            assert listener.forwarding_target is None and not actual.exists()
        assert endpoint.read_text(encoding="utf-8") == "stale-fixed-hint"
        assert stale_old.read_text(encoding="utf-8") == "stale-crashed-hint" and len(targets) == 2
        with pytest.raises(ValueError):
            listen_local_ipc(endpoint, exclusive=False, mobile=True)
        with pytest.raises(ValueError):
            listen_local_ipc(endpoint, exclusive=True, mobile=True, gui_write_sid="S-1-4-1-1")

        listener = listen_local_ipc(endpoint, exclusive=True, mobile=True)
        actual = listener.endpoint
        assert actual is not None
        try:
            actual.rename(directory / "moved-mobile.hint")
            actual.write_text("foreign-hint", encoding="utf-8")
        finally:
            listener.close()
        assert actual.read_text(encoding="utf-8") == "foreign-hint"

        dialed: list[str] = []
        monkeypatch.setattr(module.win32file, "CreateFile", lambda name, *_a: (dialed.append(name), _FakeHandle(io))[1], raising=False)
        regular_pipe = r"\\.\pipe\mobe-" + ("b" * 32)
        mobile_pipe = r"\\.\pipe\mobe-mobile-" + ("c" * 32)
        endpoint.write_text(json.dumps({"transport": "windows-pipe-v1", "pipe": regular_pipe}), encoding="utf-8")
        module.connect(endpoint, 0.1).close()
        custom_mobile = directory / "custom.hint"
        custom_mobile.write_text(json.dumps({"transport": "windows-mobile-pipe-v1", "pipe": mobile_pipe}), encoding="utf-8")
        module.connect(custom_mobile, 0.1).close()
        assert dialed == [regular_pipe, mobile_pipe]
        for bad_doc in (
            {"transport": "windows-mobile-pipe-v1", "pipe": regular_pipe},
            {"transport": "windows-pipe-v1", "pipe": mobile_pipe},
            {"transport": "unknown-v1", "pipe": mobile_pipe},
        ):
            bad_hint = directory / "bad.hint"
            bad_hint.write_text(json.dumps(bad_doc), encoding="utf-8")
            with pytest.raises(OSError, match="invalid local Windows IPC endpoint"):
                module.connect(bad_hint, 0.1)


def test_mobile_pipe_reject_remote_clients_flag_and_negative_control(
    fake_pipe_module, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mobe.kernel.impl.manysys.ipc import local_ipc_backend

    module, io = fake_pipe_module
    monkeypatch.setitem(sys.modules, "mobe.kernel.impl.manysys.ipc.windows_pipe", module)
    directory = tmp_path / "ingress"
    mkdir_private_directory(directory)

    def unavailable(*args):
        raise _FakeWinError(5)

    def transient(*args):
        monkeypatch.setattr(module.win32pipe, "CreateNamedPipe", io.create_named_pipe)
        raise _FakeWinError(5)

    with local_ipc_backend(WindowsPipeBackend()):
        listener = listen_local_ipc(directory / "mobile.sock", exclusive=True, mobile=True)
        try:
            monkeypatch.setattr(module.win32pipe, "CreateNamedPipe", transient)
            io.complete_connect(io.operations[0])
            stream, _peer = listener.accept()
            stream.close()
            assert len(io.create_calls) == 2
            assert all(call[2] & 8 for call in io.create_calls)
            assert io.create_calls[0][1] & 0x00080000 and not (io.create_calls[1][1] & 0x00080000)
            monkeypatch.setattr(module.win32pipe, "CreateNamedPipe", unavailable)
            io.complete_connect(io.operations[-1])
            with pytest.raises(OSError, match="rearm"):
                listener.accept()
        finally:
            listener.close()
    with local_ipc_backend(WindowsPipeBackend()):
        with pytest.raises(OSError, match="mobile pipe creation failed"):
            listen_local_ipc(directory / "mobile.sock", exclusive=True, mobile=True)


@_WIN32_ONLY
def test_win32_mobile_pipe_live_dacl_grants_only_current_token_user(tmp_path: Path) -> None:
    import win32api
    import win32con
    import win32security

    directory = tmp_path / "ingress"
    mkdir_private_directory(directory)
    stale = directory / "mobile.sock"
    stale.write_text("stale", encoding="utf-8")
    listener = listen_local_ipc(stale, exclusive=True, mobile=True)
    try:
        actual = listener.endpoint
        assert actual is not None and actual != stale and actual.parent == directory
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            current_sid = win32security.ConvertSidToStringSid(win32security.GetTokenInformation(token, win32security.TokenUser)[0])
        finally:
            token.Close()
        dacl = win32security.GetSecurityInfo(
            listener._listener.handle, win32security.SE_KERNEL_OBJECT, win32security.DACL_SECURITY_INFORMATION,
        ).GetSecurityDescriptorDacl()
        assert dacl is not None and dacl.GetAceCount() == 1
        ace = dacl.GetAce(0)
        (ace_type, _flags), mask, sid = ace if len(ace) == 3 and isinstance(ace[0], tuple) else ((ace[0], ace[1]), ace[2], ace[3])
        assert ace_type == win32security.ACCESS_ALLOWED_ACE_TYPE
        assert win32security.ConvertSidToStringSid(sid) == current_sid and bool(mask & (0x1 | win32con.GENERIC_ALL))
        accepted: dict[str, Any] = {}
        worker = threading.Thread(target=lambda: accepted.setdefault("pair", listener.accept()), daemon=True)
        worker.start()
        with connect_local_ipc(actual, 2.0) as client:
            worker.join(2.0)
            assert not worker.is_alive()
            with accepted["pair"][0] as server_stream:
                client.sendall(b"ping")
                assert server_stream.recv(4) == b"ping"
    finally:
        listener.close()
    assert not actual.exists() and stale.read_text(encoding="utf-8") == "stale"
