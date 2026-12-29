"""Private channels for a single lab session. No script-supplied endpoint or payload."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import selectors
import socket
import ssl
import threading

from ..catalog import unique
from . import link


ISSUER, RELAY = b"I", b"R"
LOCAL = "127.0.0.1"
MAX_FRAME = 32768


def valid_service(value: bytes) -> bool:
    return value in (ISSUER, RELAY)


def port(value: int) -> int:
    if type(value) is not int or not 1024 <= value <= 65535:
        raise ValueError("expected a local nonprivileged test port")
    return value


def exact(sock, size):
    buf = bytearray()
    while len(buf) < size:
        part = sock.recv(size - len(buf))
        if not part:
            raise ConnectionError("lab peer disconnected")
        buf.extend(part)
    return bytes(buf)


class Exchange:
    """Ordered setup barrier. This socket is never handed to a product adapter."""

    def __init__(self, sock, session):
        self.sock, self.session = sock, session

    def send(self, step: str, data: dict) -> None:
        payload = json.dumps([self.session, step, data]).encode()
        if len(payload) > MAX_FRAME:
            raise ValueError("oversize setup record")
        self.sock.sendall(len(payload).to_bytes(4, "big") + payload)

    def receive(self, step: str) -> dict:
        length = int.from_bytes(exact(self.sock, 4), "big")
        if not 0 < length <= MAX_FRAME:
            raise ValueError("invalid setup record length")
        message = json.loads(exact(self.sock, length), object_pairs_hook=unique)
        if (
            not isinstance(message, list)
            or len(message) != 3
            or message[:2] != [self.session, step]
            or not isinstance(message[2], dict)
        ):
            raise ValueError("unexpected lab step")
        return message[2]


class Services:
    """A owns exactly two services. B can only ask for a stream to one of those.

    A stays available through B's last product assertion. The data sockets are
    independent of the setup exchange. Neither side ever sends a target address.
    """

    def __init__(self, address, session, role, trust):
        self.address, self.session, self.role, self.trust = (
            address,
            session,
            role,
            trust,
        )
        self.done = threading.Event()
        self.relay_connected = False
        self.lock = threading.Lock()
        self.serial = 0
        self.request = link.dial(address, link.slot(session, "services"), role, trust)
        self.request.settimeout(1)
        self.pool = ThreadPoolExecutor(28)
        self.limit = threading.BoundedSemaphore(24)
        self.listeners = []
        self.targets = {}
        self.tasks = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.done.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.request.close()
        for listener in self.listeners:
            listener.close()

    def offer(self, issuer: int, relay: int):
        if self.role != "A" or self.targets:
            raise ValueError("unexpected issuer")
        self.targets = {ISSUER: port(issuer), RELAY: port(relay)}
        self.tasks.append(self.pool.submit(self._requests))

    def listen(self, kind: bytes, preferred: int | None = None) -> int:
        if self.role != "B" or not valid_service(kind) or len(self.listeners) >= 2:
            raise ValueError("unexpected local fixture")
        listener = socket.socket()
        self.listeners.append(listener)
        listener.bind((LOCAL, port(preferred) if preferred is not None else 0))
        listener.settimeout(0.25)
        listener.listen(12)
        self.tasks.append(self.pool.submit(self._connections, listener, kind))
        return listener.getsockname()[1]

    def _requests(self):
        while not self.done.is_set():
            try:
                kind = self.request.recv(1)
            except TimeoutError:
                continue
            if not valid_service(kind):
                raise ConnectionError("unexpected service or peer closed")
            self._open(kind, None)

    def _connections(self, listener, kind):
        while not self.done.is_set():
            try:
                stream, _ = listener.accept()
            except TimeoutError:
                continue
            try:
                self._open(kind, stream)
            except BaseException:
                stream.close()
                raise

    def _open(self, kind, local):
        if not self.limit.acquire(timeout=3):
            raise TimeoutError("lab connection limit")
        with self.lock:
            self.serial += 1
            if local is not None:
                self.request.sendall(kind)
            key = link.slot(self.session, f"service-{self.serial}-{kind[0]}")
            self.pool.submit(self._copy, key, kind, local)

    def _copy(self, key, kind, local):
        try:
            with link.dial(self.address, key, self.role, self.trust, 12) as peer:
                if local is None:
                    local = socket.create_connection(
                        (LOCAL, self.targets[kind]), timeout=5
                    )
                self._transfer(local, peer, kind)
        except (OSError, ValueError):
            return
        finally:
            if local is not None:
                local.close()
            self.limit.release()

    def _transfer(self, local, peer: ssl.SSLSocket, kind: bytes):
        local.settimeout(6)
        peer.settimeout(6)
        seen = set()
        with selectors.DefaultSelector() as poll:
            poll.register(local, selectors.EVENT_READ, peer)
            poll.register(peer, selectors.EVENT_READ, local)
            while not self.done.is_set():
                for key, _ in poll.select(0.25):
                    source, target = key.fileobj, key.data
                    while True:
                        data = source.recv(32768)
                        if not data:
                            return
                        target.sendall(data)
                        seen.add(source is peer)
                        if kind == RELAY and len(seen) == 2:
                            self.relay_connected = True
                        if source is not peer or not peer.pending():
                            break

    def check(self):
        for task in self.tasks:
            if task.done():
                task.result()
                raise ConnectionError("service stopped")
        if not self.relay_connected:
            raise ConnectionError("lab relay was never reached")
