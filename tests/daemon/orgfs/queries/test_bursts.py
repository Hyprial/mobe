"""Bursts of queries through the transport's own queue and limits (#1833, O2a).

The four query workers are held until a whole burst has arrived, so the
numbers do not depend on the speed of the machine: they are what is refused
when nothing is answered meanwhile.  ``BEFORE`` is what the same bursts lost
with one handler per space, 128 waiting for each handler and 256 for all,
with the four workers held by four other queries first, as here: 60 and 4
for 300 spaces (the review of #1833 measured it on the real dispatcher).
When the burst holds the workers itself, the same parameters lose 56 and 4.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import SyncRequest, encode_request
from mobe.core.edge.adapters.transport.transport.query_actor import QueryIoOwner
from mobe.core.edge.adapters.transport.transport.zenoh.config import DEFAULT_QUERY_QUEUE_CAPACITY, QUERY_WORKERS
from mobe.core.edge.adapters.transport.transport.zenoh.dispatchers import _QueryDispatcher

from ..binding.support import seed
from .support import KEYS, WAIT, Held, Serving, _matches, _Row, wait_until

OWNER = "user:owner"
BEFORE = {"200 slow": (0, 0), "400 slow": (0, 0), "300 spaces": (60, 4)}


class Query:
    """A native query: it ends with a reply, or is dropped without one."""

    def __init__(self, selector: str, payload: bytes) -> None:
        self.selector, self.payload = selector, payload
        self.replies: list[bytes] = []
        self.ended = threading.Event()

    def reply(self, _key: str, payload: bytes, **_options: object) -> None:
        self.replies.append(bytes(payload))

    def reply_err(self, _payload: bytes) -> None:
        raise AssertionError("a handler failed")

    def drop(self) -> None:
        self.ended.set()

    def answered(self) -> bool:
        assert self.ended.wait(WAIT)
        return bool(self.replies)


class Queue:
    """The serving node behind the query queue of the zenoh transport."""

    def __init__(self, serving: Serving) -> None:
        self.serving = serving
        self.dispatcher = _QueryDispatcher(DEFAULT_QUERY_QUEUE_CAPACITY)
        self.owners: list[tuple[str, QueryIoOwner]] = []
        self.hold = threading.Event()
        serving.wire.declare_query_handler = self._declare  # type: ignore[method-assign]

    def _declare(self, key: str, handler: Callable[..., Any]) -> _Row:
        self.owners.append((key, QueryIoOwner(key, handler, dispatcher=self.dispatcher)))
        return _Row(self.serving.wire.handlers, key, handler)

    def other(self, *keys: str) -> None:
        """Handlers of other functions of the daemon."""

        for key in keys:
            self._declare(key, lambda selector, _payload: ((selector, b"other"),))

    def hold_workers(self) -> None:
        def held(selector: str, _payload: bytes) -> Any:
            assert self.hold.wait(WAIT)
            return ((selector, b""),)

        self._declare("plug", held)
        for _ in range(QUERY_WORKERS):
            self.ask("plug", b"")
        wait_until(lambda: self.dispatcher._queue.empty())  # noqa: SLF001 - the workers have them

    def ask(self, key: str, payload: bytes) -> Query:
        query = Query(key, payload)
        [owner] = [owner for expression, owner in self.owners if _matches(key, expression)]
        owner.admit(query)
        return query

    def pull(self, space: str) -> Query:
        request = SyncRequest(
            space, uuid4().hex, "node-b", OWNER, (("meta", b"\0"), ("tree", b"\0")), 1 << 20,
        )
        return self.ask(KEYS.orgfs3_sync(space, "node-a"), encode_request(request))


@pytest.fixture
def opened(tmp_path: Path) -> Iterator[Callable[[int], tuple[Queue, list[str]]]]:
    servings: list[tuple[Serving, Queue]] = []

    def start(count: int) -> tuple[Queue, list[str]]:
        spaces = seed(tmp_path.resolve(), count)
        serving = Serving(tmp_path)
        queue = Queue(serving)
        servings.append((serving, queue))
        serving.bind()
        return queue, spaces

    yield start
    for serving, queue in servings:
        queue.hold.set()
        serving.close()
        assert queue.dispatcher.stop(WAIT)


@pytest.mark.parametrize(("load", "lost"), [("200 slow", (0, 0)), ("400 slow", (8, 0)), ("300 spaces", (44, 0))])
def test_a_burst_loses_no_more_queries_of_others_than_before(opened: Any, load: str, lost: tuple[int, int]) -> None:
    queue, spaces = opened(300)
    functions = [f"other/{index}" for index in range(20)]
    queue.other(*functions)
    queue.hold_workers()
    others: list[Query] = []
    plain: list[Query] = []
    if load == "300 spaces":
        for index, space in enumerate(spaces):
            others.append(queue.pull(space))
            if index % 15 == 14:
                plain.append(queue.ask(functions[index // 15], b""))
    else:
        slow = int(load.split()[0])
        step = slow // 20
        for index in range(slow):
            queue.pull(spaces[0])
            if index % step == step - 1:
                others.append(queue.pull(spaces[1 + index // step]))
                plain.append(queue.ask(functions[index // step], b""))
    queue.hold.set()
    assert (
        sum(not query.answered() for query in others), sum(not query.answered() for query in plain),
    ) == lost
    if load != "400 slow":
        assert all(now <= before for now, before in zip(lost, BEFORE[load]))


def test_a_space_that_hangs_leaves_two_workers_to_the_others(opened: Any) -> None:
    queue, (first, second, third) = opened(3)
    meshes = queue.serving.runtime._meshes  # noqa: SLF001 - the spaces that are slow
    held = {space: Held() for space in (first, second)}
    for space, hold in held.items():
        meshes[space].host.read_vectors = hold.wrap(meshes[space].host.read_vectors)
    try:
        waiting = [queue.pull(first) for _ in range(6)]
        held[first].wait_entered(2)
        assert queue.pull(third).answered()
        assert [b'"busy"' in query.replies[0] for query in waiting[2:] if query.answered()] == [True] * 4

        waiting += [queue.pull(second) for _ in range(2)]
        held[second].wait_entered(2)
        late = queue.pull(third)
        assert not late.ended.wait(0.05)
    finally:
        for hold in held.values():
            hold.open.set()
    assert late.answered()
    assert all(query.answered() for query in waiting)


def test_the_limits_are_the_defaults() -> None:
    owner = QueryIoOwner("key", lambda *_: (), dispatcher=SimpleNamespace())
    assert (owner._capacity, DEFAULT_QUERY_QUEUE_CAPACITY) == (256, 512)  # noqa: SLF001
