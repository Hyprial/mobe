"""The HTTP stack in front of the host: header caps, the read deadline and forwarded-header distrust."""

from __future__ import annotations

import asyncio
from threading import Event, Lock
from typing import Any

import httpx
import pytest

from mobe.gui.host import __main__ as entry
from mobe.gui.host.app import build_app
from mobe.gui.host.envelope import MAX_REQUEST_BYTES
from tests.shell.gui.host.local.support import open_local, world
from tests.shell.gui.host.support import GRANT, Gateway, Reply, host_config
from tests.shell.request_http.rebind.support import list_result


async def exchange(request: bytes, *, port: int, read_for: float = 5.0) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    try:
        return await asyncio.wait_for(reader.read(65536), read_for)
    except (ConnectionError, asyncio.TimeoutError):
        return b""
    finally:
        writer.close()


def run_server(
    scenario: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    read_idle: float = 10.0,
    deadline: float = 15.0,
    app: Any = None,
) -> Any:
    monkeypatch.setattr(entry, "READ_IDLE_SECONDS", read_idle)
    monkeypatch.setattr(entry, "REQUEST_DEADLINE_SECONDS", deadline)

    async def main() -> Any:
        listener = entry._listen("127.0.0.1", 0)
        port = listener.getsockname()[1]
        ready = asyncio.Event()
        loop = asyncio.get_running_loop()
        server = entry._make_server(app or build_app(host_config()), listener, lambda: loop.call_soon(ready.set))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        await asyncio.wait_for(ready.wait(), 10)
        try:
            return await scenario(port, server)
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)
            listener.close()

    return asyncio.run(main())


def health(port: int, *extra: bytes) -> bytes:
    lines = [b"GET /__gui/healthz HTTP/1.1", f"Host: 127.0.0.1:{port}".encode(), *extra, b"Connection: close"]
    return b"\r\n".join(lines) + b"\r\n\r\n"


def test_a_normal_request_still_works_and_forwarded_headers_are_not_trusted(monkeypatch) -> None:
    async def scenario(port: int, server: Any) -> bytes:
        assert server.config.proxy_headers is False and server.config.server_header is False
        return await exchange(health(port, b"X-Forwarded-Proto: https", b"X-Forwarded-For: 10.1.1.1"), port=port)

    raw = run_server(scenario, monkeypatch)
    assert raw.startswith(b"HTTP/1.1 200") and b"server:" not in raw.lower()


def test_an_oversized_header_section_or_too_many_fields_is_refused_with_431(monkeypatch) -> None:
    async def scenario(port: int, server: Any) -> tuple[bytes, bytes, bytes]:
        big = await exchange(health(port, b"X-Big: " + b"a" * 20_000), port=port)
        many = await exchange(
            health(port, *(f"X-F{n}: 1".encode() for n in range(entry.MAX_HEADER_FIELDS + 5))), port=port
        )
        after = await exchange(health(port), port=port)
        return big, many, after

    big, many, after = run_server(scenario, monkeypatch)
    assert big.startswith(b"HTTP/1.1 431") and many.startswith(b"HTTP/1.1 431")
    assert after.startswith(b"HTTP/1.1 200")


def test_a_header_section_just_under_the_caps_is_served(monkeypatch) -> None:
    async def scenario(port: int, server: Any) -> bytes:
        return await exchange(health(port, b"X-Big: " + b"a" * 8_000), port=port)

    assert run_server(scenario, monkeypatch).startswith(b"HTTP/1.1 200")


PARTIALS = {
    "silent": lambda port: b"",
    "headers": lambda port: f"GET /__gui/healthz HTTP/1.1\r\nHost: 127.0.0.1:{port}".encode(),
    "body": lambda port: (
        f"POST /daemon/session HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: http://127.0.0.1:{port}\r\n"
        "content-type: application/json\r\ncontent-length: 50\r\n\r\n{"
    ).encode(),
}


@pytest.mark.parametrize("kind", sorted(PARTIALS))
def test_a_connection_that_never_completes_its_request_is_closed(monkeypatch, kind: str) -> None:
    async def scenario(port: int, server: Any) -> tuple[bytes, float]:
        started = asyncio.get_running_loop().time()
        raw = await exchange(PARTIALS[kind](port), port=port, read_for=8.0)
        return raw, asyncio.get_running_loop().time() - started

    raw, elapsed = run_server(scenario, monkeypatch, read_idle=0.4)
    assert raw == b"" and elapsed < 4.0


def test_a_slow_but_complete_request_is_not_cut_off_while_the_app_works(monkeypatch) -> None:
    async def scenario(port: int, server: Any) -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        request = health(port)
        writer.write(request[:20])
        await writer.drain()
        await asyncio.sleep(0.2)
        writer.write(request[20:])
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(65536), 5)
        writer.close()
        return raw

    assert run_server(scenario, monkeypatch, read_idle=0.4).startswith(b"HTTP/1.1 200")


def _assert_no_credential_echo(reply: Reply, credentials: tuple[str, ...]) -> None:
    for credential in credentials:
        assert credential and credential not in reply.raw
        for name, value in reply.headers.multi_items():
            assert credential not in name and credential not in value


def test_gui_listener_rejects_unauthenticated_and_over_budget_requests(tmp_path, monkeypatch) -> None:
    daemon = world(tmp_path, monkeypatch, phase="serving")
    local = open_local(tmp_path)
    try:
        app = build_app(local.config, transport=local.transport, authority=local.authority)
        request_server = local._server
        assert request_server is not None
        bad_bearer = "synthetic-invalid-bearer-marker"
        upstream_credentials = (request_server.token, GRANT, bad_bearer)

        async def scenario(port: int, _server: Any) -> None:
            origin = f"http://127.0.0.1:{port}"
            path = "/daemon/request/conversations.list"
            async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=15) as client:
                gateway = Gateway(client, app)
                refusals = []
                for headers in ({}, {"authorization": f"Bearer {bad_bearer}"}):
                    refused = await gateway.call(path, method="POST", body={}, origin=origin, headers=headers)
                    assert (refused.status, refused.json["dispatch"]) == (401, "not-dispatched")
                    refusals.append(refused)

                opened = await gateway.open(origin=origin)
                assert opened.reply.status == 200
                _assert_no_credential_echo(opened.reply, upstream_credentials)
                headers = opened.headers()
                cookie_values = tuple(value.split("=", 1)[1] for value in opened.cookies.split("; "))
                credentials = (*upstream_credentials, *cookie_values, headers["x-mobe-csrf"], headers["x-mobe-view"])
                forged = await gateway.call(path, method="POST", origin=origin, headers=headers,
                                            body={"from": "user:other"})
                assert (forged.status, forged.json["code"], forged.json["dispatch"]) == (
                    400, "INVALID_ARGUMENT", "not-dispatched",
                )
                oversized = await gateway.call(path, method="POST", origin=origin, headers=headers,
                                               raw_body=b"{}" + b" " * (MAX_REQUEST_BYTES - 1))
                assert (oversized.status, oversized.json["code"], oversized.json["dispatch"]) == (
                    413, "HTTP_REQUEST_TOO_LARGE", "not-dispatched",
                )
                assert not daemon.dispatched("conversations.list")

                loop = asyncio.get_running_loop()
                all_entered = asyncio.Event()
                release = Event()
                lock = Lock()
                entered = 0

                def hold_in_daemon(params: dict[str, Any]) -> dict[str, Any]:
                    nonlocal entered
                    with lock:
                        entered += 1
                        if entered == 8:
                            loop.call_soon_threadsafe(all_entered.set)
                    assert release.wait(20), "the daemon test handler was not released"
                    return list_result(params)

                daemon.handlers["conversations.list"] = hold_in_daemon

                async def call() -> Reply:
                    return await gateway.call(path, method="POST", body={}, origin=origin, headers=headers)

                pending = [asyncio.create_task(call()) for _ in range(8)]
                try:
                    await asyncio.wait_for(all_entered.wait(), 8)
                    assert not any(task.done() for task in pending)
                    busy = await asyncio.wait_for(call(), 4)
                    assert (busy.status, busy.json["code"], busy.json["dispatch"]) == (
                        429, "HTTP_BUSY", "not-dispatched",
                    )
                    assert sum(method == "conversations.list" for method, _ in daemon.calls) == 8
                finally:
                    release.set()
                    completed = await asyncio.gather(*pending)

                ready = await call()
                for reply in (*completed, ready):
                    assert (reply.status, reply.json["dispatch"]) == (200, "dispatched")
                for reply in (*refusals, forged, oversized, busy, *completed, ready):
                    _assert_no_credential_echo(reply, credentials)

        run_server(scenario, monkeypatch, app=app)
        assert [params for method, params in daemon.calls if method == "conversations.list"] == [
            {"from": local.config.principal.actor},
        ] * 9
    finally:
        local.close()
