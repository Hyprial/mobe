"""A real session and embedded application must deliver the first event before EOF."""

import asyncio
from urllib.parse import urlsplit

import pytest

from mobe.gui.request.request_http import streams
from tests.shell.gui.host.local.support import drive, open_local, world
from tests.shell.gui.host.support import ORIGIN
from tests.shell.request_http.launch.test_subscription import PATH, Peer


@pytest.mark.parametrize("retire", [False, True])
def test_stream_is_pinned_scoped_and_released(tmp_path, monkeypatch, retire):
    world(tmp_path, monkeypatch, phase="serving")
    local = open_local(tmp_path)
    peer = Peer()
    monkeypatch.setattr(streams, "connect_local_ipc", lambda *args, **kwargs: peer)

    async def scenario(gateway):
        opened = await gateway.open()
        assert opened.reply.status == 200
        headers = {**opened.headers(), "accept": "text/event-stream"}
        for invalid, status in [({"x-mobe-catalog-digest": "stale"}, 409),
                                ({"x-mobe-generation": "old"}, 401), ({"accept": "application/json"}, 400)]:
            reply = await gateway.call(PATH, method="POST", body={}, headers={**headers, **invalid})
            assert reply.status == status
        assert not peer.sent
        origin = urlsplit(ORIGIN)
        headers.update({"host": origin.netloc, "origin": ORIGIN, "content-type": "application/json"})
        queue = asyncio.Queue()
        await queue.put({"type": "http.request", "body": b"{}"})
        messages = []
        scope = {"type": "http", "path": PATH, "method": "POST", "server": (origin.hostname, origin.port),
                 "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}

        first_frame = asyncio.Event()

        async def send(message):
            messages.append(message)
            if message.get("body", b"").startswith(b"event: reset"):
                first_frame.set()

        stream = asyncio.create_task(gateway.app(scope, queue.get, send))
        try:
            await asyncio.wait_for(first_frame.wait(), 15)
            assert not peer.closed.is_set()
            duplicate = await gateway.call(PATH, method="POST", headers=headers, body={})
            assert duplicate.status == 429
            ready = await gateway.call("/daemon/readyz", headers=opened.headers())
            assert ready.status == 200
            assert not peer.closed.is_set()
            if retire:
                for _ in range(8):
                    renewed = await gateway.call("/daemon/session", method="POST", headers=opened.headers(), body={})
                    assert renewed.status == 200
            else:
                await queue.put({"type": "http.disconnect"})
            released_at = len(messages)
            await asyncio.wait_for(stream, 2)
        finally:
            stream.cancel()
            await asyncio.gather(stream, return_exceptions=True)
        assert messages[0]["status"] == 200
        response = dict(messages[0]["headers"])
        assert response[b"content-type"].startswith(b"text/event-stream")
        assert not {b"set-cookie", b"authorization", b"content-length"}.intersection(response)
        assert messages[1]["body"].startswith(b"event: reset")
        if retire:
            assert all(message.get("body") == b": ping\n\n" for message in messages[2:released_at] if message.get("body"))
            assert not any(message.get("body") for message in messages[released_at:])
        assert peer.closed.is_set() and len(peer.sent) == 1

    try:
        drive(local, scenario)
    finally:
        local.close()


def test_scope_switch_waits_for_teardown_without_opening_two_peers(tmp_path, monkeypatch):
    world(tmp_path, monkeypatch, phase="serving")
    local = open_local(tmp_path)
    peers = []

    def connect(*args, **kwargs):
        assert all(peer.closed.is_set() for peer in peers)
        peers.append(Peer())
        return peers[-1]

    monkeypatch.setattr(streams, "connect_local_ipc", connect)

    async def scenario(gateway):
        opened = await gateway.open()
        origin = urlsplit(ORIGIN)
        headers = {**opened.headers(), "accept": "text/event-stream", "host": origin.netloc,
                   "origin": ORIGIN, "content-type": "application/json"}
        scope = {"type": "http", "path": PATH, "method": "POST", "server": (origin.hostname, origin.port),
                 "headers": [(k.encode(), v.encode()) for k, v in headers.items()]}
        queues = [asyncio.Queue(), asyncio.Queue()]
        ready = [asyncio.Event(), asyncio.Event()]

        async def serve(index, body):
            await queues[index].put({"type": "http.request", "body": body})

            async def send(message):
                if message["type"] == "http.response.start":
                    assert message["status"] == 200
                if message.get("body", b"").startswith(b"event: reset"):
                    ready[index].set()

            await gateway.app(scope, queues[index].get, send)

        async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
            first = tasks.create_task(serve(0, b"{}"))
            await ready[0].wait()
            replacement = tasks.create_task(serve(1, b'{"conversationId":"g.aaaaaaaaaaaaaaaaaaaaaaaaaa"}'))
            while not next(iter(gateway.app.streams.values())).waiting:
                await asyncio.sleep(0)
            assert len(peers) == 1
            duplicate = await gateway.call(PATH, method="POST", body={}, headers=headers)
            assert duplicate.status == 429
            await queues[0].put({"type": "http.disconnect"})
            await first
            await ready[1].wait()
            assert len(peers) == 2 and peers[0].closed.is_set()
            await queues[1].put({"type": "http.disconnect"})
            await replacement
        assert not gateway.app.streams and peers[1].closed.is_set()

    try:
        drive(local, scenario)
    finally:
        local.close()
