"""Drive the real request HTTP app through the GUI host's ASGI transport."""

from __future__ import annotations

import asyncio

import httpx

from mobe.gui.request.request_http.server import RequestHttpServer


def request(
    server: RequestHttpServer,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | list[tuple[str, str]] | None = None,
    content: bytes | None = None,
    timeout: float = 15,
    raw_target: bool = False,
) -> httpx.Response:
    async def invoke() -> httpx.Response:
        app = server.asgi_app()

        async def with_raw_target(scope, receive, send):
            raw_path, _, query = path.encode("ascii").partition(b"?")
            await app({**scope, "raw_path": raw_path, "query_string": query}, receive, send)

        transport = httpx.ASGITransport(app=with_raw_target if raw_target else app)
        async with asyncio.timeout(timeout), httpx.AsyncClient(
            base_url="http://127.0.0.1", transport=transport
        ) as client:
            if raw_target:
                url = path if path.startswith("/") else "/"
                message = httpx.Request(method, client.base_url.copy_with(raw_path=url.encode("ascii")),
                                        headers=headers, content=content)
                if isinstance(headers, list):
                    message.headers = httpx.Headers(headers)
                return await client.send(message)
            return await client.request(method, path, headers=headers, content=content)

    return asyncio.run(invoke())


def raw_request(server: RequestHttpServer, packet: bytes, *, timeout: float = 15) -> tuple[int, bytes]:
    """Pass the original header pairs and request target to the ASGI app."""
    preamble, _, body = packet.partition(b"\r\n\r\n")
    line, *fields = preamble.decode("latin-1").split("\r\n")
    method, target, _ = line.split(" ")
    headers = []
    for field in fields:
        name, _, value = field.partition(":")
        headers.append((name, value.strip()))
    response = request(server, method, target, headers=headers, content=body, timeout=timeout, raw_target=True)
    return response.status_code, response.content
