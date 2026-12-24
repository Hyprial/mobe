"""Two nodes whose queries a real reconfigure of the asking node cuts (#2144).

This rig never raises ``TimeoutError`` itself.  A held query stays inside the
native session until the transport authority drains or replaces it, and then
returns the real answer, which the authority throws away.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

from ..binding.support import Node
from ..queries.support import BOB, KEYS, WAIT, Serving, Wire, background, wait_until

SYNC = "/org/fs3/sync/"
BLOB = "/org/fs/blob/"
LIVELINESS = "/liveliness/actor/"
ENDPOINTS = ("tcp/127.0.0.1:1",)


class HoldingWire(Wire):
    """Keeps the chosen queries running until the session is drained or replaced."""

    def __init__(self) -> None:
        super().__init__()
        self.lively: tuple[str, ...] = ()
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.entered = threading.Semaphore(0)
        self.ends_at_the_drain = False
        self._chosen: list[list[Any]] = []
        self._running: list[threading.Event] = []

    def hold(self, part: str, skip: int = 0) -> None:
        """Hold one query whose key contains ``part``, after ``skip`` others."""

        self._chosen.append([part, skip])

    def _wait_if_chosen(self, key: str) -> None:
        for row in tuple(self._chosen):
            if row[0] in key:
                row[1] -= 1
                if row[1] >= 0:
                    return
                self._chosen.remove(row)
                ended = threading.Event()
                self._running.append(ended)
                self.entered.release()
                assert ended.wait(WAIT), "the session was not replaced"
                return

    def _end_running(self) -> None:
        running, self._running = self._running, []
        for ended in running:
            ended.set()

    def query(self, key: str, payload: bytes, **options: object) -> Sequence[Any]:
        self.asked.append((key, json.loads(payload)))
        self._wait_if_chosen(key)
        return super().query(key, payload, **options)

    def get_liveliness(self, _key: str, *, timeout: float) -> list[Any]:
        self._wait_if_chosen(LIVELINESS)
        prefix = f"{KEYS.prefix}{LIVELINESS}"
        return [SimpleNamespace(key=f"{prefix}{node}", payload=b"", kind="put") for node in self.lively]

    def drain_queries(self) -> None:
        if self.ends_at_the_drain:
            self._end_running()

    def reconfigure_connect(self, endpoints: object) -> None:
        super().reconfigure_connect(endpoints)
        self._end_running()

    def holders_asked(self) -> list[str]:
        return [key.rsplit("/", 1)[-1] for key, _payload in self.asked if SYNC in key]

    def offsets_asked(self) -> list[int]:
        """The place each block query asked for; a request leaves out the place 0."""

        return [payload.get("offset", 0) for key, payload in self.asked if BLOB in key]


class Asker(Serving):
    """The device of bob.  It knows one real holder under every name in ``holders``."""

    def __init__(self, state_dir: Path, holder: Serving, *, holders: tuple[str, ...] = ("node-b",)) -> None:
        self.wire: HoldingWire = HoldingWire()
        self.node = Node(state_dir.resolve(), native=self.wire)
        self.holders = holders
        self.options = {"holder_candidates": lambda: self.holders, "supplier_online": lambda _node: True}
        self.holder = holder
        self.pulls: list[tuple[str, str]] = []
        self.runtime.author = self.runtime.facade.author = BOB
        self.wire.on_query = self._answer
        self.bind()
        self.runtime._node_gate_refusal = lambda _space: lambda _node: None  # noqa: SLF001 - trusted holders

    def _answer(self, key: str, payload: bytes) -> list[Any]:
        name = key.rsplit("/", 1)[-1]
        asked = key.replace(f"/{name}", "/node-a") if SYNC in key else key
        return [
            SimpleNamespace(key=key, payload=frame.replace(b'"supplier":"node-a"', f'"supplier":"{name}"'.encode()))
            for frame in self.holder.wire.ask(asked, payload)
        ]

    def alone(self, space: str) -> Any:
        """The resident sync of ``space``, which from now on pulls only when the test says so."""

        sync = self.runtime._mesh(space)  # noqa: SLF001 - the pulls of the test
        wait_until(sync.idle)
        sync.schedule_sync_from = lambda node: self.pulls.append((space, node)) or False
        wait_until(sync.idle)
        self.wire.asked.clear()
        return sync

    def replace_session(self) -> None:
        self.node.transport.reconfigure_connect(ENDPOINTS)

    def cut(
        self, part: str, call: Callable[[], Any], *, skip: int = 0, before: Callable[[], object] = lambda: None,
    ) -> Any:
        """The result or error of ``call`` while a reconfigure cuts its query for ``part``.

        ``before`` runs while the query is held and the reconfigure has not begun.
        """

        self.wire.hold(part, skip)
        with background(call) as results:
            assert self.wire.entered.acquire(timeout=WAIT), "the query was not asked"
            before()
            self.replace_session()
        return results[0]

    def failures(self, node: str = "node-b") -> tuple[int, int]:
        """The failures counted for ``node``: for every space, and for all its own spaces."""

        meshes = self.runtime._meshes.values()  # noqa: SLF001
        return (
            self.runtime._supplier_sync_health.failure_count(node),  # noqa: SLF001
            sum(sync._supplier_sync_local_health.failure_count(node) for sync in meshes),  # noqa: SLF001
        )

    def text(self, space: str, name: str) -> str:
        return self.runtime.facade.read_text(space, name)[0]


def interrupted(result: object) -> bool:
    return type(result).__name__ == "SyncInterrupted"


__all__ = [
    "BLOB", "LIVELINESS", "SYNC", "Asker", "HoldingWire", "interrupted", "wait_until",
]
