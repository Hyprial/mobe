"""Forward one admitted subscription with downstream backpressure and no body buffering."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Callable

import httpx

from ..config import HostConfig
from ..envelope import HostFailure, Request, Send, failure_reply, header_safe, loads_strict, send_reply
from ..session import GuiSession
from ..upstream import UpstreamClient, relay_request_headers


@dataclass
class StreamReply:
    upstream: UpstreamClient
    config: HostConfig
    session: GuiSession
    request_id: str
    path: str
    name: str
    body: bytes
    validate: Callable[[], None]
    started: bool = False
    released: asyncio.Event = field(default_factory=asyncio.Event, init=False)
    waiting: bool = field(default=False, init=False)

    async def run(self, request: Request, send: Send, streams: dict[str, StreamReply]) -> None:
        generation = self.session.generation
        previous = streams.get(generation)
        if previous is not None and not previous.waiting:
            previous.waiting = True
            try:
                with suppress(TimeoutError):
                    await asyncio.wait_for(previous.released.wait(), 0.5)
            finally:
                previous.waiting = False
        if generation in streams or len(streams) >= 4:
            refusal = HostFailure(429, "HTTP_BUSY", "subscription capacity exhausted", method=self.name)
            await send_reply(send, failure_reply(self.request_id, refusal))
            return
        streams[generation] = self
        watch = asyncio.create_task(request.disconnected())
        pump = asyncio.create_task(self._relay(send))
        deadline = asyncio.get_running_loop().time() + 15
        failure = None
        try:
            while True:
                done, _ = await asyncio.wait((watch, pump), timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
                if watch in done:
                    return
                if pump in done:
                    pump.result()
                    break
                self.validate()
                if not self.started and asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
        except HostFailure as error:
            failure = error.but(method=self.name)
        except (httpx.HTTPError, OSError, ValueError, RecursionError):
            failure = HostFailure(502, "UPSTREAM_UNAVAILABLE", "subscription interrupted", method=self.name)
        finally:
            pump.cancel()
            watch.cancel()
            try:
                await asyncio.gather(watch, pump, return_exceptions=True)
            finally:
                del streams[generation]
                self.released.set()
        if self.started:
            with suppress(OSError):
                async with asyncio.timeout(5):
                    await send({"type": "http.response.body", "body": b""})
        elif failure:
            await send_reply(send, failure_reply(self.request_id, failure))

    async def _relay(self, send: Send) -> None:
        self.validate()
        digest = self.session.catalog_digest
        headers = relay_request_headers(token=self.config.upstream_token, pinned_digest=digest,
                                        request_id=self.request_id, has_body=True)
        headers["accept"] = "text/event-stream"
        outgoing = {"content-type": "text/event-stream; charset=utf-8", "cache-control": "no-store",
                    "x-mobe-request-id": self.request_id, "x-mobe-catalog-digest": digest}
        status = 0
        pending = bytearray()

        async def forward(message):
            nonlocal status
            self.validate()
            if message["type"] == "http.response.start":
                status = message["status"]
                source = httpx.Headers(message["headers"])
                if status != 200:
                    return
                if (source.get("content-type", "").partition(";")[0].strip().lower() != "text/event-stream"
                        or source.get("x-mobe-catalog-digest") != digest):
                    raise HostFailure(409, "CATALOG_MISMATCH", "subscription contract changed")
                for key in ("x-mobe-backend-epoch", "x-mobe-backend-phase"):
                    if (value := source.get(key)) and header_safe(value):
                        outgoing[key] = value
                return
            chunk = message.get("body", b"")
            if status != 200:
                if len(pending) + len(chunk) > 4096:
                    raise ValueError
                pending.extend(chunk)
                return
            while chunk:
                end = chunk.find(b"\n", 0, 4097)
                size = len(chunk) if end < 0 else end + 1
                if len(pending) + size > 4096:
                    raise ValueError
                pending.extend(chunk[:size])
                chunk = chunk[size:]
                if not pending.endswith((b"\n\n", b"\r\n\r\n")):
                    continue
                frame = bytes(pending)
                pending.clear()
                self.validate()
                async with asyncio.timeout(5):
                    if not self.started:
                        if not frame.startswith((b"event: reset\n", b"event: reset\r\n")):
                            raise ValueError
                        self.started = True
                        await send({"type": "http.response.start", "status": 200,
                                    "headers": [(k.encode(), v.encode()) for k, v in outgoing.items()]})
                    self.validate()
                    await send({"type": "http.response.body", "body": frame, "more_body": True})

        url = httpx.URL(self.config.endpoint + self.path)
        if self.upstream.embedded is not None:
            headers.update({"host": url.netloc.decode(), "content-length": str(len(self.body))})
            scope = {"type": "http", "method": "POST", "path": url.path, "http_version": "1.1",
                     "scheme": url.scheme, "query_string": url.query, "raw_path": url.raw_path,
                     "headers": [(key.encode(), value.encode()) for key, value in headers.items()]}
            request = asyncio.Queue(maxsize=1)
            request.put_nowait({"type": "http.request", "body": self.body})
            await self.upstream.embedded(scope, request.get, forward)
        else:
            async with self.upstream._client.stream("POST", url, headers=headers, content=self.body, timeout=45) as response:
                await forward({"type": "http.response.start", "status": response.status_code, "headers": response.headers.raw})
                async for chunk in response.aiter_bytes():
                    await forward({"type": "http.response.body", "body": chunk})
        if status != 200:
            error = loads_strict(bytes(pending))
            code = error.get("code") if isinstance(error, dict) else None
            if not (400 <= status < 600 and isinstance(code, str) and code.isidentifier() and code.isupper()):
                raise ValueError
            raise HostFailure(status, code, "subscription refused")
        if pending or not self.started:
            raise ValueError
