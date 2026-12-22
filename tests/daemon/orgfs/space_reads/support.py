# Decisions (slice #1547, design gui-polls-and-write-locks §B.5 items 1-3, §B.7):
# - The space lock is observed, never replaced in behaviour: ``SpaceLockProbe``
#   swaps the facade's per-space ``RLock`` for a counting ``RLock`` that
#   records only outermost acquisitions (depth 0 -> 1) per thread ident.  The
#   lane worker re-enters the lock for nested facade calls, so raw acquire
#   counts would say nothing about how many separate holds a command takes.
# - A commit is parked inside ``StateStore.commit``: the Doc already holds the
#   new state there, so this is the torn window a lock-free read must not see.
#   ``ParkingStores`` wraps the in-memory store factory of the coordinator
#   tests; ``park`` arms one commit, ``fail`` makes the armed one raise.
# - Readers run on daemon threads with a bounded join so a blocking read is a
#   FAIL, never a hung run.
"""Instrumentation shared by the space-read concurrency tests."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, cast

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs, MemoryStores
from mobe.core.edge.adapters.storage.replicated_spaces.storage.vocabulary import StoreError

from tests.daemon.orgfs.coordinator.support import MemoryBlobs, Node, copy_backing


class _CountingRLock:
    """An ``RLock`` that counts outermost acquisitions per thread."""

    def __init__(self, probe: "SpaceLockProbe") -> None:
        self._lock = threading.RLock()
        self._probe = probe
        self._depth = threading.local()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        got = self._lock.acquire(blocking, timeout)
        if got:
            depth = getattr(self._depth, "value", 0)
            if depth == 0:
                self._probe._note(threading.get_ident())
            self._depth.value = depth + 1
        return got

    def release(self) -> None:
        self._depth.value = getattr(self._depth, "value", 1) - 1
        self._lock.release()
        if self._depth.value == 0:
            self._probe._released(threading.get_ident())

    def held_here(self) -> bool:
        return getattr(self._depth, "value", 0) > 0

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()


class SpaceLockProbe:
    """Counts outermost ``_space_lock`` holds of one space, by thread."""

    def __init__(self, fs: LocalOrgFs, space_id: str) -> None:
        self._guard = threading.Lock()
        self.holds: dict[int, int] = {}
        self._hooks: dict[int, Callable[[], None]] = {}
        self.lock = _CountingRLock(self)
        fs._space_lock(space_id)
        with fs._lock:
            fs._space_locks[space_id] = cast(Any, self.lock)

    def _note(self, ident: int) -> None:
        with self._guard:
            self.holds[ident] = self.holds.get(ident, 0) + 1

    def reset(self) -> None:
        with self._guard:
            self.holds.clear()

    def after_release(self, ident: int, hook: Callable[[], None]) -> None:
        """Run *hook* once, right after thread *ident* next releases its outermost hold."""

        with self._guard:
            self._hooks[ident] = hook

    def _released(self, ident: int) -> None:
        with self._guard:
            hook = self._hooks.pop(ident, None)
        if hook is not None:
            hook()

    def count(self, ident: int) -> int:
        with self._guard:
            return self.holds.get(ident, 0)

    def held_here(self) -> bool:
        """Whether the calling thread holds the space lock right now."""

        return self.lock.held_here()


class _ParkingStore:
    def __init__(self, inner: Any, owner: "ParkingStores") -> None:
        self._inner = inner
        self._owner = owner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def commit(self, batch: Any) -> Any:
        self._owner._maybe_park()
        return self._inner.commit(batch)


class ParkingStores(MemoryStores):
    """In-memory stores whose next commit can be parked (and optionally failed)."""

    def __init__(self) -> None:
        super().__init__()
        self._armed = False
        self._fail = False
        self.parked = threading.Event()
        self.release = threading.Event()

    def __call__(self, space_id: str, create: bool) -> Any:
        return _ParkingStore(super().__call__(space_id, create), self)

    def park(self, *, fail: bool = False) -> None:
        self.parked.clear()
        self.release.clear()
        self._fail = fail
        self._armed = True

    def _maybe_park(self) -> None:
        if not self._armed:
            return
        self._armed = False
        self.parked.set()
        self.release.wait(10.0)
        if self._fail:
            raise StoreError("io-error", "parked commit failed on purpose")


@dataclass
class Bounded:
    done: bool = False
    value: Any = None
    error: BaseException | None = None
    ident: int | None = None
    finished: threading.Event = field(default_factory=threading.Event)


def start(fn: Callable[[], Any]) -> tuple[threading.Thread, Bounded]:
    """Run *fn* on a daemon thread; the result lands in the returned box."""

    box = Bounded()

    def run() -> None:
        box.ident = threading.get_ident()
        try:
            box.value = fn()
            box.done = True
        except BaseException as exc:
            box.error = exc
        finally:
            box.finished.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def bounded(fn: Callable[[], Any], timeout: float = 2.0) -> Bounded:
    """Run *fn* and wait at most *timeout* seconds for it."""

    box = start(fn)[1]
    box.finished.wait(timeout)
    return box


class ParkedNode(Node):
    """A coordinator test ``Node`` whose store commits can be parked."""

    def __init__(self, author: str, node_id: str) -> None:
        self.author = author
        self.node_id = node_id
        self.stores = ParkingStores()
        self.blobs = MemoryBlobs()
        self.fs = LocalOrgFs(
            author=author,
            node_id=node_id,
            blobs=self.blobs,
            store_factory=self.stores,
            store_discard=self.stores.discard,
            actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
        )


def clone_parked(origin: Node, space_id: str, author: str, node_id: str) -> ParkedNode:
    """A parked second node holding ``origin``'s durable state of ``space_id``."""

    node = ParkedNode(author, node_id)
    node.stores.backings[space_id] = copy_backing(origin.backing(space_id))
    node.fs.load_space(space_id)
    return node
