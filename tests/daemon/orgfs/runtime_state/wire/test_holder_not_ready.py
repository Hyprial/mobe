"""A join while its only holder cannot serve the space yet (#2588).

Real runtimes over the fake network: the holder's ``unavailable`` is its own
answer.  The owner's resident sync is held back, as when a join arrives right
after create; the recorded replies show that the answer really was given.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from threading import Barrier, Event, Thread
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network import service as org_network
from mobe.core.domain.cells.kinds.org.network.tailnet import budget as budgets
from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders

from ..support import Peers

WAIT_SECONDS = 10.0
MEMBER = "user:member"


def _watch(peer: Any, monkeypatch: pytest.MonkeyPatch, seen: Callable[[str, list[Any]], None]) -> None:
    session = peer.runtime._session  # noqa: SLF001
    original = session.query

    def query(key: str, payload: bytes, **options: Any) -> Any:
        replies = original(key, payload, **options)
        if "/sync/" in key:
            seen(key, replies)
        return replies

    monkeypatch.setattr(session, "query", query)


def _not_ready(replies: list[Any]) -> bool:
    return any(b'"code":"unavailable"' in reply.payload for reply in replies)


@pytest.fixture
def opening(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """A space whose owner has not opened its sync until ``release`` is set."""

    owner = peers.add("node-owner", "user:owner")
    member = peers.add("node-member", MEMBER)
    release = Event()
    build = owner.runtime._create_mesh_sync  # noqa: SLF001

    def held(space_id: str) -> Any:
        release.wait(WAIT_SECONDS)
        return build(space_id)

    monkeypatch.setattr(owner.runtime, "_create_mesh_sync", held)
    space_id = owner.fs.create_space("team").space_id
    owner.fs.invite(space_id, MEMBER, "rw")
    answered: list[bool] = []
    try:
        yield SimpleNamespace(owner=owner, member=member, space_id=space_id, release=release, answered=answered)
    finally:
        release.set()


def _joined(opening: SimpleNamespace) -> bool:
    return opening.space_id in {info.space_id for info in opening.member.fs.spaces()}


def test_a_join_right_after_create_waits_for_the_owner(opening: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    def seen(_key: str, replies: list[Any]) -> None:
        opening.answered.append(_not_ready(replies))
        if opening.answered[-1]:
            opening.release.set()

    _watch(opening.member, monkeypatch, seen)

    assert opening.member.fs.join(opening.space_id).space_id == opening.space_id
    assert any(opening.answered), "the owner never answered unavailable, so nothing was tested"


def test_two_devices_that_join_while_the_holder_is_offline_both_end(peers: Peers, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(holders, "JOIN_ROUND_TIMEOUT_SECONDS", 0.5)
    owner = peers.add("node-owner", "user:owner")
    members = [peers.add("node-b", "user:b"), peers.add("node-c", "user:c")]
    space_id = owner.fs.create_space("team").space_id
    for member in members:
        owner.fs.invite(space_id, member.author, "rw")
    peers.disconnect(owner)
    both_joining = Barrier(len(members))
    for member in members:
        first = Event()
        session = member.runtime._session  # noqa: SLF001
        original = session.query

        def query(key: str, payload: bytes, *, _original: Any = original, _first: Event = first, **options: Any) -> Any:
            if "/sync/" in key and not _first.is_set():
                _first.set()
                both_joining.wait(WAIT_SECONDS)
            return _original(key, payload, **options)

        monkeypatch.setattr(session, "query", query)
    errors: list[OrgFsError] = []

    def join(member: Any) -> None:
        with pytest.raises(OrgFsError) as refused:
            member.runtime.join(space_id)
        errors.append(refused.value)

    started = time.monotonic()
    threads = [Thread(target=join, args=(member,), daemon=True) for member in members]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT_SECONDS)

    assert [(error.code, error.details["reason"]) for error in errors] == [("unavailable", "holder-not-ready")] * 2
    assert time.monotonic() - started < WAIT_SECONDS


def _org_service(opening: SimpleNamespace, *, seconds: float, sleep: Callable[[float], None],
                 budget: JoinBudget | None) -> tuple[Any, list[float | None]]:
    attempts: list[float | None] = []

    def join(space: str, *, timeout: float | None = None) -> Any:
        attempts.append(timeout)
        return opening.member.runtime.join(space, timeout=timeout)

    service = object.__new__(org_network.OrgNetworkService)
    service._fs = SimpleNamespace(join=join)
    service._sleep = sleep
    service._join_budget = budget
    service._join_timeout_seconds = seconds
    return service, attempts


def test_an_org_join_repeats_a_holder_that_was_not_ready_in_time(
    opening: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(holders, "JOIN_ROUND_TIMEOUT_SECONDS", 0.3)
    budget = JoinBudget()

    def sleep(_seconds: float) -> None:
        opening.release.set()
        assert opening.owner.runtime._mesh(opening.space_id) is not None  # noqa: SLF001 - the owner is ready

    service, attempts = _org_service(opening, seconds=30.0, sleep=sleep, budget=budget)

    service._join_with_retry(opening.space_id, await_reconciliation=True)

    assert len(attempts) == 2
    assert _joined(opening)
    assert budget.seat_deadline is None


@pytest.mark.parametrize("limit", ["space-limit", "join-budget", "outside-join"])
def test_an_org_join_names_a_holder_that_never_got_ready(
    opening: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, limit: str,
) -> None:
    monkeypatch.setattr(holders, "JOIN_ROUND_TIMEOUT_SECONDS", 0.5)
    budget = None if limit == "outside-join" else JoinBudget()
    seconds = 1.3
    if budget is not None and limit == "join-budget":
        budget.deadline = budget.clock() + 1.3
        seconds = 30.0
    service, attempts = _org_service(opening, seconds=seconds, sleep=time.sleep, budget=budget)

    started = time.monotonic()
    with pytest.raises(OrgFsError) as refused:
        service._join_with_retry(opening.space_id, await_reconciliation=True)

    assert (refused.value.code, refused.value.details["reason"]) == ("unavailable", "holder-not-ready")
    assert len(attempts) >= 2
    assert time.monotonic() - started < WAIT_SECONDS / 2
    assert not _joined(opening)
    assert budget is None or budget.seat_deadline is None


@pytest.mark.parametrize(("reason", "budgeted"), [
    ("not-invited", True), ("roster-unavailable", True), ("roster-unavailable", False),
])
def test_a_later_not_ready_answer_does_not_replace_a_more_exact_reason(
    monkeypatch: pytest.MonkeyPatch, reason: str, budgeted: bool,
) -> None:
    monkeypatch.setattr(budgets, "SEAT_WAIT_SECONDS", 1.2)
    attempts: list[str] = []

    def join(_space: str, *, timeout: float | None = None) -> Any:
        attempts.append(reason if not attempts else "holder-not-ready")
        code = "not-a-member" if len(attempts) == 1 else "unavailable"
        raise OrgFsError(code, {"reason": attempts[-1]})

    service = object.__new__(org_network.OrgNetworkService)
    service._fs = SimpleNamespace(join=join)
    service._sleep = time.sleep
    service._join_budget = JoinBudget() if budgeted else None
    service._join_timeout_seconds = 1.2

    with pytest.raises(OrgFsError) as refused:
        service._join_with_retry("space", await_reconciliation=True)

    assert (refused.value.code, refused.value.details["reason"]) == ("not-a-member", reason)
    assert len(attempts) >= 2


def test_a_device_removed_from_the_roster_while_the_join_waits_is_not_accepted(
    opening: SimpleNamespace, peers: Peers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def seen(_key: str, replies: list[Any]) -> None:
        if _not_ready(replies):
            peers.device_owners.pop(opening.owner.node_id, None)
            opening.release.set()

    _watch(opening.member, monkeypatch, seen)

    with pytest.raises(OrgFsError) as refused:
        opening.member.fs.join(opening.space_id)

    assert (refused.value.code, refused.value.details["reason"]) == ("not-a-member", "supplier-not-member")
    assert opening.release.is_set()
    assert not _joined(opening)
