"""Probe a live named pipe and cover non-consuming disconnect checks on every host."""

import time

import pytest

from mobe.kernel import LocalIpcStream
from tests.kernel.ipc.local_ipc import test_win32_pipe as pipes
from tests.kernel.ipc.local_ipc.test_contract import close_pair, connect_pair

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
