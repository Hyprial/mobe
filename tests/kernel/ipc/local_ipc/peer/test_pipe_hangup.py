"""Probe a live named pipe and cover non-consuming disconnect checks on every host.

A subscription asks whether its client left while its own response write holds the
stream (#2722). Each such write runs on a daemon thread with a bounded join, so a
write that waits for its own lock fails the test instead of hanging it.
"""

import threading
import time

import pytest

from mobe.kernel import LocalIpcStream
from tests.kernel.ipc.local_ipc import test_win32_pipe as pipes
from tests.kernel.ipc.local_ipc.test_contract import close_pair, connect_pair, read_frame

fake_pipe_module = pipes.fake_pipe_module


@pytest.mark.parametrize("code", [109, 232, 233])
def test_pipe_hangup_probe_preserves_pending_bytes(fake_pipe_module, monkeypatch, code):
    module, _ = fake_pipe_module
    handle = object()
    stream = LocalIpcStream(module.PipeStream(handle))
    calls = []

    def peek(current, size):
        calls.append((current, size))
        if len(calls) > 1:
            raise pipes._FakeWinError(code)
        return b"x", 1, 0

    monkeypatch.setattr(module.win32pipe, "PeekNamedPipe", peek, raising=False)
    assert not stream.peer_disconnected()
    assert stream.peer_disconnected()
    assert calls == [(handle, 1), (handle, 1)]


@pipes._WIN32_ONLY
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


class _Write:
    """One response write whose stop check asks the same stream about its client."""

    def __init__(self, stream, frame):
        self.outcome = None
        self.polled = threading.Event()

        def stopped():
            gone = stream.peer_disconnected()
            self.polled.set()
            return gone

        def write():
            try:
                self.outcome = stream.send_response(
                    frame, timeout=30.0, poll_interval=0.05, should_stop=stopped,
                )
            except OSError as error:
                self.outcome = error

        self.thread = threading.Thread(target=write, daemon=True)
        self.thread.start()

    def finish(self, seconds=5.0):
        self.thread.join(seconds)
        assert not self.thread.is_alive(), "the response write is blocked on its own stream"
        return self.outcome


@pipes._WIN32_ONLY
def test_native_response_reaches_a_client_the_stop_check_probes(tmp_path):
    pair = connect_pair(tmp_path / "daemon.sock")
    write = _Write(pair.stream, b'{"seq":1}\n')
    assert write.finish() is True
    try:
        assert read_frame(pair.client) == {"seq": 1}
    finally:
        close_pair(pair)


@pipes._WIN32_ONLY
def test_native_client_leaving_mid_write_ends_the_response(tmp_path):
    pair = connect_pair(tmp_path / "daemon.sock")
    write = _Write(pair.stream, b"x" * (4 * 1024 * 1024))
    assert write.polled.wait(5), "the stop check never returned"
    time.sleep(0.2)
    assert write.thread.is_alive()
    pair.client.close()
    outcome = write.finish()
    assert outcome is False or isinstance(outcome, OSError)
    assert not isinstance(outcome, TimeoutError)
    close_pair(pair)


@pipes._WIN32_ONLY
def test_native_close_during_a_probed_write_waits_for_settlement(tmp_path):
    pair = connect_pair(tmp_path / "daemon.sock")
    write = _Write(pair.stream, b"x" * (4 * 1024 * 1024))
    assert write.polled.wait(5), "the stop check never returned"
    time.sleep(0.2)
    assert write.thread.is_alive()
    with pytest.raises(BlockingIOError):
        pair.stream.close()
    outcome = write.finish()
    assert outcome is False or isinstance(outcome, OSError)
    assert pair.stream._transport.handle is None
    close_pair(pair)
