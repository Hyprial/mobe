"""Pair two outbound lab connections on an approved, isolated test network.

Run on the lab host, never inside an adapter. No target addresses, shell,
account, key or filesystem API. The opaque route only matches two sockets.
Both jobs authenticate the peer with mTLS before sending fixture data.
Do not expose this listener to the internet.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from ipaddress import IPv4Address, IPv4Network
import re
import threading

PREFIX = b"mobe-lab-1:"
HEADER = len(PREFIX) + 65
LIMIT = 96


def check_bind(host: str) -> None:
    ip = IPv4Address(host)
    if not any(
        ip in IPv4Network(network)
        for network in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError("requires a dedicated private lab interface")


def route(header: bytes) -> tuple[bytes, bytes]:
    if not header.startswith(PREFIX) or not re.fullmatch(
        b"[AB][a-f0-9]{64}", header[len(PREFIX) :]
    ):
        raise ValueError("invalid rendezvous")
    return header[len(PREFIX) : len(PREFIX) + 1], header[-64:]


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


class Switch:
    def __init__(self):
        self.pending = {}
        self.live = 0

    async def handle(self, reader, writer):
        self.live += 1
        try:
            if self.live > LIMIT:
                return
            header = await asyncio.wait_for(reader.readexactly(HEADER), 5)
            role, key = route(header)
            other = b"B" if role == b"A" else b"A"
            waiting = self.pending.pop((other, key), None)
            if waiting is not None and not waiting.done():
                closed = asyncio.Event()
                waiting.set_result((reader, writer, closed))
                await asyncio.wait_for(closed.wait(), 1800)
            elif (role, key) not in self.pending:
                slot = (role, key)
                future = asyncio.get_running_loop().create_future()
                self.pending[slot] = future
                try:
                    remote, target, closed = await asyncio.wait_for(future, 125)
                finally:
                    if self.pending.get(slot) is future:
                        self.pending.pop(slot)
                try:
                    flows = [
                        asyncio.create_task(copy(reader, target)),
                        asyncio.create_task(copy(remote, writer)),
                    ]
                    try:
                        await asyncio.wait(
                            flows, return_when=asyncio.FIRST_COMPLETED, timeout=1800
                        )
                    finally:
                        for task in flows:
                            task.cancel()
                        await asyncio.gather(*flows, return_exceptions=True)
                finally:
                    closed.set()
        except (ValueError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self.live -= 1
            writer.close()


async def serve(host, port, ready=None, stopped=None):
    check_bind(host)
    server = await asyncio.start_server(Switch().handle, host, port)
    try:
        if ready is None:
            await server.serve_forever()
        else:
            ready(server.sockets[0].getsockname())
            await stopped.wait()
    finally:
        server.close()


@contextmanager
def local():
    """A bounded loopback-only switch for integration tests, never a release receipt."""
    stopped = asyncio.Event()
    started = threading.Event()
    address = []

    def bound(addr):
        address.append((addr, asyncio.get_running_loop()))
        started.set()

    thread = threading.Thread(
        target=asyncio.run, args=(serve("127.0.0.1", 0, bound, stopped),), daemon=True
    )
    thread.start()
    try:
        if not started.wait(5):
            raise TimeoutError("switch failed to start")
        yield address[0][0]
    finally:
        if address:
            address[0][1].call_soon_threadsafe(stopped.set)
        thread.join(5)
        if thread.is_alive():
            raise TimeoutError("switch failed to stop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("use an assigned nonprivileged lab port")
    asyncio.run(serve(args.bind, args.port))
