"""Bursts of queries through the transport's own queue and limits (#1833, O2a).

The four query workers are held until a whole burst has arrived, so the
numbers do not depend on the speed of the machine: they are what is refused
when nothing is answered meanwhile.  ``BEFORE`` is what the same bursts lost
with one handler per space, 128 waiting for each handler and 256 for all,
with the four workers held by four other queries first, as here: 60 and 4
for 300 spaces (the review of #1833 measured it on the real dispatcher).
When the burst holds the workers itself, the same parameters lose 56 and 4.

Each case runs on the Python and on the Rust transport: the handlers are
declared on one native transport and asked over loopback from a second one.
The queries of a burst leave ``SPACING`` apart so that they arrive in the
order they were asked, and the workers are released ``SETTLE`` after the
last one.  Only the 400 slow case depends on that order, with four places of
slack at the limit of one handler.  Every registration is kept: the Rust one
undeclares its handler when the object is dropped.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import SyncRequest, encode_request
from mobe.core.edge.adapters.transport.transport.native.selection import build_native_transport
from mobe.core.edge.adapters.transport.transport.query_actor import QueryIoOwner
from mobe.core.edge.adapters.transport.transport.zenoh.config import DEFAULT_QUERY_QUEUE_CAPACITY
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    default_transport_config,
    free_endpoint,
    require_transport_impl,
)

from ..binding.support import seed
from .support import KEYS, WAIT, Held, Serving, wait_until

OWNER = "user:owner"
BEFORE = {"200 slow": (0, 0), "400 slow": (0, 0), "300 spaces": (60, 4)}
WORKERS = 4
SPACING = 0.003
SETTLE = 1.0
ANSWER_WAIT = 60.0


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


class Query:
    """One query on the wire: it ends with a reply, or without one."""

    def __init__(self, asker: Any, key: str, payload: bytes) -> None:
        self.replies: list[bytes] = []
        self.failures: list[str] = []
        self.ended = threading.Event()
        self.thread = threading.Thread(target=self._ask, args=(asker, key, payload), daemon=True)
        self.thread.start()

    def _ask(self, asker: Any, key: str, payload: bytes) -> None:
        errors: list[str] = []
        try:
            samples = asker.query(key, payload, timeout=ANSWER_WAIT, errors=errors)
            self.replies.extend(bytes(sample.payload) for sample in samples)
            self.failures.extend(errors)
        except Exception as error:  # noqa: BLE001 - answered() reports it
            self.failures.append(repr(error))
        finally:
            self.ended.set()

    def answered(self) -> bool:
        assert self.ended.wait(WAIT)
        assert self.failures == []
        return bool(self.replies)


class Queue:
    """The serving node behind the query queue of one transport implementation."""

    def __init__(self, serving: Serving, impl: str) -> None:
        require_transport_impl(impl)
        endpoint = free_endpoint()
        self.owner = build_native_transport(
            replace(default_transport_config(), listen=(endpoint,)), implementation=impl,
        )
        self.asker = build_native_transport(
            replace(default_transport_config(), connect=(endpoint,)), implementation=impl,
        )
        self.serving = serving
        self.serving = serving
        self.hold = threading.Event()
        self.queries: list[Query] = []
        self.registrations: list[Any] = []
        self.fences = 0
        self.fence()
        serving.wire.declare_query_handler = self._declare  # type: ignore[method-assign]

    def _declare(self, key: str, handler: Callable[..., Any]) -> Any:
        registration = self.owner.declare_query_handler(key, handler, generation=1)
        self.registrations.append(registration)
        return registration

    def fence(self) -> None:
        """Wait until the asker reaches every handler declared before this one."""

        self.fences += 1
        probe = f"mobe/v1/dm/fence-{self.fences}"
        self._declare(probe, lambda selector, _payload: ((selector, b"up"),))
        wait_until(lambda: bool(self.asker.query(probe, b"", timeout=0.5)), WAIT)

    def other(self, *keys: str) -> None:
        """Handlers of other functions of the daemon."""

        for key in keys:
            self._declare(key, lambda selector, _payload: ((selector, b"other"),))

    def hold_workers(self) -> None:
        entered = threading.Semaphore(0)

        def held(selector: str, _payload: bytes) -> Any:
            entered.release()
            assert self.hold.wait(ANSWER_WAIT)
            return ((selector, b""),)

        self._declare("mobe/v1/dm/plug", held)
        self.fence()
        for _ in range(WORKERS):
            self.ask("mobe/v1/dm/plug", b"")
        for _ in range(WORKERS):
            assert entered.acquire(timeout=WAIT)

    def ask(self, key: str, payload: bytes) -> Query:
        query = Query(self.asker, key, payload)
        self.queries.append(query)
        time.sleep(SPACING)
        return query

    def pull(self, space: str) -> Query:
        request = SyncRequest(
            space, uuid4().hex, "node-b", OWNER, (("meta", b"\0"), ("tree", b"\0")), 1 << 20,
        )
        return self.ask(KEYS.orgfs3_sync(space, "node-a"), encode_request(request))

    def close(self) -> None:
        self.hold.set()
        for query in self.queries:
            query.thread.join(WAIT)
        self.asker.close()
        self.owner.close()


@pytest.fixture(params=IMPLEMENTATIONS)
def opened(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Callable[[int], tuple[Queue, list[str]]]]:
    servings: list[tuple[Serving, Queue]] = []

    def start(count: int) -> tuple[Queue, list[str]]:
        spaces = seed(tmp_path.resolve(), count)
        serving = Serving(tmp_path)
        queue = Queue(serving, request.param)
        servings.append((serving, queue))
        serving.bind()
        queue.fence()
        return queue, spaces

    yield start
    for serving, queue in servings:
        queue.hold.set()
        serving.close()
        queue.close()


@pytest.mark.parametrize(("load", "lost"), [("200 slow", (0, 0)), ("400 slow", (8, 0)), ("300 spaces", (44, 0))])
def test_a_burst_loses_no_more_queries_of_others_than_before(opened: Any, load: str, lost: tuple[int, int]) -> None:
    queue, spaces = opened(300)
    functions = [f"mobe/v1/dm/other-{index}" for index in range(20)]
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
    time.sleep(SETTLE)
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
        wait_until(lambda: sum(query.ended.is_set() for query in waiting) >= 4)
        assert [b'"busy"' in query.replies[0] for query in waiting if query.ended.is_set()] == [True] * 4

        waiting += [queue.pull(second) for _ in range(2)]
        held[second].wait_entered(2)
        late = queue.pull(third)
        assert not late.ended.wait(0.3)
    finally:
        for hold in held.values():
            hold.open.set()
    assert late.answered()
    assert all(query.answered() for query in waiting)


def test_the_limits_are_the_defaults() -> None:
    owner = QueryIoOwner("key", lambda *_: (), dispatcher=SimpleNamespace())
    assert (owner._capacity, DEFAULT_QUERY_QUEUE_CAPACITY) == (256, 512)  # noqa: SLF001
