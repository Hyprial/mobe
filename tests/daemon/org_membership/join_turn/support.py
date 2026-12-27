"""A real invitee node whose join can be held where it waits for its seat."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import threading
from typing import Any

from mobe.core.domain.cells.kinds.org.cell_actor import ensure_org_cell_actors
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError, OrgNetworkService
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from tests.daemon.org_membership.invites.test_join_late_bodies import (
    INVITEE,
    ORG,
    InviteeNode,
    OwnerOrg,
    _service,
)

HOLD_LIMIT_SECONDS = 20.0


class HeldJoin:
    """An invitee without a seat: its join pauses until ``release`` is set.

    Every service is new, as in the daemon. ``in_turn`` records for each pause
    whether it ran on the thread that was executing the org actor's turn.
    """

    def __init__(self, root: Path, owner: OwnerOrg, **node: Any) -> None:
        self.owner = owner
        self.node = InviteeNode(root, owner, **node)
        self.waiting = threading.Event()
        self.release = threading.Event()
        self.in_turn: list[bool] = []
        self.services: list[OrgNetworkService] = []
        self.prepare: Callable[[OrgNetworkService], None] = lambda _service: None
        self.actors = ensure_org_cell_actors(self.node.app, service_factory=self.new_service)

    def new_service(self) -> OrgNetworkService:
        service = _service(
            self.node.runtime, self.node.home, self.node.membership, sleep=self.pause
        )
        self.prepare(service)
        self.services.append(service)
        return service

    def pause(self, _seconds: float) -> None:
        running = self.actors.for_org(ORG)._running_thread_id
        self.in_turn.append(running == threading.get_ident())
        self.hold()

    def hold(self) -> None:
        self.waiting.set()
        assert self.release.wait(HOLD_LIMIT_SECONDS), "the test never released the join"

    def join(self, link: str | None = None) -> dict[str, Any]:
        with self.actors.use_org(ORG) as actor:
            return actor.org_join(link or self.owner.link)

    def seat(self) -> None:
        user = f"user:{INVITEE}"
        self.owner.runtime.facade.invite(self.owner.directory_id, user, "rw")
        self.owner.runtime.facade.invite(self.owner.acl_id, user, "ro")

    def joined_spaces(self) -> set[str]:
        return {space.space_id for space in self.node.runtime.facade.spaces()}

    def redeems(self) -> int:
        return [op for op, _params in self.node.membership.calls].count("invite-redeem")

    @contextmanager
    def held(self) -> Iterator[tuple[Future, ThreadPoolExecutor]]:
        """Run a join up to its pause; leaving the block lets it go on."""
        with ThreadPoolExecutor(max_workers=6) as pool:
            running = pool.submit(self.join)
            try:
                assert self.waiting.wait(HOLD_LIMIT_SECONDS), running
                yield running, pool
            finally:
                self.release.set()

    def close(self) -> None:
        self.release.set()
        self.node.close()


class WatchedLock:
    """A join lock that tells when it is taken and when a caller has to wait for it."""

    def __init__(self, lock: threading.Lock) -> None:
        self._lock = lock
        self.taken = threading.Event()
        self.awaited = threading.Event()

    def acquire(self, *, timeout: float) -> bool:
        if not self._lock.acquire(blocking=False):
            self.awaited.set()
            if not self._lock.acquire(timeout=timeout):
                return False
        self.taken.set()
        return True

    def release(self) -> None:
        self._lock.release()


def watch_join_lock(actor: Any) -> WatchedLock:
    actor._membership_lock = WatchedLock(actor._membership_lock)
    return actor._membership_lock


def answer(call: Callable[[], Any]) -> str:
    """``ok`` or the code of the refusal."""
    try:
        call()
    except (OrgFsError, OrgNetworkError) as error:
        return error.code
    return "ok"
