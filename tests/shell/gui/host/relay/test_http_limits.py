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
from mobe.gui.host.web.live import LiveUpstream
from tests.shell.gui.host.local.support import open_local, world
from tests.shell.gui.host.support import GRANT, FakeUpstream, Gateway, Reply, host_config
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


@pytest.mark.parametrize(
    ("path", "credential", "status"),
    [
        ("status", "absent", 401), ("status", "empty-view", 401), ("logout", "absent", 401),
        ("logout", "valid", 403), ("logout", "repeated-view", 401),
        ("logout", "repeated-generation", 401), ("logout", "repeated-csrf", 403),
    ],
)
def test_session_checks_credentials_before_asking_for_a_body(monkeypatch, path, credential, status) -> None:
    async def scenario(port, _server):
        origin = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=origin, trust_env=False) as client:
            opened = await Gateway(client, None).open(origin=origin)
            assert opened.reply.status == 200
            credentials = opened.headers()
        lines = [
            f"POST /daemon/session/{path} HTTP/1.1", f"Host: 127.0.0.1:{port}", f"Origin: {origin}",
            "Content-Type: application/json", "Content-Length: 2", "Expect: 100-continue", "Connection: close",
        ]
        if credential == "empty-view":
            credentials["x-mobe-view"] = ""
        if credential in ("valid", "empty-view"):
            credentials.pop("x-mobe-csrf")
        if credential != "absent":
            lines.extend(f"{name}: {value}" for name, value in credentials.items())
        if credential.startswith("repeated-"):
            name = f"x-mobe-{credential.removeprefix('repeated-')}"
            lines.append(f"{name}: {credentials[name]}")
        raw = await exchange("\r\n".join(lines).encode() + b"\r\n\r\n", port=port)
        assert raw.startswith(f"HTTP/1.1 {status} ".encode())

    app = build_app(host_config(), transport=FakeUpstream().transport())
    run_server(scenario, monkeypatch, app=app)


@pytest.mark.parametrize("path", ["/daemon/a/../session", "/daemon/.%2e/index.html", "/src/%5ca.js"])
def test_unsafe_path_is_refused_without_a_live_request(monkeypatch, path) -> None:
    seen = []

    def source(request):
        seen.append(request.url)
        return httpx.Response(200, content=b"reached Vite")

    async def scenario(port, _server):
        request = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
        return await exchange(request.encode(), port=port)

    live = LiveUpstream("http://127.0.0.1:5173", transport=httpx.MockTransport(source))
    raw = run_server(scenario, monkeypatch, app=build_app(host_config(), live=live))
    assert raw.startswith(b"HTTP/1.1 404 ") and b'"code":"NOT_FOUND"' in raw
    assert not seen


def test_an_undeclared_oversize_body_is_refused_before_the_final_chunk(monkeypatch) -> None:
    async def scenario(port, _server):
        origin = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=origin, trust_env=False) as client:
            opened = await Gateway(client, None).open()
            assert opened.reply.status == 200
        lines = [
            "POST /daemon/request/agent.create HTTP/1.1", f"Host: 127.0.0.1:{port}", f"Origin: {origin}",
            "Content-Type: application/json", "Transfer-Encoding: chunked", "Connection: close",
            *(f"{key}: {value}" for key, value in opened.headers().items()),
        ]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write("\r\n".join(lines).encode() + b"\r\n\r\n")
            for chunk in (b"x" * MAX_REQUEST_BYTES, b"x"):
                writer.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                await writer.drain()
            return await asyncio.wait_for(reader.read(), 5)
        finally:
            writer.close()
            await writer.wait_closed()

    upstream = FakeUpstream()
    app = build_app(host_config(), transport=upstream.transport())
    raw = run_server(scenario, monkeypatch, app=app)
    assert raw.startswith(b"HTTP/1.1 413 ") and b'"code":"HTTP_REQUEST_TOO_LARGE"' in raw
    assert upstream.posts() == []


def test_an_unhandled_fault_before_response_returns_only_the_host_error(monkeypatch, caplog) -> None:
    secret = "synthetic-private-request-value"

    def fail():
        raise RuntimeError(secret)

    async def scenario(port, _server):
        origin = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=origin, trust_env=False) as client:
            return await Gateway(client, None).open(headers={"x-private-test": secret})

    app = build_app(host_config(), transport=FakeUpstream().transport(), on_grant_consumed=fail)
    reply = run_server(scenario, monkeypatch, app=app).reply
    assert (reply.status, reply.json["code"], reply.json["dispatch"]) == (500, "HOST_INTERNAL_ERROR", "not-dispatched")
    assert secret not in reply.raw and secret not in caplog.text
    assert not any(record.exc_info for record in caplog.records)


def test_a_slow_downstream_applies_backpressure_to_the_vite_stream(monkeypatch) -> None:
    chunk = b"x" * 65_536
    chunk_count = 256
    finished = asyncio.Event()

    class Source(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(chunk_count):
                yield chunk
            finished.set()

    async def scenario(port, _server):
        origin = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=origin, trust_env=False) as client:
            async with client.stream("GET", "/module.js") as response:
                assert response.status_code == 200
                frames = response.aiter_raw()
                first = await anext(frames)
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(finished.wait(), 0.25)
                remaining = sum([len(part) async for part in frames])
                assert len(first) + remaining == len(chunk) * chunk_count
                assert finished.is_set()

    live = LiveUpstream(
        "http://127.0.0.1:5173", transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Source()))
    )
    run_server(scenario, monkeypatch, app=build_app(host_config(), live=live))


def test_a_stream_fault_closes_the_connection_without_a_second_response_or_unsanitized_log(monkeypatch, caplog) -> None:
    secret = "synthetic-private-stream-value"

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"first-chunk"
            raise RuntimeError(secret)

    async def scenario(port, _server):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(f"GET /module.js?marker={secret} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
        try:
            return await asyncio.wait_for(reader.read(), 5)
        finally:
            writer.close()
            await writer.wait_closed()

    live = LiveUpstream(
        "http://127.0.0.1:5173", transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Broken()))
    )
    raw = run_server(scenario, monkeypatch, app=build_app(host_config(), live=live))
    assert raw.startswith(b"HTTP/1.1 200 ") and b"first-chunk" in raw
    assert raw.count(b"HTTP/1.1 ") == 1 and not raw.endswith(b"0\r\n\r\n")
    assert secret not in caplog.text and secret.encode() not in raw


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
                credentials = (
                    *upstream_credentials, headers["x-mobe-generation"], headers["x-mobe-csrf"], headers["x-mobe-view"],
                )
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
