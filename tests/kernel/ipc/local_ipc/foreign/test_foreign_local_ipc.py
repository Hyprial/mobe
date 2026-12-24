# Decision record (test_foreign_local_ipc, 2026-12-24):
# - Exercises connect_foreign_local_ipc across public kernel exports, lazy
#   post-install import isolation, W020 portability scanning, live POSIX
#   AF_UNIX byte-stream sockets (including peer-UID ownership checks, backlog
#   retry, and deadline enforcement), and the Windows named-pipe connector
#   behind Win32ForeignPipeApi without requiring a Windows host.
# - Also tests load_win32_pipe_api against scoped fake pywin32/kernel32 modules
#   so the thin Win32 binding layer is covered alongside the pure-Python logic.
"""Unit and seam tests for ``connect_foreign_local_ipc``."""

from __future__ import annotations

import errno
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
from typing import Any

import pytest

import mobe.kernel as kernel_module
from mobe.kernel import (
    LocalIpcStream,
    connect_foreign_local_ipc,
    interface as kernel_interface,
    manysys,
)
from mobe.kernel.impl.manysys import ipc as manysys_ipc
from mobe.kernel.impl.manysys.ipc import foreign as foreign_pkg
from mobe.kernel.impl.manysys.ipc.foreign import posix as foreign_posix
from mobe.kernel.impl.manysys.ipc.foreign import win32_api as foreign_win32_api
from mobe.kernel.impl.manysys.ipc.foreign import windows as foreign_windows
from mobe.kernel.impl.manysys.ipc.foreign.windows import (
    Win32CallError,
)
from tests.support.runtime._tmp import mobe_test_tmp_root

_ROOT = Path(__file__).resolve().parents[5]
_PORTABILITY_SCRIPT = _ROOT / "scripts" / "ci" / "check_windows_portability.py"
_CURRENT_SID = "S-1-5-21-100000001-200000002-300000003-1001"
_OTHER_USER_SID = "S-1-5-21-100000001-200000002-300000003-1002"
_SYSTEM_SID = "S-1-5-18"
_ADMINS_SID = "S-1-5-32-544"
_EVERYONE_SID = "S-1-1-0"
_USERS_SID = "S-1-5-32-545"
_AUTH_USERS_SID = "S-1-5-11"
_FILE_ALL_ACCESS = 0x001F01FF
_GENERIC_ALL = 0x10000000
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_INHERIT_ONLY_ACE = 0x8


class _FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, duration: float) -> None:
        self.sleeps.append(duration)
        self.now += max(0.0, duration)


class _FakeOperation:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.closed = False
        self.pending = False
        self.cancelled = False
        self.kind = ""
        self.data = b""
        self.error: int | None = None


class _FakeHandle:
    def __init__(self) -> None:
        self.closed = False
        self.close_count = 0


class _FakeWin32ForeignPipeApi:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.current_sid = _CURRENT_SID
        self.server_sid: str | BaseException = _CURRENT_SID
        self.dacl_aces: tuple[tuple[int, int, int, str], ...] | None | BaseException = (
            (0, 0, _FILE_ALL_ACCESS, _SYSTEM_SID),
            (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
        )
        self.open_plan: list[int | _FakeHandle] = []
        self.open_calls: list[str] = []
        self.handles: list[_FakeHandle] = []
        self.operations: list[_FakeOperation] = []
        self.active_ops: dict[_FakeHandle, list[_FakeOperation]] = {}
        self.inbound: bytearray = bytearray()
        self.outbound: bytearray = bytearray()
        self.block_reads = False
        self.read_started = threading.Event()
        self.cancel_called = threading.Event()
        self.release_settlement: threading.Event | None = None
        self.in_settlement = threading.Event()
        self.read_error: int | None = None
        self.write_error: int | None = None
        self.write_chunk_limit: int | None = None
        self.connected = True
        self.violations: list[str] = []

    def open_pipe(self, name: str) -> _FakeHandle:
        self.open_calls.append(name)
        if self.open_plan:
            step = self.open_plan.pop(0)
            if isinstance(step, int):
                raise Win32CallError(step, f"winerror {step}")
            self.handles.append(step)
            return step
        handle = _FakeHandle()
        self.handles.append(handle)
        return handle

    def close_handle(self, handle: _FakeHandle) -> None:
        with self._lock:
            for op in self.active_ops.get(handle, ()):
                if op.pending:
                    self.violations.append("handle closed while overlapped I/O pending")
            handle.close_count += 1
            if handle.closed:
                self.violations.append("handle closed more than once")
            handle.closed = True

    def current_user_sid(self) -> str:
        return self.current_sid

    def pipe_server_user_sid(self, handle: _FakeHandle) -> str:
        if handle.closed:
            self.violations.append("pipe_server_user_sid on closed handle")
        if isinstance(self.server_sid, BaseException):
            raise self.server_sid
        return self.server_sid

    def pipe_dacl_aces(
        self, handle: _FakeHandle
    ) -> tuple[tuple[int, int, int, str], ...] | None:
        if handle.closed:
            self.violations.append("pipe_dacl_aces on closed handle")
        if isinstance(self.dacl_aces, BaseException):
            raise self.dacl_aces
        return self.dacl_aces

    def create_overlapped(self) -> _FakeOperation:
        op = _FakeOperation()
        self.operations.append(op)
        return op

    def close_overlapped(self, operation: _FakeOperation) -> None:
        if operation.pending:
            self.violations.append("overlapped closed while pending")
        if operation.closed:
            self.violations.append("overlapped closed more than once")
        operation.closed = True

    def start_read(
        self, handle: _FakeHandle, size: int, operation: _FakeOperation
    ) -> bytearray:
        if handle.closed:
            self.violations.append("start_read on closed handle")
        if self.read_error is not None:
            raise Win32CallError(self.read_error, "immediate read error")
        buffer = bytearray(size)
        with self._lock:
            operation.kind = "read"
            operation.pending = True
            self.active_ops.setdefault(handle, []).append(operation)
            if not self.block_reads:
                chunk = bytes(self.inbound[:size])
                del self.inbound[:size]
                buffer[: len(chunk)] = chunk
                operation.data = chunk
                if not chunk and not self.connected:
                    operation.error = 109
                operation.event.set()
        self.read_started.set()
        return buffer

    def start_write(
        self, handle: _FakeHandle, data: bytes, operation: _FakeOperation
    ) -> None:
        if handle.closed:
            self.violations.append("start_write on closed handle")
        if self.write_error is not None:
            raise Win32CallError(self.write_error, "immediate write error")
        with self._lock:
            operation.kind = "write"
            operation.pending = True
            self.active_ops.setdefault(handle, []).append(operation)
            limit = len(data) if self.write_chunk_limit is None else self.write_chunk_limit
            written = bytes(data[:limit])
            self.outbound.extend(written)
            operation.data = written
            operation.event.set()

    def wait_overlapped(
        self, operation: _FakeOperation, timeout: float | None
    ) -> bool:
        if operation.closed:
            self.violations.append("wait_overlapped on closed operation")
        wait_seconds = 5.0 if timeout is None else max(0.0, timeout)
        return operation.event.wait(wait_seconds)

    def finish_overlapped(
        self, handle: _FakeHandle, operation: _FakeOperation
    ) -> int:
        if handle.closed:
            self.violations.append("finish_overlapped on closed handle")
        if operation.closed:
            self.violations.append("finish_overlapped on closed operation")
        self.in_settlement.set()
        if self.release_settlement is not None:
            assert self.release_settlement.wait(2.0)
            if handle.closed:
                self.violations.append("handle closed during finish_overlapped")
        with self._lock:
            operation.pending = False
            if operation.cancelled:
                raise Win32CallError(995, "operation aborted")
            if operation.error is not None:
                raise Win32CallError(operation.error, f"winerror {operation.error}")
            return len(operation.data)

    def cancel_io(self, handle: _FakeHandle) -> None:
        if handle.closed:
            self.violations.append("cancel_io on closed handle")
            raise AssertionError("cancel_io on closed handle")
        with self._lock:
            for op in self.active_ops.get(handle, ()):
                if op.pending:
                    op.cancelled = True
                    op.event.set()
        self.cancel_called.set()

    def peek_connected(self, handle: _FakeHandle) -> bool:
        return not handle.closed and self.connected


@pytest.fixture
def short_ipc_dir():
    root = Path(tempfile.mkdtemp(prefix="mobe-fipc-", dir=mobe_test_tmp_root()))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_public_surface_exports_connect_foreign_local_ipc() -> None:
    assert "connect_foreign_local_ipc" in manysys_ipc.__all__
    assert "connect_foreign_local_ipc" in manysys.__all__
    assert "connect_foreign_local_ipc" in kernel_interface.__all__
    assert "connect_foreign_local_ipc" in kernel_module.__all__
    assert kernel_module.connect_foreign_local_ipc is kernel_interface.connect_foreign_local_ipc
    assert kernel_module.connect_foreign_local_ipc is manysys.connect_foreign_local_ipc
    assert manysys.connect_foreign_local_ipc is manysys_ipc.connect_foreign_local_ipc


def test_importing_kernel_does_not_eagerly_load_foreign_or_windows_pipe() -> None:
    code = (
        "import sys\n"
        "import mobe.kernel\n"
        "for mod in (\n"
        "    'mobe.kernel.impl.manysys.ipc.foreign',\n"
        "    'mobe.kernel.impl.manysys.ipc.foreign.win32_api',\n"
        "    'mobe.kernel.impl.manysys.ipc.windows_pipe',\n"
        "):\n"
        "    assert mod not in sys.modules, f'{mod} imported eagerly'\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr


def test_windows_portability_gate_accepts_connect_foreign_local_ipc_in_daemon() -> None:
    spec = importlib.util.spec_from_file_location(
        "_portability_gate_check", _PORTABILITY_SCRIPT
    )
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    sample = (
        "from pathlib import Path\n"
        "from mobe.kernel import connect_foreign_local_ipc\n"
        "def dial(endpoint: Path) -> object:\n"
        "    return connect_foreign_local_ipc(endpoint, 5.0)\n"
    )
    findings = gate.scan_source(sample, "src/mobe/core/app/terminals/client/rpc.py")
    assert findings == []


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
def test_posix_connects_to_raw_foreign_unix_socket_and_streams_lines(
    short_ipc_dir: Path,
) -> None:
    sock_path = short_ipc_dir / "hc.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    os.chmod(sock_path, 0o600)
    server.listen(4)
    received: list[dict[str, Any]] = []

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            buf = bytearray()
            while b"\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
            req = json.loads(buf.split(b"\n", 1)[0])
            received.append(req)
            reply = {
                "jsonrpc": "2.0",
                "id": req["id"],
                "result": {"generation": 1, "version": "0.1.22", "framed": False},
            }
            event = {
                "jsonrpc": "2.0",
                "method": "heartbeat",
                "params": {"seq": 7},
            }
            conn.sendall(
                json.dumps(reply).encode("utf-8")
                + b"\n"
                + json.dumps(event).encode("utf-8")
                + b"\n"
            )

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        with connect_foreign_local_ipc(sock_path, 2.0) as stream:
            assert isinstance(stream, LocalIpcStream)
            stream.sendall(
                b'{"jsonrpc":"2.0","id":1,"method":"hello","params":{"generation":1,"framed":false}}\n'
            )
            payload = bytearray()
            while payload.count(b"\n") < 2:
                chunk = stream.recv(4096)
                assert chunk
                payload.extend(chunk)
            lines = [json.loads(line) for line in payload.splitlines()]
            assert lines[0]["result"]["version"] == "0.1.22"
            assert lines[1]["method"] == "heartbeat"
            assert received[0]["method"] == "hello"
    finally:
        server.close()
        worker.join(2.0)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
def test_posix_rejects_foreign_socket_owned_by_another_uid_and_closes_client(
    short_ipc_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sock_path = short_ipc_dir / "foreign.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(2)
    try:
        monkeypatch.setattr(
            foreign_posix, "read_peer_uid", lambda _sock: os.geteuid() + 1
        )
        with pytest.raises(PermissionError, match="another user"):
            connect_foreign_local_ipc(sock_path, 1.0)

        monkeypatch.setattr(foreign_posix, "read_peer_uid", lambda _sock: None)
        with pytest.raises(PermissionError, match="unavailable"):
            connect_foreign_local_ipc(sock_path, 1.0)

        def unreadable(_sock: object) -> int | None:
            raise OSError("bad peercred")

        monkeypatch.setattr(foreign_posix, "read_peer_uid", unreadable)
        with pytest.raises(PermissionError, match="verify"):
            connect_foreign_local_ipc(sock_path, 1.0)
    finally:
        server.close()


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
def test_posix_backlog_retry_honours_timeout_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_sockets: list[bool] = []
    attempts = 0

    class _BusySocket:
        def __init__(self, *_args: object) -> None:
            self.timeouts: list[float | None] = []

        def settimeout(self, value: float | None) -> None:
            self.timeouts.append(value)

        def connect(self, _address: str) -> None:
            nonlocal attempts
            attempts += 1
            raise OSError(errno.EAGAIN, "backlog full")

        def close(self) -> None:
            closed_sockets.append(True)

    clock = _FakeClock()
    monkeypatch.setattr(
        foreign_posix,
        "socket",
        types.SimpleNamespace(
            socket=_BusySocket,
            AF_UNIX=socket.AF_UNIX,
            SOCK_STREAM=socket.SOCK_STREAM,
        ),
    )
    with pytest.raises(TimeoutError):
        foreign_posix.connect_posix_foreign_socket(
            Path("busy.sock"), 0.035, clock=clock
        )
    assert attempts >= 3
    assert sum(clock.sleeps) == pytest.approx(0.035)
    assert closed_sockets == [True]


@pytest.mark.parametrize("bad_timeout", [-0.1, float("nan"), float("inf"), True, False])
def test_rejects_invalid_timeout_values(bad_timeout: Any) -> None:
    with pytest.raises(ValueError, match="timeout"):
        foreign_pkg.connect_foreign_local_ipc(
            Path(r"\\.\pipe\herdr-core-user-mobe-0123456789ab.sock"),
            bad_timeout,
        )


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "",
        r"C:\state\hc\core\hc.sock",
        "state/hc/core/hc.sock",
        r"\\remote-box\pipe\herdr-core-user-default.sock",
        r"\\.\pipe\\",
        "\\\\.\\pipe\\",
        r"\\.\pipe\.",
        r"\\.\pipe\..",
        r"\\.\pipe\nested\pipe.sock",
        "\\\\.\\pipe\\nul\x00byte",
        "\\\\.\\pipe\\" + ("a" * 248),
    ],
)
def test_windows_rejects_non_local_or_malformed_pipe_names_before_open(
    bad_endpoint: str,
) -> None:
    api = _FakeWin32ForeignPipeApi()
    with pytest.raises(OSError) as exc_info:
        foreign_windows.connect_windows_foreign_pipe(
            bad_endpoint, 1.0, api=api
        )
    assert exc_info.value.errno == errno.EINVAL
    assert api.open_calls == []


def test_windows_dispatch_connects_and_round_trips_hc_plain_jsonrpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _FakeWin32ForeignPipeApi()
    api.inbound.extend(
        b'{"jsonrpc":"2.0","id":1,"result":{"generation":1,"version":"0.1.22","framed":false}}\n'
    )
    monkeypatch.setattr(foreign_pkg.sys, "platform", "win32")
    pipe_path = Path(r"\\.\PIPE\herdr-core-acct-mobe-abcdef012345.sock")
    with foreign_pkg.connect_foreign_local_ipc(
        pipe_path, 2.5, win32_api=api
    ) as stream:
        assert isinstance(stream, LocalIpcStream)
        assert api.open_calls == [r"\\.\pipe\herdr-core-acct-mobe-abcdef012345.sock"]
        assert stream.peer_disconnected() is False
        assert stream.supports_tty_handoff() is False
        stream.sendall(
            b'{"jsonrpc":"2.0","id":1,"method":"hello","params":{"generation":1,"framed":false}}\n'
        )
        reply = json.loads(stream.recv(4096).decode("utf-8"))
        assert reply["result"]["version"] == "0.1.22"
        api.connected = False
        assert stream.recv(4096) == b""
        assert stream.peer_disconnected() is True
    assert bytes(api.outbound).startswith(b'{"jsonrpc":"2.0","id":1,"method":"hello"')
    assert len(api.handles) == 1 and api.handles[0].close_count == 1
    assert api.violations == []


@pytest.mark.parametrize(
    ("server_sid", "dacl_aces"),
    [
        pytest.param(
            _OTHER_USER_SID,
            (
                (0, 0, _FILE_ALL_ACCESS, _SYSTEM_SID),
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
            ),
            id="squatter-other-user-forged-dacl",
        ),
        pytest.param(
            Win32CallError(5, "access denied"),
            (
                (0, 0, _FILE_ALL_ACCESS, _SYSTEM_SID),
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
            ),
            id="unreadable-server-process-token",
        ),
        pytest.param(_CURRENT_SID, None, id="null-dacl"),
        pytest.param(_CURRENT_SID, (), id="empty-dacl"),
        pytest.param(
            _CURRENT_SID,
            (
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
                (0, 0, _FILE_ALL_ACCESS, _EVERYONE_SID),
            ),
            id="dacl-grants-everyone",
        ),
        pytest.param(
            _CURRENT_SID,
            (
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
                (0, 0, _FILE_ALL_ACCESS, _USERS_SID),
            ),
            id="dacl-grants-builtin-users",
        ),
        pytest.param(
            _CURRENT_SID,
            (
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
                (0, 0, _FILE_ALL_ACCESS, _AUTH_USERS_SID),
            ),
            id="dacl-grants-authenticated-users",
        ),
        pytest.param(
            _CURRENT_SID,
            (
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
                (0, 0, _FILE_ALL_ACCESS, _ADMINS_SID),
            ),
            id="dacl-grants-administrators-group",
        ),
        pytest.param(
            _CURRENT_SID,
            (
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
                (0, 0, _FILE_ALL_ACCESS, _OTHER_USER_SID),
            ),
            id="dacl-grants-another-user",
        ),
        pytest.param(
            _CURRENT_SID,
            (
                (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
                (9, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
            ),
            id="non-allow-ace-type",
        ),
        pytest.param(
            _CURRENT_SID,
            ((0, _INHERIT_ONLY_ACE, _FILE_ALL_ACCESS, _CURRENT_SID),),
            id="inherit-only-ace",
        ),
        pytest.param(
            _CURRENT_SID,
            ((0, 0, _GENERIC_READ, _CURRENT_SID),),
            id="read-only-missing-write",
        ),
        pytest.param(
            _CURRENT_SID,
            Win32CallError(5, "dacl unreadable"),
            id="dacl-query-error",
        ),
    ],
)
def test_windows_rejects_untrusted_server_or_unsafe_dacl_and_closes_handle(
    server_sid: str | BaseException,
    dacl_aces: tuple[tuple[int, int, int, str], ...] | None | BaseException,
) -> None:
    api = _FakeWin32ForeignPipeApi()
    api.server_sid = server_sid
    api.dacl_aces = dacl_aces
    with pytest.raises(PermissionError):
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            1.0,
            api=api,
        )
    assert len(api.handles) == 1
    assert api.handles[0].closed is True
    assert api.handles[0].close_count == 1
    assert api.violations == []


def test_windows_accepts_current_user_only_dacl_with_generic_rights() -> None:
    api = _FakeWin32ForeignPipeApi()
    api.dacl_aces = ((0, 0, _GENERIC_READ | _GENERIC_WRITE, _CURRENT_SID),)
    with foreign_windows.connect_windows_foreign_pipe(
        r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
        1.0,
        api=api,
    ) as stream:
        assert isinstance(stream, LocalIpcStream)
    assert api.handles[0].close_count == 1
    assert api.violations == []


def test_windows_pipe_busy_retries_until_available_and_honours_deadline() -> None:
    api = _FakeWin32ForeignPipeApi()
    ready = _FakeHandle()
    api.open_plan = [231, 231, ready]
    clock = _FakeClock()
    with foreign_windows.connect_windows_foreign_pipe(
        r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
        0.05,
        clock=clock,
        api=api,
    ) as stream:
        assert len(api.open_calls) == 3
        assert clock.sleeps == [0.01, 0.01]
        assert stream._transport._timeout == pytest.approx(0.03)

    busy_api = _FakeWin32ForeignPipeApi()
    busy_api.open_plan = [231, 231, 231, 231]
    busy_clock = _FakeClock()
    with pytest.raises(TimeoutError, match="timed out"):
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            0.025,
            clock=busy_clock,
            api=busy_api,
        )
    assert sum(busy_clock.sleeps) == pytest.approx(0.025)
    assert busy_api.handles == []

    missing_api = _FakeWin32ForeignPipeApi()
    missing_api.open_plan = [2]
    with pytest.raises(FileNotFoundError):
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            1.0,
            api=missing_api,
        )
    assert len(missing_api.open_calls) == 1

    denied_api = _FakeWin32ForeignPipeApi()
    denied_api.open_plan = [5]
    with pytest.raises(PermissionError):
        foreign_windows.connect_windows_foreign_pipe(
            r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
            1.0,
            api=denied_api,
        )
    assert len(denied_api.open_calls) == 1


def test_windows_stream_recv_timeout_and_multi_chunk_sendall() -> None:
    api = _FakeWin32ForeignPipeApi()
    api.block_reads = True
    api.write_chunk_limit = 3
    with foreign_windows.connect_windows_foreign_pipe(
        r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
        1.0,
        api=api,
    ) as stream:
        stream.settimeout(0.02)
        stream.sendall(b"abcdefg")
        assert bytes(api.outbound) == b"abcdefg"
        with pytest.raises(TimeoutError):
            stream.recv(64)
    assert api.violations == []


def test_windows_concurrent_close_cancels_blocking_recv_and_settles_without_error() -> None:
    api = _FakeWin32ForeignPipeApi()
    api.block_reads = True
    release_settlement = threading.Event()
    api.release_settlement = release_settlement

    stream = foreign_windows.connect_windows_foreign_pipe(
        r"\\.\pipe\herdr-core-acct-mobe-0123456789ab.sock",
        2.0,
        api=api,
    )
    stream.settimeout(30.0)
    handle = api.handles[0]
    read_outcomes: list[bytes | BaseException] = []
    close_done = threading.Event()
    close_errors: list[BaseException] = []

    def reader() -> None:
        try:
            read_outcomes.append(stream.recv(4096))
        except BaseException as error:
            read_outcomes.append(error)

    def closer() -> None:
        try:
            stream.close()
            stream.close()
        except BaseException as error:
            close_errors.append(error)
        finally:
            close_done.set()

    reader_thread = threading.Thread(target=reader)
    closer_thread = threading.Thread(target=closer)
    reader_thread.start()
    try:
        assert api.read_started.wait(2.0)
        closer_thread.start()
        assert api.cancel_called.wait(2.0)
        assert api.in_settlement.wait(2.0)
        assert not handle.closed
        assert not close_done.is_set()
        release_settlement.set()
        closer_thread.join(2.0)
        reader_thread.join(2.0)
        assert not closer_thread.is_alive()
        assert not reader_thread.is_alive()
        assert close_errors == []
        assert close_done.is_set()
        assert handle.closed is True and handle.close_count == 1
        assert len(read_outcomes) == 1
        assert read_outcomes[0] == b"" or isinstance(read_outcomes[0], OSError)
        assert api.violations == []
        assert all(op.closed for op in api.operations)
    finally:
        release_settlement.set()
        closer_thread.join(2.0)
        reader_thread.join(2.0)


def test_win32_api_adapter_maps_flags_sids_dacl_and_closes_handles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_tokens: list[str] = []
    closed_processes: list[int] = []
    create_file_args: list[tuple[Any, ...]] = []

    class _PyWinError(Exception):
        def __init__(self, code: int) -> None:
            self.winerror = code
            super().__init__(code)

    class _Token:
        def __init__(self, label: str, sid: str) -> None:
            self.label = label
            self.sid = sid

        def Close(self) -> None:
            closed_tokens.append(self.label)

    class _ProcHandle:
        def __init__(self, pid: int, sid: str) -> None:
            self.pid = pid
            self.sid = sid

        def Close(self) -> None:
            closed_processes.append(self.pid)

    class _PipeHandle:
        def __int__(self) -> int:
            return 77

        def Close(self) -> None:
            return None

    class _Dacl:
        def GetAceCount(self) -> int:
            return 2

        def GetAce(self, index: int) -> Any:
            if index == 0:
                return ((0, 0), _FILE_ALL_ACCESS, _SYSTEM_SID)
            return (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID)

    class _Descriptor:
        def GetSecurityDescriptorDacl(self) -> _Dacl:
            return _Dacl()

    class _Kernel32:
        def GetNamedPipeServerProcessId(self, handle: int, out_pid: Any) -> int:
            assert handle == 77
            out_pid._obj.value = 4242
            return 1

        def CancelIoEx(self, _handle: int, _ov: Any) -> int:
            return 1

    with monkeypatch.context() as mp:
        for mod_name in (
            "pywintypes",
            "win32api",
            "win32con",
            "win32event",
            "win32file",
            "win32pipe",
            "win32security",
        ):
            mp.setitem(sys.modules, mod_name, types.ModuleType(mod_name))

        sys.modules["pywintypes"].error = _PyWinError  # type: ignore[attr-defined]
        sys.modules["pywintypes"].OVERLAPPED = lambda: types.SimpleNamespace(hEvent=None)  # type: ignore[attr-defined]

        sys.modules["win32api"].GetCurrentProcess = lambda: "self-proc"  # type: ignore[attr-defined]
        sys.modules["win32api"].OpenProcess = (  # type: ignore[attr-defined]
            lambda access, inherit, pid: (
                assert_eq := (access == 0x1000 and inherit is False and pid == 4242),
                _ProcHandle(pid, _CURRENT_SID) if assert_eq else None,
            )[1]
        )

        sys.modules["win32con"].TOKEN_QUERY = 0x0008  # type: ignore[attr-defined]
        sys.modules["win32con"].GENERIC_READ = _GENERIC_READ  # type: ignore[attr-defined]
        sys.modules["win32con"].GENERIC_WRITE = _GENERIC_WRITE  # type: ignore[attr-defined]
        sys.modules["win32con"].OPEN_EXISTING = 3  # type: ignore[attr-defined]

        sys.modules["win32event"].INFINITE = 0xFFFFFFFF  # type: ignore[attr-defined]
        sys.modules["win32event"].WAIT_OBJECT_0 = 0  # type: ignore[attr-defined]
        sys.modules["win32event"].WAIT_TIMEOUT = 258  # type: ignore[attr-defined]
        sys.modules["win32event"].CreateEvent = (  # type: ignore[attr-defined]
            lambda *_a: types.SimpleNamespace(Close=lambda: None)
        )
        sys.modules["win32event"].WaitForSingleObject = lambda _ev, _ms: 0  # type: ignore[attr-defined]

        def fake_create_file(*args: Any) -> _PipeHandle:
            create_file_args.append(args)
            return _PipeHandle()

        sys.modules["win32file"].FILE_FLAG_OVERLAPPED = 0x40000000  # type: ignore[attr-defined]
        sys.modules["win32file"].CreateFile = fake_create_file  # type: ignore[attr-defined]
        sys.modules["win32file"].ReadFile = lambda _h, n, _ov: (997, bytearray(b"ok" + b"\x00" * (n - 2)))  # type: ignore[attr-defined]
        sys.modules["win32file"].WriteFile = lambda _h, _d, _ov: (997, 0)  # type: ignore[attr-defined]
        sys.modules["win32file"].GetOverlappedResult = lambda _h, _ov, _w: 2  # type: ignore[attr-defined]

        sys.modules["win32pipe"].PeekNamedPipe = lambda _h, _n: (b"", 0, 0)  # type: ignore[attr-defined]

        def open_token(proc: Any, access: int) -> _Token:
            assert access == 0x0008
            if proc == "self-proc":
                return _Token("self", _CURRENT_SID)
            assert isinstance(proc, _ProcHandle)
            return _Token(f"pid-{proc.pid}", proc.sid)

        sys.modules["win32security"].TokenUser = 1  # type: ignore[attr-defined]
        sys.modules["win32security"].SE_KERNEL_OBJECT = 6  # type: ignore[attr-defined]
        sys.modules["win32security"].DACL_SECURITY_INFORMATION = 4  # type: ignore[attr-defined]
        sys.modules["win32security"].OpenProcessToken = open_token  # type: ignore[attr-defined]
        sys.modules["win32security"].GetTokenInformation = lambda tok, _cls: (tok.sid, 0)  # type: ignore[attr-defined]
        sys.modules["win32security"].ConvertSidToStringSid = lambda sid: str(sid)  # type: ignore[attr-defined]
        sys.modules["win32security"].GetSecurityInfo = (  # type: ignore[attr-defined]
            lambda _h, obj_type, info: (
                _Descriptor() if (obj_type, info) == (6, 4) else None
            )
        )

        api = foreign_win32_api.load_win32_pipe_api(kernel32_loader=lambda: _Kernel32())
        pipe_handle = api.open_pipe(r"\\.\pipe\herdr-core-acct-s.sock")
        assert create_file_args == [
            (
                r"\\.\pipe\herdr-core-acct-s.sock",
                _GENERIC_READ | _GENERIC_WRITE,
                0,
                None,
                3,
                0x40000000 | 0x00100000,
                None,
            )
        ]
        assert api.current_user_sid() == _CURRENT_SID
        assert api.pipe_server_user_sid(pipe_handle) == _CURRENT_SID
        assert api.pipe_dacl_aces(pipe_handle) == (
            (0, 0, _FILE_ALL_ACCESS, _SYSTEM_SID),
            (0, 0, _FILE_ALL_ACCESS, _CURRENT_SID),
        )
        assert closed_tokens == ["self", "pid-4242"]
        assert closed_processes == [4242]
