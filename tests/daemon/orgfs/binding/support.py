"""A runtime on the real transport authority over a native session that records puts."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from mobe.core.app.application.messaging.orgfs_binding import registration_room
from mobe.core.app.composition.actors import create_generation_scheduler
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.adapters.transport.transport.session_actor import TransportSessionAuthority

Fields = dict[str, object]


class _Registration:
    def close(self) -> None:
        return None


class Native:
    """Declarations always succeed; every announce is kept, decoded."""

    config = SimpleNamespace(connect=())

    def __init__(self) -> None:
        self.announces: list[list[str]] = []
        self.refuse_puts = False

    def _declare(self, *_args: object, **_kwargs: object) -> _Registration:
        return _Registration()

    subscribe = observe_liveliness = declare_queryable = _declare
    declare_query_handler = declare_liveliness = _declare

    def put(self, key: str, payload: bytes) -> None:
        if self.refuse_puts:
            raise RuntimeError("no session")
        if "/org/fs/announce/" in key:
            spaces = json.loads(payload)["spaces"]
            self.announces.append(sorted(space["spaceId"] for space in spaces))

    def validate_endpoints(self, _endpoints: object) -> None:
        return None

    def drain_queries(self) -> None:
        return None

    def resume_queries(self) -> None:
        return None

    def session_health(self) -> Fields:
        return {"state": "open"}

    def close(self) -> None:
        return None


class ManualTimers:
    """The scheduler port, fired by the test instead of by the clock."""

    def __init__(self) -> None:
        self.armed: dict[str, tuple[int, float, Callable[[int], None]]] = {}
        self.arms = 0
        self.open = True

    def schedule(self, key: str, generation: int, delay: float, callback: Callable[[int], None]) -> bool:
        if not self.open:
            return False
        self.armed[key] = (generation, delay, callback)
        self.arms += 1
        return True

    def cancel(self, key: str) -> bool:
        return self.armed.pop(key, None) is not None

    def fire(self) -> None:
        armed, self.armed = self.armed, {}
        for generation, _delay, callback in armed.values():
            callback(generation)


class Node:
    """One state directory with its runtime, transport authority and log."""

    def __init__(self, state_dir: Path, *, declarations: int = 1024, native: Native | None = None) -> None:
        self.state_dir = state_dir
        self.declarations = declarations
        self.log: list[tuple[str, Fields]] = []
        self.timers = ManualTimers()
        self.native = native or Native()
        self.runtime = OrgFsRuntime(
            state_dir, node_id="node-a", author="user:owner", scheduler=self.timers,
            logger=lambda _level, event, **fields: self.log.append((event, fields)),
            actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
        )
        self.transport: TransportSessionAuthority | None = None

    def bind(self, **options: Any) -> None:
        self.transport = TransportSessionAuthority(
            self.native, declaration_capacity=self.declarations,
            actor_host_fallback=standalone_actor_host_registry,
            scheduler_factory=create_generation_scheduler,
        )
        self.runtime.bind_transport(
            self.transport,
            registration_room=registration_room(self.transport, declarations=self.declarations),
            **options,
        )

    def events(self, name: str) -> list[Fields]:
        return [fields for event, fields in self.log if event == name]

    def create(self, name: str) -> str:
        return self.runtime.facade.create_space(name).space_id

    def close(self) -> None:
        self.runtime.close()
        if self.transport is not None:
            self.transport.close()


def seed(state_dir: Path, count: int) -> list[str]:
    """Create ``count`` spaces without a transport, oldest first."""

    node = Node(state_dir)
    try:
        return [node.create(f"space-{index}") for index in range(count)]
    finally:
        node.close()


def wait_until(done: Callable[[], bool], timeout: float = 5.0) -> None:
    """Wait for work of another thread, or fail."""

    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline, "the expected state did not come"
        time.sleep(0.005)


__all__ = ["ManualTimers", "Native", "Node", "seed", "wait_until"]
