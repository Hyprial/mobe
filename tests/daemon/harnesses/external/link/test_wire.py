"""Exercise the daemon's private relay with a controlled host and local kernel IPC."""

from base64 import b64decode, b64encode
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
from threading import Event
from time import monotonic, sleep

import pytest

from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import connect_local_ipc

from ..test_session import fixture


@contextmanager
def directory():
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp).resolve()


def packet(data):
    encoded = json.dumps(data).encode()
    return len(encoded).to_bytes(4, "big") + encoded


def read_all(stream, remaining):
    output = bytearray()
    while remaining:
        block = stream.recv(remaining)
        if not block:
            raise EOFError
        output.extend(block)
        remaining -= len(block)
    return bytes(output)


def read(stream):
    count = int.from_bytes(read_all(stream, 4), "big")
    assert 0 < count <= 8 * 1024 * 1024
    return json.loads(read_all(stream, count))


def wait_for(predicate):
    deadline = monotonic() + 4
    while not predicate():
        if monotonic() >= deadline:
            pytest.fail("condition not observed")
        sleep(.01)


class Host:
    def __init__(self, stream, key):
        self.stream, self.key = stream, key
        self.challenges = []
        self.stream.settimeout(3)

    @staticmethod
    def request(action, operation, params):
        from mobe.core.runtime.harness.external import PROTOCOL, REQUIRED

        request = {"operation": operation, "action": action, "params": params}
        if action == "open":
            request.update(execution="run", protocol=PROTOCOL, capabilities=sorted(REQUIRED))
        return request

    def ask(self, action, op="n", **params):
        self.stream.sendall(packet(self.request(action, op, params)))
        challenge = read(self.stream)
        if challenge["kind"] != "challenge":
            return challenge
        ticket = b64decode(challenge["data"], validate=True)
        self.challenges.append(json.loads(ticket))
        self.stream.sendall(packet({"signature": b64encode(self.key.sign(ticket)).decode()}))
        return read(self.stream)


class Harness:
    def __init__(self, path, *, host="not-a-chat-host"):
        from mobe.core.app.terminals.connector.external import MemberRelay

        session, self.key = fixture(host)
        self.binding, self.launch, self.epoch = session.binding, session.launch, session.epoch
        self.now = 100
        self.calls = []
        self.path = path
        self.pid = os.getpid()
        self.receipt = ObservedTerminal(
            MemberTerminalKey("agent", "main", "tui"), "hc-terminal", TerminalEvidence.LIVE,
            "spec", "core", self.launch, self.pid,
        )
        self.observed = self.receipt
        self.received = lambda call, live: {"value": call.action}
        self.relay = MemberRelay(
            path, current=lambda: (self.binding, self.launch, self.epoch),
            observed=self.receipt, terminal=lambda: self.observed, invoke=self.invoke,
            clock=lambda: self.now,
        )

    def invoke(self, call, live):
        live()
        self.calls.append(call)
        return self.received(call, live)

    def bind_program(self, pid):
        self.pid = pid
        self.observed = replace(self.receipt, process_pid=pid)
        self.relay.observed = self.observed

    def __enter__(self):
        self.relay.start()
        return self

    def __exit__(self, *_):
        self.relay.close()

    @contextmanager
    def connect(self, key=None):
        with connect_local_ipc(self.path, 3) as stream:
            yield Host(stream, key or self.key)


@pytest.fixture
def harness():
    if os.name == "nt":
        pytest.skip("requires an authenticated local terminal peer PID")
    with directory() as root, Harness(root / "daemon") as instance:
        yield instance


def test_windows_pipe_pid_without_a_verified_peer_is_not_launch_authority(tmp_path):
    from mobe.kernel import LocalIpcPeer

    harness = Harness(tmp_path / "unused")
    peer = LocalIpcPeer(pid=None, uid=None, same_user_enforced=True, pipe_client_pid=harness.pid)
    assert not harness.relay.authorized_peer(peer)


def test_same_launch_open_actions_renew_and_close(harness):
    with harness.connect() as host:
        assert not harness.relay.online()
        assert host.ask("open")["result"] == {"connected": True, "leaseSeconds": 30, "renewSeconds": 10}
        assert harness.relay.online()
        assert host.ask("list")["result"] == {"value": "list"}
        harness.now += 11
        assert host.ask("renew")["result"]["connected"]
        assert host.ask("preview", deliveryId="d1")["result"] == {"value": "preview"}
        assert host.ask("close")["result"] == {"connected": False}
        assert not harness.relay.online()
        assert [call.action for call in harness.calls] == ["list", "preview"]
        assert len({proof["connection"] for proof in host.challenges}) == 1
        assert len({proof["nonce"] for proof in host.challenges}) == 5
        assert all(proof["host"] == "not-a-chat-host" for proof in host.challenges)
        assert b"sessionRef" not in packet(host.challenges)


@pytest.mark.parametrize("which", ("pid", "missing", "ref", "launch_id", "core_id", "spec_digest", "evidence", "key"))
def test_no_challenge_for_another_process(harness, which):
    if which == "pid":
        harness.observed = replace(harness.receipt, process_pid=harness.pid+1)
    elif which == "missing":
        harness.observed = None
    elif which == "evidence":
        harness.observed = replace(harness.receipt, evidence=TerminalEvidence.PROGRAM_ENDED)
    elif which == "key":
        harness.observed = replace(harness.receipt, key=MemberTerminalKey("other", "main", "tui"))
    else:
        harness.observed = replace(harness.receipt, **{which: "other"})
    with harness.connect() as host:
        with pytest.raises((EOFError, ConnectionError)):
            host.ask("open")
    assert not harness.relay.online()
    assert not harness.calls


def test_bad_proof_never_returns_data_or_keeps_a_slot(harness):
    _, key = fixture("different")
    with harness.connect(key) as host:
        assert host.ask("open") == {"kind": "error", "code": "DENIED"}
    assert not harness.relay.online()
    with harness.connect() as host:
        assert host.ask("open")["result"]["connected"]
        assert host.ask("send", to="another", message="hi", onBehalfOf="someone")["code"] == "DENIED"
    assert not harness.calls


def test_do_not_export_backtraces_or_exception_arguments(harness):
    def broken(*_):
        raise RuntimeError("PRIVATE DETAIL")

    harness.received = broken
    with harness.connect() as host:
        assert host.ask("open")["result"]["connected"]
        assert host.ask("send", to="a", message="hi") == {"kind": "error", "code": "UNKNOWN"}
    assert len(harness.calls) == 1
    wait_for(lambda: not harness.relay.online())


def test_observed_disconnect_and_expiry_close_even_when_process_lives(harness):
    with harness.connect() as host:
        assert host.ask("open")["result"]["connected"]
        original = host.challenges[0]["connection"]
    wait_for(lambda: not harness.relay.online())
    with harness.connect() as host:
        assert host.ask("open")["result"]["connected"]
        assert host.challenges[0]["connection"] != original
        harness.now += 30
        assert not harness.relay.online()
        with pytest.raises((EOFError, ConnectionError)):
            read(host.stream)


@pytest.mark.parametrize("cause", ("rebind", "disconnect", "expired", "revoked"))
def test_precommit_checks_and_late_reads(harness, cause):
    entered, release = Event(), Event()
    writes = []

    def paused(_call, live):
        entered.set()
        release.wait(3)
        live()
        writes.append(True)
        return {"private": "must never leave the application"}

    harness.received = paused
    with harness.connect() as host:
        assert host.ask("open")["result"]["connected"]
        host.stream.sendall(packet(host.request("list", "lookup", {})))
        data = b64decode(read(host.stream)["data"])
        host.stream.sendall(packet({"signature": b64encode(host.key.sign(data)).decode()}))
        assert entered.wait(2)
        if cause == "rebind":
            harness.binding = replace(harness.binding, version="next")
        elif cause == "disconnect":
            host.stream.close()
        elif cause == "expired":
            harness.now += 30
        else:
            harness.relay.close()
        release.set()
        if cause not in {"disconnect", "revoked"}:
            assert read(host.stream)["code"] == "DENIED"
        wait_for(lambda: not harness.relay.online())
        assert not writes


@pytest.mark.parametrize("invalid", [
    b"\0\0\0\0", b"\xff\xff\xff\xff", b'\0\0\0\x0d{"x":1,"x":2}', packet([]),
    packet({"action": "open", "params": {}, "operation": "bad", "capabilities": []}),
])
def test_non_protocol_frames_leave_relay_available(harness, invalid):
    with harness.connect() as host:
        host.stream.sendall(invalid)
        assert read(host.stream)["code"] == "DENIED"
    with harness.connect() as host:
        assert host.ask("open")["result"]["connected"]
    assert not harness.calls
