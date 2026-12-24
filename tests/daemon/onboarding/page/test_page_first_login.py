"""A page window on the ownerless daemon, through a real driven first login."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from mobe.kernel import connect_local_ipc
from tests.daemon.onboarding.first_login.conftest import open_driven, ownerless
from tests.daemon.onboarding.first_login.first_login_support import PendingIdentity, ask, wait_for

__all__ = ["open_driven", "ownerless"]


class Page:
    """A window that opened a session; each call uses its own connection."""

    def __init__(self, running, window: str = "a") -> None:
        self.path = running.host.socket_path
        self.stream = connect_local_ipc(self.path, timeout=10)
        reply = exchange(self.stream, {
            "version": 1, "id": "open", "method": "page.open",
            "params": {"compat": 1, "appVersion": "1", "window": window},
        })
        self.opened = reply["result"]

    def send(self, method: str, params: dict[str, Any]):
        stream = connect_local_ipc(self.path, timeout=10)
        stream.settimeout(20)
        stream.sendall(json.dumps({
            "version": 2, "id": method, "method": method, "params": params, "page": self.opened["session"],
        }).encode() + b"\n")
        return stream

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.send(method, params or {}) as stream:
            return read(stream)

    def begin(self) -> str:
        reply = self.call("auth.login.begin", {
            "intent": "login", "operationKey": "opkey-serving-0001", "until": "serving"})
        return reply["result"]["operationId"]

    def closed(self, timeout: float = 5) -> bool:
        self.stream.settimeout(timeout)
        try:
            return self.stream.recv(1) == b""
        except TimeoutError:
            return False
        except OSError:
            return True


def exchange(stream, request: dict[str, Any]) -> dict[str, Any]:
    stream.settimeout(10)
    stream.sendall(json.dumps(request).encode() + b"\n")
    return read(stream)


def read(stream) -> dict[str, Any]:
    data = bytearray()
    while b"\n" not in data:
        chunk = stream.recv(65536)
        assert chunk, "the connection closed without an answer"
        data.extend(chunk)
    return json.loads(data)


def code(reply: dict[str, Any]) -> str:
    return reply["error"]["code"]


def test_before_sign_in_a_page_reaches_only_what_needs_no_account(open_driven) -> None:
    running = open_driven(identity=PendingIdentity())
    page = Page(running)
    assert (page.opened["phase"], page.opened["owner"]) == ("bootstrap", None)
    assert "result" in page.call("onboarding.status")
    assert code(page.call("agent.list")) == "DAEMON_NOT_READY"
    listed = page.call("page.methods")["result"]
    rows = {item["name"]: item for item in listed["methods"]}
    assert (listed["phase"], listed["daemonEpoch"]) == ("bootstrap", running.host.dispatcher.epoch)
    assert rows["auth.login.begin"]["callable"] is True
    assert (rows["agent.list"]["callable"], rows["agent.list"]["reason"]) == (False, "ACCOUNT_REQUIRED")
    assert listed["settling"] is False
    for hidden in ("shutdown", "ping", "daemon.catalog", "no.such.method"):
        assert code(page.call(hidden)) == "METHOD_NOT_FOUND"
    assert ask(running, "ping")["phase"] == "bootstrap"
    page.stream.close()


def test_a_sign_in_is_seen_only_by_its_own_window(open_driven) -> None:
    running = open_driven(identity=PendingIdentity())
    mine, other = Page(running, "a"), Page(running, "b")
    operation = {"operationId": mine.begin()}
    assert mine.call("auth.operation.get", operation)["result"]["operation"]["state"] == "pending"
    assert code(other.call("auth.operation.get", operation)) == "AUTH_OPERATION_NOT_FOUND"
    assert code(other.call("auth.operation.cancel", operation)) == "AUTH_OPERATION_NOT_FOUND"
    assert [item["operationId"] for item in mine.call("onboarding.status")["result"]["operations"]] == [
        operation["operationId"]]
    assert other.call("onboarding.status")["result"]["operations"] == []
    repeated = other.call("auth.login.begin", {
        "intent": "login", "operationKey": "opkey-serving-0001", "until": "serving"})
    assert code(repeated) == "INVALID_ARGUMENT"
    assert code(other.call("auth.operation.cancel", operation)) == "AUTH_OPERATION_NOT_FOUND"
    assert mine.call("auth.operation.cancel", operation)["result"]["cancelled"] is True
    mine.stream.close()
    other.stream.close()


def test_open_windows_do_not_delay_the_hand_over(open_driven) -> None:
    identity = PendingIdentity()
    running = open_driven(identity=identity)
    pages = [Page(running, f"w{number}") for number in range(32)]
    pages[0].begin()
    started = time.monotonic()
    identity.release()
    assert running.wait() == "promote"
    elapsed = time.monotonic() - started
    print(f"hand-over with 32 windows: {elapsed:.2f}s")
    assert elapsed < 4
    assert all(page.closed() for page in pages)
    assert wait_for(lambda: not running.host._windows)


def test_the_window_still_knows_its_sign_in_after_the_hand_over(open_driven) -> None:
    """The hand-over closes the window mid-poll; the table the serving daemon gets still knows it."""

    identity = PendingIdentity()
    running = open_driven(identity=identity)
    page = Page(running)
    operation = page.begin()
    assert page.call("auth.operation.get", {"operationId": operation})["result"]["operation"]["state"] == "pending"
    identity.release()
    assert running.wait() == "promote"
    assert page.closed()
    table = running.host.page_sessions
    again = table.open({"compat": 1, "appVersion": "1", "window": "a"}, daemon_version="1")
    foreign = table.open({"compat": 1, "appVersion": "1", "window": "b"}, daemon_version="1")
    assert table.owns(again, operation) and not table.owns(foreign, operation)


def test_a_page_cannot_hold_a_request_open(open_driven) -> None:
    page = Page(open_driven(identity=PendingIdentity()))
    reply = page.call("auth.operation.get", {"operationId": page.begin(), "waitSeconds": 30})
    assert code(reply) == "INVALID_ARGUMENT"
    page.stream.close()


@pytest.mark.parametrize("version", [1, 3, True, None])
def test_a_page_call_with_another_version_never_runs(open_driven, version: Any) -> None:
    running = open_driven(identity=PendingIdentity())
    page = Page(running)
    with connect_local_ipc(page.path, timeout=10) as stream:
        reply = exchange(stream, {
            "version": version, "id": "x", "method": "auth.login.begin", "page": page.opened["session"],
            "params": {"intent": "login", "operationKey": "opkey-serving-0001", "until": "serving"},
        })
    assert code(reply) == "VERSION_MISMATCH"
    assert running.host.dispatcher.first_login.latest() is None
    page.stream.close()


@pytest.mark.parametrize("key", [b'"page"', b'"\\u0070age"'])
def test_no_spelling_of_the_page_field_starts_an_ordinary_sign_in(open_driven, key: bytes) -> None:
    running = open_driven(identity=PendingIdentity())
    with connect_local_ipc(running.host.socket_path, timeout=10) as stream:
        stream.settimeout(10)
        stream.sendall(b'{"version":1,"id":"x","method":"auth.login.begin","params":{"intent":"login",'
                       b'"operationKey":"opkey-serving-0001","until":"serving"},%s:"nobody"}\n' % key)
        assert code(read(stream)) == "VERSION_MISMATCH"
    assert ask(running, "onboarding.status")["operations"] == []
