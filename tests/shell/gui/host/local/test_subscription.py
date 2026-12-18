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
                                ({"x-mobe-generation": "old"}, 403), ({"accept": "application/json"}, 400)]:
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

        async def send(message):
            messages.append(message)
            if message.get("body", b"").startswith(b"event: reset"):
                assert not peer.closed.is_set()
                duplicate = await gateway.call(PATH, method="POST", headers=headers, body={})
                assert duplicate.status == 429
                ready = await gateway.call("/daemon/readyz", headers=opened.headers())
                assert ready.status == 200
                if retire:
                    renewed = await gateway.call("/daemon/session", method="POST", headers=opened.headers(), body={})
                    assert renewed.status == 200
                else:
                    await queue.put({"type": "http.disconnect"})

        await asyncio.wait_for(gateway.app(scope, queue.get, send), 2)
        assert messages[0]["status"] == 200
        response = dict(messages[0]["headers"])
        assert response[b"content-type"].startswith(b"text/event-stream")
        assert not {b"set-cookie", b"authorization", b"content-length"}.intersection(response)
        assert messages[1]["body"].startswith(b"event: reset")
        if retire:
            assert not any(message.get("body") for message in messages[2:])
        assert peer.closed.is_set() and len(peer.sent) == 1

    try:
        drive(local, scenario)
    finally:
        local.close()
