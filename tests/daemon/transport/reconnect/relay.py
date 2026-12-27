"""A small TCP relay between two sessions, so a test can cut and restore the one
connection between them without touching a firewall or a network setting.

Decision record (file header; no inline comments by repository rule):
- The dialing session connects to the relay and the relay connects to the
  listening session. Nothing else listens on the relay's port, so the relay is
  in the path: its byte counters show that traffic went through it.
- A cut is silent. The relay stops listening and goes on reading from both
  sockets of every open connection, dropping what it read. The sender's buffer
  never fills and no end of stream reaches either session, so neither is told
  that the connection is gone, exactly as after a cable is pulled. The link ends
  only when zenoh's lease runs out; zenoh then closes its socket, which the
  relay sees as an end of stream.
- A connection counts as open until both of its directions have ended, which is
  when the sessions on both ends closed their side of it.
- A restore listens again on the same port. The connections a cut black-holed
  stay black-holed: a repaired cable does not bring back the connections that
  died with it, so a connection forwards only while the relay is forwarding
  and the connection was accepted in the current epoch.
- The first listener binds port zero, so the OS assigns the port; later
  restores bind the port that first listener got. Nothing probes a port and
  releases it for someone else to take.
- One write guard covers the forwarding check, the write, the byte counter and
  the time of the last forwarded byte, and also the cut's flag, timestamp and
  snapshot. No chunk is half forwarded across a cut. The stamp is taken BEFORE
  the write, so a byte a session received can never be newer than the stamp:
  each session closes its side no earlier than one lease after the last byte
  it received, so ``idle_at_close`` (the close of the last open connection
  minus the last forwarded byte) is at least the lease, by construction and
  with no timing margin.
- Every accepted socket is registered before anything else can raise, and one
  failed upstream connect only drops that one connection: the accept loop
  keeps accepting. Every thread is registered, and ``close`` cuts, shuts the
  sockets down and joins the threads, so nothing outlives the test.
- Every wait in this module has a deadline.
"""

from __future__ import annotations

import errno
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

POLL_SECONDS = 0.01
BUFFER_BYTES = 65536
JOIN_SECONDS = 5.0


def free_port() -> int:
    """A port for a zenoh peer to listen on; a relay binds port zero instead."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def endpoint(port: int) -> str:
    return f"tcp/127.0.0.1:{port}"


@dataclass(frozen=True)
class Snapshot:
    """What the relay did up to one moment."""

    connections: int = 0
    open: int = 0
    to_listening: int = 0
    from_listening: int = 0
    discarded: int = 0

    @property
    def forwarded(self) -> int:
        return self.to_listening + self.from_listening


class _Connection:
    """The two directions of one bridged connection and whether both ended."""

    def __init__(self) -> None:
        self.ended = 0
        self.guard = threading.Lock()


class Relay:
    """Listen on a free loopback port and bridge every connection to ``target``."""

    def __init__(self, target: int) -> None:
        self.port = 0
        self.target_port = target
        self._target = ("127.0.0.1", target)
        self._snapshot = Snapshot()
        self._guard = threading.Lock()
        self._write_guard = threading.Lock()
        self._forwarding = threading.Event()
        self._epoch = 0
        self._listener: socket.socket | None = None
        self._accepting: threading.Thread | None = None
        self._bridges: list[threading.Thread] = []
        self._streams: list[socket.socket] = []
        self.cut_at: float | None = None
        self.restored_at: float | None = None
        self.closed_at: float | None = None
        self.last_activity: float | None = None
        self.at_cut = Snapshot()
        self.restore()

    def endpoint(self) -> str:
        return endpoint(self.port)

    def snapshot(self) -> Snapshot:
        with self._guard:
            return self._snapshot

    def _add(self, **deltas: int) -> None:
        with self._guard:
            self._snapshot = replace(
                self._snapshot,
                **{name: getattr(self._snapshot, name) + delta for name, delta in deltas.items()},
            )

    def cut(self) -> None:
        """Stop listening and black-hole every open connection."""

        with self._write_guard:
            self._forwarding.clear()
            self.cut_at = time.monotonic()
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()
        accepting, self._accepting = self._accepting, None
        if accepting is not None:
            accepting.join(timeout=JOIN_SECONDS)
            assert not accepting.is_alive(), "the relay's accept thread did not stop"
        with self._guard:
            self.closed_at = None
            self.at_cut = self._snapshot

    def restore(self) -> None:
        """Listen again, on the port the first listener was given."""

        with self._guard:
            self._epoch += 1
            epoch = self._epoch
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.port))
        listener.listen(8)
        listener.settimeout(POLL_SECONDS)
        self.port = int(listener.getsockname()[1])
        self._listener = listener
        self._forwarding.set()
        self.restored_at = time.monotonic()
        accepting = threading.Thread(
            target=self._accept_loop, args=(listener, epoch), name="test-relay-accept", daemon=True
        )
        self._accepting = accepting
        accepting.start()

    def close(self) -> None:
        """Cut, then end every connection and join every thread."""

        self.cut()
        with self._guard:
            streams, self._streams = self._streams, []
        for stream in streams:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            stream.close()
        with self._guard:
            bridges, self._bridges = self._bridges, []
        deadline = time.monotonic() + JOIN_SECONDS
        for bridge in bridges:
            bridge.join(timeout=max(0.0, deadline - time.monotonic()))
        alive = [bridge.name for bridge in bridges if bridge.is_alive()]
        assert not alive, f"the relay's bridge threads did not stop: {alive}"

    def _accept_loop(self, listener: socket.socket, epoch: int) -> None:
        while self._forwarding.is_set():
            try:
                dialed, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            if not self._forwarding.is_set():
                dialed.close()
                return
            with self._guard:
                self._streams.append(dialed)
            try:
                upstream = socket.create_connection(self._target, timeout=JOIN_SECONDS)
            except OSError:
                dialed.close()
                continue
            with self._guard:
                self._streams.append(upstream)
            upstream.settimeout(None)
            dialed.settimeout(None)
            self._add(connections=1, open=1)
            bridge = threading.Thread(
                target=self._bridge,
                args=(dialed, upstream, epoch),
                name="test-relay-bridge",
                daemon=True,
            )
            with self._guard:
                self._bridges.append(bridge)
            bridge.start()

    def _bridge(self, dialed: socket.socket, upstream: socket.socket, epoch: int) -> None:
        connection = _Connection()

        def direction(source: socket.socket, sink: socket.socket, towards_listening: bool) -> None:
            try:
                self._pump(source, sink, epoch, towards_listening)
            finally:
                self._direction_ended(connection, dialed, upstream)

        pump = threading.Thread(
            target=direction, args=(dialed, upstream, True), name="test-relay-pump", daemon=True
        )
        with self._guard:
            self._bridges.append(pump)
        pump.start()
        direction(upstream, dialed, False)

    def _direction_ended(self, connection: _Connection, dialed: socket.socket, upstream: socket.socket) -> None:
        with connection.guard:
            connection.ended += 1
            last = connection.ended == 2
        if not last:
            return
        for sock in (dialed, upstream):
            try:
                sock.close()
            except OSError:
                pass
        with self._guard:
            closed = self._snapshot.open - 1
            self._snapshot = replace(self._snapshot, open=closed)
            if closed == 0:
                self.closed_at = time.monotonic()

    def _pump(self, source: socket.socket, sink: socket.socket, epoch: int, towards_listening: bool) -> None:
        counter = "to_listening" if towards_listening else "from_listening"
        while True:
            try:
                data = source.recv(BUFFER_BYTES)
            except OSError:
                return
            if not data:
                return
            with self._write_guard:
                if not self._forwarding.is_set() or epoch != self._epoch:
                    self._add(discarded=len(data))
                    continue
                stamp = time.monotonic()
                try:
                    sink.sendall(data)
                except OSError:
                    return
                self._add(**{counter: len(data)})
                self.last_activity = stamp

    def seconds_since_cut(self) -> float:
        assert self.cut_at is not None, "the relay was not cut"
        return time.monotonic() - self.cut_at

    def seconds_since_restore(self) -> float:
        """Seconds since the last restore."""

        assert self.restored_at is not None, "the relay was never restored"
        return time.monotonic() - self.restored_at

    def seconds_closed_after_cut(self) -> float | None:
        """How long after the cut the sessions had closed every connection."""

        if self.closed_at is None or self.cut_at is None:
            return None
        return self.closed_at - self.cut_at

    def idle_at_close(self) -> float | None:
        """Silence before the last connection closed: close minus last forwarded byte."""

        if self.closed_at is None or self.last_activity is None:
            return None
        return self.closed_at - self.last_activity

    def wait_until(
        self, what: str, holds: Callable[[Snapshot], bool], *, timeout: float
    ) -> Snapshot | None:
        """Poll the counters until ``holds`` is true; None at the deadline."""

        started = time.monotonic()
        deadline = started + timeout
        while True:
            snapshot = self.snapshot()
            if holds(snapshot):
                print(f"  the relay: {what}: holds after {(time.monotonic() - started) * 1000:.0f} ms", flush=True)
                return snapshot
            if time.monotonic() >= deadline:
                print(f"  the relay: {what}: DID NOT hold within {timeout:.1f}s", flush=True)
                return None
            time.sleep(POLL_SECONDS)


def nothing_listens(port: int) -> bool:
    """Whether the loopback port refuses connections (the relay is cut)."""

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return False
    except OSError as error:
        return error.errno == errno.ECONNREFUSED
