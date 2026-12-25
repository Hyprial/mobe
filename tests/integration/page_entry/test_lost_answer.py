"""A page whose answer got lost asks again (#2493): a real isolated daemon, its socket and its inbox.

The answer is lost after the daemon ran the request: the window leaves without reading it, once the lookup says that
the message is accepted.  The page then asks from a new window, as it does when it connects again.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from mobe.kernel import connect_local_ipc, daemon_request_once
from tests.integration.request_http.conftest import DaemonProcess, Isolation, isolation

__all__ = ["isolation"]

KEY = "op_lost_answer_" + "1" * 24
OTHER_KEY = "op_lost_answer_" + "2" * 24


class Window:
    def __init__(self, path: Any, name: str) -> None:
        self.path = path
        self.stream = connect_local_ipc(path, timeout=10)
        self.session = _ask(self.stream, {
            "version": 1, "id": "open", "method": "page.open",
            "params": {"compat": 1, "appVersion": "1", "window": name},
        })["session"]

    def __enter__(self) -> Window:
        return self

    def __exit__(self, *_error: object) -> None:
        self.stream.close()

    def send(self, method: str, params: dict[str, Any]) -> Any:
        stream = connect_local_ipc(self.path, timeout=10)
        _write(stream, {"version": 2, "id": method, "method": method, "params": params, "page": self.session})
        return stream

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        with self.send(method, params) as stream:
            return _read(stream)


def _write(stream: Any, request: dict[str, Any]) -> None:
    stream.settimeout(20)
    stream.sendall(json.dumps(request).encode() + b"\n")


def _read(stream: Any) -> dict[str, Any]:
    data = bytearray()
    while b"\n" not in data:
        chunk = stream.recv(65536)
        assert chunk, "the connection closed without an answer"
        data.extend(chunk)
    reply = json.loads(data)
    assert "error" not in reply, reply
    return reply["result"]


def _ask(stream: Any, request: dict[str, Any]) -> dict[str, Any]:
    _write(stream, request)
    return _read(stream)


@pytest.fixture
def daemon(isolation: Isolation):
    process = DaemonProcess(isolation)
    process.start()
    try:
        yield process
    finally:
        process.stop()


def _accepted(window: Window) -> dict[str, Any]:
    for _ in range(200):
        found = window.call("message.send.key_lookup", {"operationKey": KEY})
        if found["status"] == "accepted":
            return found
        time.sleep(0.05)
    raise AssertionError(f"the message was never accepted: {found}")


def _messages(window: Window) -> list[str]:
    """The messages of every conversation of the user."""

    listed = window.call("conversations.list", {})["conversations"]
    pages = [window.call("conversations.history", {"conversationId": row["conversationId"]}) for row in listed]
    return [entry["messageId"] for page in pages for entry in page["entries"]]


@pytest.mark.parametrize("restarted", [False, True])
def test_asking_again_after_a_lost_answer_gives_the_first_result_and_runs_nothing_twice(
    daemon: DaemonProcess, isolation: Isolation, restarted: bool,
) -> None:
    path = isolation.socket_path
    created = daemon_request_once("agent.create", {"name": "peer"}, socket_path=path, timeout=10)
    message = {"to": [created["agent"]["uri"]], "message": "only once", "summary": "only once"}
    with Window(path, "a") as window, window.send("message.send", {**message, "idempotencyKey": KEY}):
        first = _accepted(window)
    if restarted:
        daemon.restart()

    with Window(path, "a") as again:
        result = again.call("message.send", {**message, "idempotencyKey": KEY})
        assert (result["messageId"], result["conversationId"]) == (first["messageId"], first["conversationId"])
        assert _accepted(again) == first
        assert _messages(again) == [first["messageId"]]

        other = again.call("message.send", {**message, "idempotencyKey": OTHER_KEY})
        assert other["messageId"] != first["messageId"]
        assert sorted(_messages(again)) == sorted([first["messageId"], other["messageId"]])
