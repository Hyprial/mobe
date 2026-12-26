# Decision record (fake_pipe_api, 2026-12-24):
# - In-memory Win32ForeignPipeApi shared by the foreign-pipe test modules. It
#   records misuse (I/O on a closed handle, an event closed while its operation
#   is pending) in ``violations``. Like CancelIoEx with no OVERLAPPED, its
#   ``cancel_io`` cancels every pending operation of the handle, and a wait
#   without a time limit has no end.
"""Fake Win32 seam, clock and SIDs for foreign named-pipe tests."""

from __future__ import annotations

import threading

from mobe.kernel.impl.manysys.ipc.foreign.windows import (
    PipeClientIdentity,
    Win32CallError,
)

PIPE = r"\\.\pipe\hc-mobe-0123456789ab.sock"
CURRENT_SID = "S-1-5-21-100000001-200000002-300000003-1001"
OTHER_USER_SID = "S-1-5-21-100000001-200000002-300000003-1002"
SYSTEM_SID = "S-1-5-18"
ADMINS_SID = "S-1-5-32-544"
FILE_ALL_ACCESS = 0x001F01FF


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, duration: float) -> None:
        self.sleeps.append(duration)
        self.now += max(0.0, duration)


class FakeOperation:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.closed = False
        self.pending = False
        self.cancelled = False
        self.kind = ""
        self.data = b""
        self.buffer: bytes | bytearray | None = None
        self.error: int | None = None


class FakeHandle:
    def __init__(self) -> None:
        self.closed = False
        self.close_count = 0


class FakeWin32ForeignPipeApi:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.identity = PipeClientIdentity(CURRENT_SID, CURRENT_SID, False)
        self.owner_sid: str | None = CURRENT_SID
        self.server_sid: str | BaseException = CURRENT_SID
        self.dacl_aces: tuple[tuple[int, int, int, str], ...] | None | BaseException = (
            (0, 0, FILE_ALL_ACCESS, SYSTEM_SID),
            (0, 0, FILE_ALL_ACCESS, CURRENT_SID),
        )
        self.open_plan: list[int | FakeHandle] = []
        self.open_calls: list[str] = []
        self.handles: list[FakeHandle] = []
        self.operations: list[FakeOperation] = []
        self.active_ops: dict[FakeHandle, list[FakeOperation]] = {}
        self.inbound: bytearray = bytearray()
        self.outbound: bytearray = bytearray()
        self.block_reads = False
        self.block_writes = False
        self.cancel_error: int | None = None
        self.close_error: int | None = None
        self.result_incomplete = False
        self.waits: list[float | None] = []
        self.write_started = threading.Event()
        self.read_started = threading.Event()
        self.cancel_called = threading.Event()
        self.release_settlement: threading.Event | None = None
        self.in_settlement = threading.Event()
        self.read_error: int | None = None
        self.write_error: int | None = None
        self.write_chunk_limit: int | None = None
        self.connected = True
        self.violations: list[str] = []

    def open_pipe(self, name: str) -> FakeHandle:
        self.open_calls.append(name)
        if self.open_plan:
            step = self.open_plan.pop(0)
            if isinstance(step, int):
                raise Win32CallError(step, f"winerror {step}")
            self.handles.append(step)
            return step
        handle = FakeHandle()
        self.handles.append(handle)
        return handle

    def close_handle(self, handle: FakeHandle) -> None:
        with self._lock:
            for op in self.active_ops.get(handle, ()):
                if op.pending:
                    self.violations.append("handle closed while overlapped I/O pending")
            handle.close_count += 1
            if handle.closed:
                self.violations.append("handle closed more than once")
            handle.closed = True
        if self.close_error is not None:
            raise Win32CallError(self.close_error, "close failed")

    def client_identity(self) -> PipeClientIdentity:
        return self.identity

    def pipe_server_user_sid(self, handle: FakeHandle) -> str:
        if handle.closed:
            self.violations.append("pipe_server_user_sid on closed handle")
        if isinstance(self.server_sid, BaseException):
            raise self.server_sid
        return self.server_sid

    def pipe_security(
        self, handle: FakeHandle
    ) -> tuple[str | None, tuple[tuple[int, int, int, str], ...] | None]:
        if handle.closed:
            self.violations.append("pipe_security on closed handle")
        if isinstance(self.dacl_aces, BaseException):
            raise self.dacl_aces
        return self.owner_sid, self.dacl_aces

    def create_overlapped(self) -> FakeOperation:
        op = FakeOperation()
        self.operations.append(op)
        return op

    def close_overlapped(self, operation: FakeOperation) -> None:
        if operation.pending:
            self.violations.append("overlapped closed while pending")
        if operation.closed:
            self.violations.append("overlapped closed more than once")
        operation.closed = True
        if self.close_error is not None:
            raise Win32CallError(self.close_error, "close failed")

    def create_read_buffer(self, size: int) -> bytearray:
        return bytearray(size)

    def start_read(
        self, handle: FakeHandle, buffer: bytearray, operation: FakeOperation
    ) -> None:
        if handle.closed:
            self.violations.append("start_read on closed handle")
        if self.read_error is not None:
            raise Win32CallError(self.read_error, "immediate read error")
        size = len(buffer)
        with self._lock:
            operation.kind = "read"
            operation.buffer = buffer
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

    def start_write(
        self, handle: FakeHandle, data: bytes, operation: FakeOperation
    ) -> None:
        if handle.closed:
            self.violations.append("start_write on closed handle")
        if self.write_error is not None:
            raise Win32CallError(self.write_error, "immediate write error")
        with self._lock:
            operation.kind = "write"
            operation.buffer = data
            operation.pending = True
            self.active_ops.setdefault(handle, []).append(operation)
            self.write_started.set()
            if self.block_writes:
                return
            limit = len(data) if self.write_chunk_limit is None else self.write_chunk_limit
            written = bytes(data[:limit])
            self.outbound.extend(written)
            operation.data = written
            operation.event.set()

    def wait_overlapped(
        self, operation: FakeOperation, timeout: float | None
    ) -> bool:
        if operation.closed:
            self.violations.append("wait_overlapped on closed operation")
        self.waits.append(timeout)
        return operation.event.wait(None if timeout is None else max(0.0, timeout))

    def finish_overlapped(
        self, handle: FakeHandle, operation: FakeOperation, timeout: float
    ) -> int:
        if handle.closed:
            self.violations.append("finish_overlapped on closed handle")
        if operation.closed:
            self.violations.append("finish_overlapped on closed operation")
        self.in_settlement.set()
        if self.result_incomplete:
            raise Win32CallError(996, "incomplete")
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

    def cancel_io(self, handle: FakeHandle) -> None:
        if handle.closed:
            self.violations.append("cancel_io on closed handle")
            raise AssertionError("cancel_io on closed handle")
        if self.cancel_error is not None:
            self.cancel_called.set()
            raise Win32CallError(self.cancel_error, "cancel failed")
        with self._lock:
            for op in self.active_ops.get(handle, ()):
                if op.pending:
                    op.cancelled = True
                    op.event.set()
        self.cancel_called.set()

    def peek_connected(self, handle: FakeHandle) -> bool:
        return not handle.closed and self.connected
