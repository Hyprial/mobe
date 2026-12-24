"""Drive the embedded ASGI application with an isolated, cancellable local IPC peer."""

import asyncio
import json
import threading

import pytest

from tests.shell.request_http.launch.support import ACTOR, embedded, status_of

PATH = "/daemon/request/daemon.subscribe"
PEER = "user:u.ou_" + "a" * 32


class Peer:
    def __init__(self):
        self.closed = threading.Event()
        self.sent = []
        self.frames = []

    def sendall(self, data):
        request = json.loads(data)
        self.sent.append(request)
        head = {"version": 1, "id": request["id"]}
        frame = {"type": "reset", "reason": "open", "epoch": "daemon-epoch-1", "phase": "serving", "seq": 1}
        wire = json.dumps({**head, "result": frame}).encode() + b"\n"
        self.frames.extend([wire[:3], wire[3:] + json.dumps({**head, "heartbeat": True}).encode() + b"\n"])

    def recv(self, size):
        if self.frames:
            return self.frames.pop(0)
        if not self.closed.wait(20):
            raise AssertionError("IPC peer was never closed")
        return b""

    def settimeout(self, timeout):
        pass

    def shutdown(self, how):
        self.closed.set()

    def close(self):
        self.closed.set()


@pytest.fixture
def server(tmp_path):
    service, _, _ = embedded(tmp_path)
    service.start()
    try:
        yield service
    finally:
        service.shutdown()


def test_no_unary_fallback_or_self_asserted_identity(server):
    assert status_of(server.asgi_app(), "POST", PATH, server.token, {})[0] == 400
    headers = {"accept": "text/event-stream", "x-mobe-catalog-digest": server.current_view().http_contract_digest}
    for body in (
        {"from": ACTOR}, {"actor": ACTOR}, {"conversationId": "not-a-document"}, {"internal": True},
        {"directPeer": PEER, "from": ACTOR}, {"directPeer": "user:alias"},
        {"conversationId": "c." + "a" * 26, "directPeer": PEER},
    ):
        assert status_of(server.asgi_app(), "POST", PATH, server.token, body, headers=headers)[0] == 400
    assert status_of(server.asgi_app(), "POST", PATH, server.token, {}, headers={**headers, "x-mobe-catalog-digest": "old"})[0] == 409


@pytest.mark.parametrize("bad", ["id", "extra", "seq", "heartbeat", "scope", "oversize", "denied", "invalid-header"])
def test_reject_before_start_without_exposing_daemon_details(server, monkeypatch, bad):
    from mobe.gui.request.request_http import streams

    class InvalidPeer(Peer):
        def sendall(self, data):
            opening = {"type": "reset", "seq": 1, "reason": "open", "phase": "serving", "epoch": "e"}
            packet = {"id": json.loads(data)["id"], "version": 1}
            if bad == "denied":
                packet["error"] = {"code": "CONVERSATION_NOT_MEMBER", "message": "private detail"}
            elif bad == "heartbeat":
                packet["heartbeat"] = True
            else:
                packet["result"] = opening
                if bad == "id":
                    packet["id"] = "other"
                elif bad == "seq":
                    opening["seq"] = 2
                elif bad == "extra":
                    opening["body"] = "private detail"
                elif bad == "invalid-header":
                    opening["epoch"] = "invalid\r\nprivate detail"
                elif bad == "scope":
                    opening["conversationId"] = "g." + "a" * 26
                else:
                    opening["epoch"] = "x" * 4096
            self.frames.append((json.dumps(packet).encode() + b"\n")[:4096])

    peer = InvalidPeer()
    monkeypatch.setattr(streams, "connect_local_ipc", lambda *args: peer)
    headers = {"accept": "text/event-stream", "x-mobe-catalog-digest": server.current_view().http_contract_digest}
    status, body = status_of(server.asgi_app(), "POST", PATH, server.token, {}, headers=headers)
    assert status == (403 if bad == "denied" else 502)
    assert body["ok"] is False and "private detail" not in str(body)
    assert peer.closed.is_set()


@pytest.mark.parametrize("params", [{}, {"directPeer": PEER}])
def test_stream_first_frame_heartbeat_and_disconnect(server, monkeypatch, params):
    from mobe.gui.request.request_http import streams

    peer = Peer()
    monkeypatch.setattr(streams, "connect_local_ipc", lambda *args, **kw: peer)
    messages = []

    async def drive():
        queue = asyncio.Queue()
        body = json.dumps(params).encode()
        await queue.put({"type": "http.request", "body": body})
        headers = {"host": "localhost", "authorization": "Bearer " + server.token, "content-length": str(len(body)),
                   "accept": "text/event-stream", "content-type": "application/json",
                   "x-mobe-catalog-digest": server.current_view().http_contract_digest}
        scope = {"type": "http", "http_version": "1.1", "path": PATH, "query_string": b"", "method": "POST",
                 "scheme": "http", "headers": [(key.encode(), value.encode()) for key, value in headers.items()]}

        async def send(message):
            messages.append(message)
            if message.get("body") == b": ping\n\n":
                await queue.put({"type": "http.disconnect"})

        await asyncio.wait_for(server.asgi_app()(scope, queue.get, send), 2)

    asyncio.run(drive())
    assert [method for method, _ in server.request_once.daemon.calls].count("daemon.catalog") == 1
    assert messages[0]["status"] == 200
    headers = dict(messages[0]["headers"])
    assert headers[b"content-type"].startswith(b"text/event-stream")
    assert headers[b"x-mobe-backend-epoch"] == b"daemon-epoch-1"
    assert headers[b"x-mobe-backend-phase"] == b"serving"
    assert messages[1]["body"].startswith(b"event: reset\ndata: ") and messages[1]["more_body"]
    assert messages[2]["body"] == b": ping\n\n"
    assert peer.sent[0]["params"] == {"from": ACTOR, **params} and peer.sent[0]["serverStream"] is True
    assert set(peer.sent[0]) == {"version", "id", "method", "params", "serverStream"}
    assert peer.closed.is_set()


@pytest.mark.parametrize("hint", ["agents", "groups"])
def test_a_hint_passes_frame_validation_and_the_opt_in_is_relayed(server, monkeypatch, hint):
    from mobe.gui.request.request_http import streams

    class HintPeer(Peer):
        def sendall(self, data):
            request = json.loads(data)
            self.sent.append(request)
            head = {"version": 1, "id": request["id"]}
            state = {"epoch": "daemon-epoch-1", "phase": "serving"}
            for frame in ({"type": "reset", "reason": "open", "seq": 1, **state}, {"type": hint, "seq": 2, **state}):
                self.frames.append(json.dumps({**head, "result": frame}).encode() + b"\n")
            self.frames.append(json.dumps({**head, "heartbeat": True}).encode() + b"\n")

    peer = HintPeer()
    monkeypatch.setattr(streams, "connect_local_ipc", lambda *args, **kw: peer)
    messages = []

    async def drive():
        queue = asyncio.Queue()
        body = json.dumps({hint: True}).encode()
        await queue.put({"type": "http.request", "body": body})
        headers = {"host": "localhost", "authorization": "Bearer " + server.token, "content-length": str(len(body)),
                   "accept": "text/event-stream", "content-type": "application/json",
                   "x-mobe-catalog-digest": server.current_view().http_contract_digest}
        scope = {"type": "http", "http_version": "1.1", "path": PATH, "query_string": b"", "method": "POST",
                 "scheme": "http", "headers": [(key.encode(), value.encode()) for key, value in headers.items()]}

        async def send(message):
            messages.append(message)
            if message.get("body") == b": ping\n\n":
                await queue.put({"type": "http.disconnect"})

        await asyncio.wait_for(server.asgi_app()(scope, queue.get, send), 2)

    asyncio.run(drive())
    assert messages[0]["status"] == 200
    assert messages[2]["body"].startswith(f"event: {hint}\ndata: ".encode())
    assert json.loads(messages[2]["body"].split(b"data: ", 1)[1]) == {
        "type": hint, "seq": 2, "epoch": "daemon-epoch-1", "phase": "serving",
    }
    assert peer.sent[0]["params"] == {"from": ACTOR, hint: True}
    assert set(peer.sent[0]) == {"version", "id", "method", "params", "serverStream"}
