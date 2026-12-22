"""Request admission and replies across the GUI host's lock boundary."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event

import pytest

from mobe.kernel import ipc_errors
from tests.shell.request_http.rebind.support import OWNER, install_daemon, new_host, write_home


@pytest.fixture
def host_calls(tmp_path, monkeypatch):
    write_home(tmp_path, owner=OWNER)
    daemon = install_daemon(monkeypatch, tmp_path, owner=OWNER, phase="serving")
    host = new_host(tmp_path)
    try:
        yield daemon, host, partial(host, socket_path=host.socket_path)
    finally:
        host.close()


def test_two_ordinary_calls_can_be_in_flight_together(host_calls):
    daemon, _, call = host_calls
    first_entered = Event()
    second_entered = Event()
    release = Event()

    def answer(params):
        entered = first_entered if params["request"] == "first" else second_entered
        entered.set()
        assert release.wait(5), "ordinary call was not released"
        return params

    daemon.handlers["conversations.list"] = answer
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(call, "conversations.list", {"request": "first"})
        try:
            assert first_entered.wait(3)
            second = pool.submit(call, "conversations.list", {"request": "second"})
            assert second_entered.wait(3), "second call could not reach IPC while the first was in flight"
            assert not first.done()
            assert not second.done()
        finally:
            release.set()
        assert first.result() == {"request": "first"}
        assert second.result() == {"request": "second"}


def test_logout_leaves_an_in_flight_reply_unchanged(host_calls):
    daemon, _, call = host_calls
    write_entered = Event()
    logout_entered = Event()
    release = Event()
    receipt = {"ok": True, "conversationId": "committed-group"}

    def write(_params):
        write_entered.set()
        assert release.wait(5), "write was not released"
        return receipt

    def logout(_params):
        logout_entered.set()
        return {"ok": True}

    daemon.handlers.update({"conversations.create": write, "auth.logout": logout})
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(call, "conversations.create")
        try:
            assert write_entered.wait(3)
            signing_out = pool.submit(call, "auth.logout")
            assert logout_entered.wait(3), "logout could not reach IPC while the write was in flight"
            assert signing_out.result(timeout=3) == {"ok": True}
            assert not pending.done()
        finally:
            release.set()
        assert pending.result() is receipt


def test_daemon_refusal_of_new_business_after_logout_is_returned(host_calls):
    daemon, _, call = host_calls
    refusal = ipc_errors.DaemonRequestError("ACCOUNT_REQUIRED", "sign in first")

    def logout(_params):
        daemon.become_bootstrap()
        daemon.refusals["conversations.list"] = refusal
        return {"ok": True}

    daemon.handlers["auth.logout"] = logout
    assert call("auth.logout") == {"ok": True}
    with pytest.raises(ipc_errors.DaemonRequestError) as raised:
        call("conversations.list")
    assert raised.value is refusal


@pytest.mark.parametrize("method", ["conversations.list", "targets"])
def test_a_call_after_host_close_sends_no_ipc(host_calls, method):
    daemon, host, call = host_calls
    host.close()
    daemon.calls.clear()
    with pytest.raises(ipc_errors.DaemonUnavailableError):
        call(method)
    assert daemon.calls == []


@pytest.mark.parametrize("change", ["proof", "identity"])
def test_target_discovery_handles_proof_and_identity_changes(host_calls, change):
    daemon, host, call = host_calls
    first_read = Event()
    release = Event()
    proved = Event()
    proved.set()
    host.stream_proof = lambda: "subscription" if proved.is_set() else None
    old = {"targets": ["old"]}
    fresh = {"targets": ["fresh"]}

    def targets(_params):
        if first_read.is_set():
            return fresh
        first_read.set()
        assert release.wait(5), "target read was not released"
        return old

    daemon.handlers["targets"] = targets
    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(call, "targets")
        try:
            assert first_read.wait(3)
            if change == "proof":
                proved.clear()
            else:
                pool.submit(call, "auth.relogin").result(timeout=3)
        finally:
            release.set()
        if change == "proof":
            assert pending.result() is fresh
        else:
            with pytest.raises(ipc_errors.DaemonUnavailableError, match="binding changed"):
                pending.result()

    assert sum(method == "targets" for method, _ in daemon.calls) == (2 if change == "proof" else 1)
