"""Shared helpers for the per-conversation write lock tests (#1546).

Threads started here are daemon threads joined with a bound, so a write that
blocks forever is a FAIL with a message, never a hung test run.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.conversations.conversation_support import OWNER_PRINCIPAL

OWNER = "user:alice"
CONVERSATION_A = "c.writelockaaaaaaaaaaaaaaaaaaa"
CONVERSATION_B = "c.writelockaaaaaaaaaaaaaaaaaab"


def local_fs() -> LocalOrgFs:
    return LocalOrgFs(
        author=OWNER,
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
    )


def private_space(fs: Any) -> str:
    return fs.create_space("private").space_id


class Outcome:
    """The result or the exception of one call run on a background thread."""

    def __init__(self, target: Callable[[], Any], name: str | None = None) -> None:
        self.value: Any = None
        self.error: BaseException | None = None
        self.finished_at: float | None = None
        self._thread = threading.Thread(target=self._run, args=(target,), name=name, daemon=True)

    def _run(self, target: Callable[[], Any]) -> None:
        try:
            self.value = target()
        except BaseException as error:  # noqa: BLE001 - reported by the test
            self.error = error
        finally:
            self.finished_at = time.monotonic()

    def start(self) -> Outcome:
        self._thread.start()
        return self

    def join(self, timeout: float) -> bool:
        self._thread.join(timeout)
        return not self._thread.is_alive()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()


def start(target: Callable[[], Any], name: str | None = None) -> Outcome:
    return Outcome(target, name).start()


def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()


class CapacityFs:
    """A LocalOrgFs proxy whose writes take *latency* and admit *capacity* at once.

    A write over capacity answers ``resource-exhausted`` the way the space
    actor admission does, until ``max_refusals`` writes were refused;
    ``exhausted`` makes every write answer it.  Setting ``_effect_closed``
    mirrors the facade's close flag.
    """

    def __init__(
        self, inner: Any, *, capacity: int = 1_000, latency: float = 0.0, max_refusals: int | None = None,
    ) -> None:
        self.inner = inner
        self.capacity = capacity
        self.max_refusals = max_refusals
        self.latency = latency
        self.exhausted = False
        self._effect_closed = False
        self._lock = threading.Lock()
        self.in_flight = 0
        self.peak = 0
        self.writes = 0
        self.refused = 0

    @property
    def author(self) -> str:
        return self.inner.author

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def write_text(self, space: str, path: str, content: str, **options: Any) -> Any:
        with self._lock:
            self.writes += 1
            shrunk = self.max_refusals is None or self.refused < self.max_refusals
            if self.exhausted or (shrunk and self.in_flight >= self.capacity):
                self.refused += 1
                raise OrgFsError("resource-exhausted", {"message": "test capacity is full"})
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
        try:
            if self.latency:
                time.sleep(self.latency)
            return self.inner.write_text(space, path, content, **options)
        finally:
            with self._lock:
                self.in_flight -= 1


class MemoryFs:
    """The few OrgFS calls ``update_blocks`` makes, in memory and instant.

    Versions are per-path counters; ``expect_version``, ``create_only`` and
    ``guards`` behave as on the space actor, so admission tests do not depend
    on the host's fsync speed.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._docs: dict[tuple[str, str], tuple[str, str]] = {}
        self._spaces = 0

    def create_space(self, name: str) -> Any:
        from types import SimpleNamespace

        with self._lock:
            self._spaces += 1
            return SimpleNamespace(space_id=f"memory-{self._spaces}")

    def mkdir(self, space: str, path: str) -> None:
        return None

    def _get(self, space: str, path: str) -> tuple[str, str]:
        found = self._docs.get((space, path))
        if found is None:
            raise OrgFsError("unknown-doc", {"path": path})
        return found

    def read_text(self, space: str, path: str) -> tuple[str, str]:
        with self._lock:
            return self._get(space, path)

    def read_text_snapshot(self, space: str, path: str) -> Any:
        from types import SimpleNamespace

        content, version = self.read_text(space, path)
        return SimpleNamespace(content=content, version=version)

    def write_text(self, space: str, path: str, content: str, *, expect_version=None,
                   create_only: bool = False, guards=(), **_options: Any) -> Any:
        from types import SimpleNamespace

        with self._lock:
            current = self._docs.get((space, path))
            if create_only and current is not None:
                raise OrgFsError("stale-write", {"path": path})
            if expect_version is not None and (current is None or current[1] != expect_version):
                raise OrgFsError("stale-write", {"path": path})
            for guarded, version in guards:
                found = self._docs.get((space, guarded))
                if (found[1] if found else None) != version:
                    raise OrgFsError("stale-write", {"reason": "guard"})
            version = str(int(current[1]) + 1 if current else 1)
            self._docs[(space, path)] = (content, version)
            return SimpleNamespace(version=version)


def remote_remove(daemon: Any, group_id: str, name: str) -> None:
    """Remove *name* from a root the way an applied remote update does.

    The removal entry goes straight into the root document of the write
    space through the inner store, taking no conversation lock, so it can
    land between a child's membership check and its commit.
    """
    import json

    from mobe.core.app.application.messaging.inbox_surface.groups import requests
    from mobe.core.domain.messaging.conversations.groups import EVENT_MEMBER_REMOVED, GroupEntry, SystemEvent

    placement = daemon.app._conversation_placement
    space = placement.write_space(placement.authority())
    path = f"conversations/{group_id}.blocks"
    inner = daemon.fs.inner
    content, version = inner.read_text(space, path)
    values = json.loads(content)
    entries = tuple(row for row in map(GroupEntry.from_line, values.values()) if row is not None)
    target = daemon.agent_id(name)
    entry = requests._system(
        requests._writer(daemon.app), group_id, f"remote-remove-{target}", OWNER_PRINCIPAL,
        requests._stamp(entries), SystemEvent(EVENT_MEMBER_REMOVED, target),
    )
    values[entry.entry_id] = entry.to_line().rstrip()
    inner.write_text(space, path, json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                     blocks=True, expect_version=version)


def remote_touch(daemon: Any, group_id: str, key: str) -> None:
    """Write a plain key into a root the way an applied remote update does."""
    import json

    placement = daemon.app._conversation_placement
    space = placement.write_space(placement.authority())
    path = f"conversations/{group_id}.blocks"
    inner = daemon.fs.inner
    content, version = inner.read_text(space, path)
    values = {**json.loads(content), key: "remote"}
    inner.write_text(space, path, json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                     blocks=True, expect_version=version)
