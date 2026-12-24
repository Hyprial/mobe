"""A real loopback client receives the first subscription event before EOF."""

import asyncio
import threading
from contextlib import AsyncExitStack, aclosing

import httpx
import pytest

from mobe.gui.host.app import build_app
from mobe.gui.request.request_http import streams
from tests.shell.gui.host.local.support import open_local, world
from tests.shell.gui.host.relay.test_http_limits import run_server
from tests.shell.gui.host.support import Gateway, Opened
from tests.shell.request_http.launch.test_subscription import PATH, Peer


def serve_local(local, scenario, monkeypatch):
    app = build_app(local.config, transport=local.transport, authority=local.authority)

    async def scenario_at_port(port, _server):
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            await scenario(Gateway(client, app))

    run_server(scenario_at_port, monkeypatch, app=app)


def stream_headers(gateway, opened):
    return {**opened.headers(), "accept": "text/event-stream", "origin": gateway.origin}


class HeldHeartbeat(Peer):
    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.waiting = threading.Event()
        self.late = b""

    def sendall(self, data):
        super().sendall(data)
        reset, heartbeat, _ = self.frames[-1].split(b"\n")
        self.frames[-1] = reset + b"\n"
        self.late = heartbeat + b"\n"

    def recv(self, size):
        if self.frames or not self.late:
            return super().recv(size)
        self.waiting.set()
        assert self.release.wait(5)
        packet, self.late = self.late, b""
        return b"" if self.closed.is_set() else packet

    def shutdown(self, how):
        super().shutdown(how)
        self.release.set()

    def close(self):
        super().close()
        self.release.set()


@pytest.mark.parametrize("retire", [False, True])
def test_stream_is_pinned_scoped_and_released(tmp_path, monkeypatch, retire):
    world(tmp_path, monkeypatch, phase="serving")
    local = open_local(tmp_path)
    peer = HeldHeartbeat() if retire else Peer()
    monkeypatch.setattr(streams, "connect_local_ipc", lambda *args, **kwargs: peer)

    async def scenario(gateway):
        opened = await gateway.open()
        assert opened.reply.status == 200
        headers = stream_headers(gateway, opened)
        for invalid, status in [({"x-mobe-catalog-digest": "stale"}, 409),
                                ({"x-mobe-generation": "old"}, 401), ({"accept": "application/json"}, 400)]:
            reply = await gateway.call(PATH, method="POST", body={}, headers={**headers, **invalid})
            assert reply.status == status
        assert not peer.sent
        async with gateway.client.stream("POST", PATH, headers=headers, json={}) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert not {"set-cookie", "authorization", "content-length"}.intersection(response.headers)
            frames = response.aiter_raw()
            assert (await anext(frames)).startswith(b"event: reset")
            assert not peer.closed.is_set()
            duplicate = await gateway.call(PATH, method="POST", headers=headers, body={})
            assert duplicate.status == 429
            ready = await gateway.call("/daemon/readyz", headers=opened.headers())
            assert ready.status == 200
            assert not peer.closed.is_set()
            if isinstance(peer, HeldHeartbeat):
                assert await asyncio.to_thread(peer.waiting.wait, 2)
                for _ in range(8):
                    renewed = await gateway.call("/daemon/session", method="POST", headers=opened.headers(), body={})
                    assert renewed.status == 200
                peer.release.set()
                async with asyncio.timeout(2):
                    async for frame in frames:
                        assert not frame
        assert await asyncio.to_thread(peer.closed.wait, 2)
        assert len(peer.sent) == 1

    try:
        serve_local(local, scenario, monkeypatch)
    finally:
        local.close()


def test_the_host_admits_at_most_four_generations_at_once(tmp_path, monkeypatch):
    world(tmp_path, monkeypatch, phase="serving")
    local = open_local(tmp_path)
    peers = []

    def connect(*args, **kwargs):
        peers.append(Peer())
        return peers[-1]

    monkeypatch.setattr(streams, "connect_local_ipc", connect)

    async def scenario(gateway):
        opened = await gateway.open()
        async with AsyncExitStack() as active:
            session = opened
            for _ in range(4):
                response = await active.enter_async_context(
                    gateway.client.stream("POST", PATH, headers=stream_headers(gateway, session), json={})
                )
                frames = await active.enter_async_context(aclosing(response.aiter_raw()))
                assert response.status_code == 200 and (await anext(frames)).startswith(b"event: reset")
                refreshed = await gateway.call("/daemon/session", method="POST", body={}, headers=opened.headers())
                assert refreshed.status == 200
                session = Opened(refreshed)
            refused = await gateway.call(PATH, method="POST", body={}, headers=stream_headers(gateway, session))
            assert (refused.status, refused.json["code"]) == (429, "HTTP_BUSY")
            assert len(peers) == 4
        for peer in peers:
            assert await asyncio.to_thread(peer.closed.wait, 2)
        async with gateway.client.stream("POST", PATH, headers=stream_headers(gateway, session), json={}) as response:
            assert response.status_code == 200 and (await anext(response.aiter_raw())).startswith(b"event: reset")

    try:
        serve_local(local, scenario, monkeypatch)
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
        headers = stream_headers(gateway, opened)
        release = asyncio.Event()
        ready = asyncio.Event()

        async def replacement(params):
            async with gateway.client.stream("POST", PATH, headers=headers, json=params) as response:
                if response.status_code == 200:
                    async with aclosing(response.aiter_raw()) as frames:
                        assert (await anext(frames)).startswith(b"event: reset")
                        ready.set()
                        await release.wait()
                return response.status_code

        async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
            async with gateway.client.stream("POST", PATH, headers=headers, json={}) as previous:
                frames = previous.aiter_raw()
                assert (await anext(frames)).startswith(b"event: reset")
                replacements = [
                    tasks.create_task(replacement({"conversationId": f"g.{letter * 26}"}))
                    for letter in ("a", "b")
                ]
                done, pending = await asyncio.wait(replacements, return_when=asyncio.FIRST_COMPLETED)
                assert len(done) == len(pending) == 1
                assert next(iter(done)).result() == 429 and len(peers) == 1
            await ready.wait()
            assert len(peers) == 2 and peers[0].closed.is_set()
            release.set()
            assert await next(iter(pending)) == 200
        assert await asyncio.to_thread(peers[1].closed.wait, 2)
        async with gateway.client.stream("POST", PATH, headers=headers, json={}) as reopened:
            assert reopened.status_code == 200 and len(peers) == 3
            async with aclosing(reopened.aiter_raw()) as frames:
                assert (await anext(frames)).startswith(b"event: reset")
        assert await asyncio.to_thread(peers[2].closed.wait, 2)

    try:
        serve_local(local, scenario, monkeypatch)
    finally:
        local.close()
