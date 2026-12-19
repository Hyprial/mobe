"""One admitted read-only stream owns one IPC connection, outside unary dispatch."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
import threading
import time
from typing import TYPE_CHECKING, Any

from fastapi import Response

from mobe.kernel import connect_local_ipc, ipc_errors
from ..errors import HttpFailure

if TYPE_CHECKING:
    from ..catalog import Route
    from ..server import RequestHttpServer, _Binding


@dataclass(frozen=True, slots=True)
class StreamAdmission:
    binding: _Binding
    route: Route
    request_id: str
    params: dict[str, Any]
    deadline: float
    digest: str


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


class _Reader:
    def __init__(self, admission: StreamAdmission):
        self.admission = admission
        self.connection = None
        self.closed = threading.Event()
        self.pending = bytearray()
        self.seq = 0

    def close(self):
        self.closed.set()
        if (connection := self.connection) is not None:
            with suppress(OSError):
                connection.shutdown(2)
            with suppress(OSError):
                connection.close()

    def _open(self, deadline):
        grant = self.admission
        self.connection = connect_local_ipc(grant.binding.config.socket_path, _remaining(deadline))
        if self.closed.is_set():
            self.close()
            raise EOFError
        self.connection.settimeout(_remaining(deadline))
        self.connection.sendall(json.dumps({
            "version": 1, "id": grant.request_id, "method": grant.route.name,
            "params": grant.params, "serverStream": True,
        }, separators=(",", ":")).encode() + b"\n")

    def read(self, deadline):
        from ..server import _first_schema_error

        if self.connection is None:
            self._open(deadline)
        assert self.connection is not None
        while (end := self.pending.find(b"\n")) < 0:
            if len(self.pending) >= 4096:
                raise ValueError
            self.connection.settimeout(_remaining(deadline))
            chunk = self.connection.recv(4096 - len(self.pending))
            if not chunk:
                raise EOFError
            self.pending.extend(chunk)
        packet = json.loads(self.pending[:end].decode("utf-8"), object_pairs_hook=_unique)
        del self.pending[:end + 1]
        if (not isinstance(packet, dict) or type(packet.get("version")) is not int
                or packet.pop("version") != 1 or packet.pop("id", None) != self.admission.request_id):
            raise ValueError
        if self.seq and packet.keys() == {"heartbeat"} and packet["heartbeat"] is True:
            return b": ping\n\n", None
        if not self.seq and packet.keys() == {"error"} and isinstance(packet["error"], dict):
            code = packet["error"].get("code")
            if isinstance(code, str) and any(item["code"] == code for item in self.admission.route.errors):
                status = {ipc_errors.CONVERSATION_NOT_MEMBER: 403, ipc_errors.CONVERSATION_NOT_FOUND: 404}.get(code)
                raise HttpFailure(code, "subscription refused", status=status, dispatch="dispatched")
            raise ValueError
        notice = packet.get("result")
        if (packet.keys() != {"result"} or not isinstance(notice, dict)
                or _first_schema_error(self.admission.route.result_schema, notice) is not None
                or type(notice.get("seq")) is not int or notice["seq"] != self.seq + 1
                or (self.seq == 0) != (notice.get("reason") == "open")
                or (notice["type"] == "history" and notice["conversationId"] != self.admission.params.get("conversationId"))):
            raise ValueError
        data = json.dumps(notice, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        frame = f"event: {notice['type']}\ndata: {data}\n\n".encode()
        if len(frame) > 4096:
            raise ValueError
        self.seq += 1
        return frame, notice


class StreamResponse(Response):
    def __init__(self, server: RequestHttpServer, admission: StreamAdmission):
        super().__init__(media_type="text/event-stream", headers={
            "Cache-Control": "no-store", "X-Mobe-Catalog-Digest": admission.digest,
        })
        del self.headers["content-length"]
        self.server = server
        self.grant = admission
        self.reader = _Reader(admission)

    async def __call__(self, scope, receive, send):
        async def disconnected():
            while (await receive())["type"] != "http.disconnect":
                pass

        watch = asyncio.create_task(disconnected())
        pump = asyncio.create_task(self._pump(send))
        try:
            while True:
                done, _ = await asyncio.wait((watch, pump), timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
                if pump in done:
                    return pump.result()
                if watch in done or self.server._binding is not self.grant.binding:
                    return
        finally:
            self.reader.close()
            watch.cancel()
            pump.cancel()
            await asyncio.gather(watch, pump, return_exceptions=True)

    async def _pump(self, send):
        started = False
        expiry = time.monotonic() + 1800
        try:
            while time.monotonic() < expiry:
                deadline = min(expiry, time.monotonic() + 45) if started else self.grant.deadline
                frame, notice = await asyncio.to_thread(self.reader.read, deadline)
                self.server._still(self.grant.binding)
                stop = False
                if notice:
                    observe = getattr(self.server, "observe_catalog", None)
                    if observe:
                        stop = observe(notice["epoch"], notice["phase"], binding=self.grant.binding)
                    stop = stop or notice["type"] == "catalog"
                    self.server._still(self.grant.binding)
                async with asyncio.timeout(5):
                    if not started:
                        if notice is None:
                            raise ValueError
                        epoch = notice["epoch"]
                        if not (epoch.isascii() and epoch.isprintable() and "," not in epoch and epoch.strip() == epoch):
                            raise ValueError
                        self.headers["X-Mobe-Backend-Epoch"] = epoch
                        self.headers["X-Mobe-Backend-Phase"] = notice["phase"]
                        started = True
                        await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
                    self.server._still(self.grant.binding)
                    await send({"type": "http.response.body", "body": frame, "more_body": True})
                if stop:
                    break
        except HttpFailure:
            if not started:
                raise
        except (EOFError, OSError) as error:
            if not started:
                raise HttpFailure(ipc_errors.DAEMON_UNAVAILABLE, "subscription unavailable") from error
        except (ValueError, RecursionError) as error:
            if not started:
                raise HttpFailure("INVALID_RESPONSE", "invalid subscription frame", status=502) from error
        with suppress(OSError):
            async with asyncio.timeout(5):
                await send({"type": "http.response.body", "body": b""})
