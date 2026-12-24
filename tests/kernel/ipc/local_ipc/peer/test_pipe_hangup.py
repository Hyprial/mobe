"""Named-pipe peers: the pipe owner clients verify, and non-consuming disconnect checks."""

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


def test_the_listener_names_the_current_user_as_pipe_owner(fake_pipe_module, tmp_path):
    module, io = fake_pipe_module
    listener = module.PipeListener(tmp_path / "daemon.sock")
    try:
        descriptor = io.create_calls[0][-1].SECURITY_DESCRIPTOR
        assert descriptor.owner == ("S-1-5-21-fake", False)
    finally:
        listener.close()


@pipes._WIN32_ONLY
def test_native_pipe_is_owned_by_the_current_user_and_still_connects(tmp_path):
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    pair = connect_pair(tmp_path / "daemon.sock")
    try:
        owner = win32security.GetSecurityInfo(
            pair.client._transport.handle,
            win32security.SE_KERNEL_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION,
        ).GetSecurityDescriptorOwner()
        assert owner == user
        pair.client.sendall(b'{"id":"owner"}\n')
        assert pipes.read_frame(pair.stream) == {"id": "owner"}
    finally:
        close_pair(pair)
