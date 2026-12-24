# Decision record (test_windows_pipe_stream, 2026-12-24):
# - Reads, writes, time-outs, shutdown and close of ForeignPipeStream, on any
#   host, through FakeWin32ForeignPipeApi. The settle limit is shortened where a
#   test makes cancellation fail.
"""Overlapped I/O of the foreign Windows pipe stream through the fake seam."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import socket
import threading
import time
from typing import Any

import pytest

from mobe.kernel import LocalIpcStream
from mobe.kernel.impl.manysys.ipc.foreign import windows as foreign_windows
from tests.kernel.ipc.local_ipc.foreign.fake_pipe_api import (
    PIPE,
    FakeWin32ForeignPipeApi,
)


def _open(api: FakeWin32ForeignPipeApi, timeout: float | None) -> LocalIpcStream:
    stream = foreign_windows.connect_windows_foreign_pipe(PIPE, 1.0, api=api)
    stream.settimeout(timeout)
    return stream


@contextmanager
def _in_thread(call: Callable[[], Any], unblock: Callable[[], None]) -> Iterator[Callable[[], Any]]:
    outcomes: list[Any] = []

    def run() -> None:
        try:
            outcomes.append(call())
        except BaseException as error:
            outcomes.append(error)

    def result() -> Any:
        worker.join(5.0)
        assert not worker.is_alive()
        return outcomes[0]

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        yield result
    finally:
        unblock()
        worker.join(5.0)


def test_windows_stream_recv_timeout_and_multi_chunk_sendall() -> None:
    api = FakeWin32ForeignPipeApi()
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
    api = FakeWin32ForeignPipeApi()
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
        stream.close()
        if closer_thread.ident is not None:
            closer_thread.join(2.0)
        reader_thread.join(2.0)


def test_write_time_out_cancels_and_reports_a_time_out() -> None:
    api = FakeWin32ForeignPipeApi()
    api.block_writes = True
    with _open(api, 0.02) as stream:
        with pytest.raises(TimeoutError):
            stream.sendall(b"request")
        assert api.operations[0].cancelled and api.operations[0].closed
    assert api.violations == []


def test_close_ends_a_blocked_write() -> None:
    api = FakeWin32ForeignPipeApi()
    api.block_writes = True
    stream = _open(api, 30.0)
    with _in_thread(lambda: stream.sendall(b"request"), stream.close) as result:
        assert api.write_started.wait(2.0)
        stream.close()
        assert isinstance(result(), OSError) and not isinstance(result(), TimeoutError)
    assert api.handles[0].close_count == 1
    assert api.violations == []


def test_write_time_out_never_touches_a_blocked_read() -> None:
    api = FakeWin32ForeignPipeApi()
    api.block_reads = True
    stream = _open(api, None)
    with _in_thread(lambda: stream.recv(16), stream.close) as result:
        assert api.read_started.wait(2.0)
        stream.settimeout(0.05)
        with pytest.raises(TimeoutError):
            stream.sendall(b"request")
        read = api.operations[0]
        assert len(api.operations) == 1 and read.pending and not read.cancelled
        stream.close()
        assert result() == b""
    assert api.violations == []


def test_an_abort_nobody_here_asked_for_is_not_an_end_of_stream() -> None:
    api = FakeWin32ForeignPipeApi()
    api.block_reads = True
    stream = _open(api, None)
    with _in_thread(lambda: stream.recv(16), stream.close) as result:
        assert api.read_started.wait(2.0)
        api.cancel_io(api.handles[0])
        assert isinstance(result(), OSError)
    assert api.violations == []


def test_shutdown_wakes_a_blocked_read_and_ends_later_operations() -> None:
    api = FakeWin32ForeignPipeApi()
    api.block_reads = True
    stream = _open(api, None)
    with _in_thread(lambda: stream.recv(16), stream.close) as result:
        assert api.read_started.wait(2.0)
        stream.shutdown(socket.SHUT_RDWR)
        assert result() == b""
        started = len(api.operations)
        assert stream.recv(16) == b""
        with pytest.raises(OSError):
            stream.sendall(b"request")
        assert len(api.operations) == started
        assert stream.peer_disconnected() is True
        assert api.handles[0].closed is False
        stream.close()
    assert api.handles[0].close_count == 1
    assert api.violations == []


def test_shutdown_between_the_check_and_the_start_of_a_read_still_ends_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = FakeWin32ForeignPipeApi()
    api.block_reads = True
    stream = _open(api, 5.0)
    create = api.create_overlapped

    def shut_down_first() -> Any:
        stream.shutdown(socket.SHUT_RDWR)
        return create()

    monkeypatch.setattr(api, "create_overlapped", shut_down_first)
    began = time.monotonic()
    assert stream.recv(16) == b""
    assert time.monotonic() - began < 4.0
    stream.close()
    assert api.violations == []


def test_failed_cancel_keeps_the_buffer_and_ends_within_the_settle_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    abandoned: list[tuple[Any, Any]] = []
    monkeypatch.setattr(foreign_windows, "_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(foreign_windows, "_ABANDONED", abandoned)
    api = FakeWin32ForeignPipeApi()
    api.block_reads = True
    api.cancel_error = 5
    stream = _open(api, 0.02)
    with pytest.raises(OSError, match="did not end") as failure:
        stream.recv(16)
    assert not isinstance(failure.value, TimeoutError)
    operation = api.operations[0]
    assert [item[0] for item in abandoned] == [operation]
    assert len(abandoned[0][1]) == 16
    assert operation.closed is False
    assert "cannot cancel named pipe I/O" in caplog.text
    assert stream.recv(16) == b"" and len(api.operations) == 1
    stream.close()
    assert api.handles[0].close_count == 1


def test_close_leaves_the_handle_to_an_operation_that_does_not_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(foreign_windows, "_SETTLE_SECONDS", 0.05)
    api = FakeWin32ForeignPipeApi()
    api.block_reads = True
    api.cancel_error = 5
    stream = _open(api, None)

    def let_go() -> None:
        api.cancel_error = None
        if api.operations[0].pending:
            api.cancel_io(api.handles[0])

    with _in_thread(lambda: stream.recv(16), let_go) as result:
        assert api.read_started.wait(2.0)
        stream.close()
        assert api.handles[0].closed is False
        let_go()
        assert result() == b""
    assert api.handles[0].close_count == 1
    assert api.violations == []


@pytest.mark.parametrize("winerror", [109, 232, 233])
def test_broken_pipe_ends_a_read_and_fails_a_write(winerror: int) -> None:
    api = FakeWin32ForeignPipeApi()
    api.read_error = winerror
    api.write_error = winerror
    with _open(api, 1.0) as stream:
        assert stream.recv(16) == b""
        with pytest.raises(OSError):
            stream.sendall(b"request")
    assert all(operation.closed for operation in api.operations)
    assert api.violations == []
