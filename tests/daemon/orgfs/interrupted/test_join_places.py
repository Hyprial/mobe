# #2588 with #2144: what a question cut by this node's own session replacement
# leaves of a device's place in a join.  Most cases drive ``HolderRounds`` alone
# with a simulated clock and a fixed pause; a cut is reported to it the way the
# join reports it, by the error of ``join_interrupted``.
"""A cut question is no answer: the device keeps its place."""

from __future__ import annotations

from collections.abc import Callable
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network import service as org_network
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders

from .support import LIVELINESS, SYNC

PAUSE = 0.1


def _frozen_clock(monkeypatch: pytest.MonkeyPatch) -> tuple[list[float], Callable[[float], bool]]:
    now = [0.0]
    monkeypatch.setattr(holders, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(holders, "random", SimpleNamespace(uniform=lambda _low, _high: PAUSE))

    def pause(seconds: float) -> bool:
        now[0] += seconds
        return False

    return now, pause


def _not_ready() -> OrgFsError:
    return OrgFsError("unavailable", {"reason": holders.NOT_READY_REASON})


def _busy() -> OrgFsError:
    return OrgFsError("unavailable", {"reason": "busy"})


def _silent() -> OrgFsError:
    return OrgFsError("no-holder-online")


def _cut() -> OrgFsError:
    return holders.join_interrupted("space", "the query was cut")


def _listing(*names: str) -> Callable[[float], tuple[str, ...]]:
    return lambda _seconds: names


def test_g1_a_not_ready_device_whose_question_is_cut_is_first_in_the_next_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, pause = _frozen_clock(monkeypatch)
    names = ["node-c", "node-b"]
    asking = holders.HolderRounds(names, pause, candidates=_listing(*names))
    asked: list[str] = []
    for name, until in asking:
        asked.append(name)
        if name == "node-c":
            now[0] = until
            asking.failed(name, _silent())
        elif asked.count("node-b") == 3:
            break
        else:
            asking.failed(name, _not_ready() if asked.count("node-b") == 1 else _cut())
    assert asked == ["node-c", "node-b", "node-b", "node-c", "node-b"]


@pytest.mark.parametrize("first", [_not_ready, _busy], ids=["c-not-ready", "d-busy"])
def test_a_device_is_asked_again_after_a_cut_until_it_serves(
    monkeypatch: pytest.MonkeyPatch, first: Callable[[], OrgFsError],
) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b"], pause, candidates=_listing("node-b"))
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        if len(asked) == 3:
            break
        asking.failed(name, first() if len(asked) == 1 else _cut())
    assert asked == ["node-b"] * 3


def test_g2_a_round_of_cut_questions_does_not_double_the_short_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    given: list[float] = []
    asked: list[str] = []
    for name, until in asking:
        asked.append(name)
        if name == "node-c":
            given.append(until - now[0])
            if len(given) == 3:
                break
            now[0] = until
            asking.failed(name, _silent() if len(given) == 1 else _cut())
        else:
            asking.failed(name, _not_ready() if len(asked) == 1 else _cut())
    assert given[1:] == pytest.approx([holders.OTHER_HOLDER_TIMEOUT_SECONDS] * 2)


def test_g2_a_cut_at_the_callers_deadline_asks_the_same_device_again(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    waiting: list[float] = [5.0]
    asking = holders.HolderRounds(["node-b"], pause, lambda: waiting[0])
    asked: list[str] = []
    for name, until in asking:
        asked.append(name)
        if len(asked) == 3:
            break
        now[0], waiting[0] = until, 50.0
        asking.failed(name, _cut())
    assert asked == ["node-b", "node-b"]


def test_a_cut_at_the_deadline_of_the_last_caller_ends_unwaited(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b"], pause, lambda: 5.0)
    asked: list[str] = []
    for name, until in asking:
        asked.append(name)
        now[0] = until
        asking.failed(name, _cut())
    assert asked == ["node-b"] and asking.unwaited


@pytest.mark.parametrize(
    ("later", "expected"), [(50.0, ["node-b", "node-b"]), (5.0, ["node-b"])], ids=["a-later-caller", "nobody-later"]
)
def test_a_cut_half_a_second_before_the_deadline_is_repeated_only_for_a_later_caller(
    monkeypatch: pytest.MonkeyPatch, later: float, expected: list[str],
) -> None:
    now, pause = _frozen_clock(monkeypatch)
    waiting: list[float] = [5.0]
    log: list[str] = []

    def paused(seconds: float) -> bool:
        log.append("pause")
        return pause(seconds)

    asking = holders.HolderRounds(["node-b"], paused, lambda: waiting[0])
    for name, until in asking:
        log.append(name)
        if len(log) == 3:
            break
        now[0], waiting[0] = until - 0.5, later
        asking.failed(name, _cut())
    assert log == expected and not asking.unwaited


def test_a_refusal_before_a_cut_at_the_first_callers_deadline_does_not_end_the_later_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, pause = _frozen_clock(monkeypatch)
    waiting: list[float] = [5.0]
    asking = holders.HolderRounds(["node-a", "node-b"], pause, lambda: waiting[0])
    asked: list[str] = []
    for name, until in asking:
        asked.append(name)
        if name == "node-a":
            asking.failed(name, OrgFsError("not-a-member", {"reason": "supplier-not-member"}))
        elif len(asked) == 2:
            now[0], waiting[0] = until, 50.0
            asking.failed(name, _cut())
    assert asked == ["node-a", "node-b", "node-b"]


def test_a_not_ready_device_asked_again_at_once_after_a_cut_has_one_turn_in_the_next_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, pause = _frozen_clock(monkeypatch)
    waiting: list[float] = [5.0]
    log: list[str] = []

    def paused(seconds: float) -> bool:
        log.append("pause")
        return pause(seconds)

    asking = holders.HolderRounds(["node-b"], paused, lambda: waiting[0], _listing("node-b"))
    for name, until in asking:
        log.append(name)
        if log.count(name) == 5:
            break
        if log.count(name) == 2:
            now[0], waiting[0] = until, 50.0
            asking.failed(name, _cut())
        else:
            asking.failed(name, _not_ready())
    assert log == ["node-b", "pause", "node-b", "node-b", "pause", "node-b", "pause", "node-b"]


def test_a_cut_list_adds_to_the_previous_one(monkeypatch: pytest.MonkeyPatch) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(
        ["node-b", "node-c"], pause, candidates=lambda _seconds: holders.CutList(["node-d"])
    )
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        if len(asked) == 5:
            break
        asking.failed(name, _not_ready() if name == "node-b" else _silent())
    assert asked == ["node-b", "node-c", "node-b", "node-d", "node-c"]


def test_g2_and_g3_cuts_to_the_end_are_paced_by_the_pause_and_end_with_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every question gives up at once, long before its time: only the pause moves the clock."""

    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b"], pause, candidates=_listing("node-b"))
    asked = 0
    for name, _until in asking:
        asked += 1
        assert asked < 1000, "no pause between the rounds"
        asking.failed(name, _not_ready() if asked == 1 else _cut())
    assert asked == pytest.approx(holders.JOIN_ROUND_TIMEOUT_SECONDS / PAUSE, abs=2)
    assert now[0] <= holders.JOIN_ROUND_TIMEOUT_SECONDS


def test_g3_a_device_that_never_answered_is_not_asked_again_in_the_join(monkeypatch: pytest.MonkeyPatch) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        if len(asked) == 6:
            break
        asking.failed(name, _cut())
    assert asked == ["node-b", "node-c"]


@pytest.mark.parametrize("out_of_time", [False, True], ids=["cut-at-once", "g2-cut-at-the-end-of-its-time"])
def test_a_device_whose_last_answer_was_no_answer_of_a_holder_gets_no_place_from_a_cut(
    monkeypatch: pytest.MonkeyPatch, out_of_time: bool,
) -> None:
    now, pause = _frozen_clock(monkeypatch)
    names = ["node-b", "node-c"]
    asking = holders.HolderRounds(names, pause, candidates=_listing(*names))
    seen = {name: 0 for name in names}
    answers = {"node-b": [_not_ready, _silent, _cut], "node-c": [_not_ready, _not_ready, _silent]}
    for name, until in asking:
        seen[name] += 1
        if seen[name] > 3:
            break
        answer = answers[name][seen[name] - 1]
        if out_of_time and answer is _cut:
            now[0] = until
        asking.failed(name, answer())
    assert seen == {"node-b": 3, "node-c": 3}


def test_a_a_silent_search_given_little_time_was_not_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(holders, "time", SimpleNamespace(monotonic=iter((0.0, 0.195)).__next__))
    given: list[float] = []

    def silent(_key: str, *, timeout: float) -> list[Any]:
        given.append(timeout)
        raise TimeoutError

    session: Any = SimpleNamespace(get_liveliness=silent)
    assert holders.transport_holder_candidates(session, "node-a", lambda _node: True, 0.2) == ((), False)
    assert given == [0.2]


def test_b_a_cut_later_search_says_that_its_list_may_miss_devices(holder: Any, asker: Any) -> None:
    space = holder.space("task", "user:bob")
    node = asker("node-b")
    assert node.cut(LIVELINESS, lambda: node.runtime._join_candidates(space)) == ["node-b"]  # noqa: SLF001
    later = node.cut(LIVELINESS, lambda: node.runtime._join_candidates(space, 5.0))  # noqa: SLF001
    assert isinstance(later, holders.CutList) and later == ["node-b"]


def test_g3_a_join_whose_question_stays_cut_says_so_and_asks_once(
    holder: Any, asker: Any, no_time_to_ask_again: None,
) -> None:
    space = holder.space("task", "user:bob")
    node = asker("node-b")
    refused = node.cut(SYNC, lambda: node.runtime.join(space))
    assert isinstance(refused, OrgFsError), refused
    assert (refused.code, refused.details.get("reason")) == ("unavailable", holders.SYNC_INTERRUPTED)
    assert node.wire.holders_asked() == ["node-b"]


@pytest.mark.parametrize("earlier", [None, holders.NOT_READY_REASON], ids=["only-cuts", "not-ready-before"])
def test_g3_the_join_of_an_organization_ends_with_the_reason_it_heard(earlier: str | None) -> None:
    calls: list[str] = []

    def join(space_id: str, **_options: Any) -> None:
        calls.append(space_id)
        if earlier is not None and len(calls) == 1:
            raise OrgFsError("unavailable", {"reason": earlier})
        raise holders.join_interrupted(space_id, "the query was cut")

    service: Any = object.__new__(org_network.OrgNetworkService)
    service._fs = SimpleNamespace(join=join)  # noqa: SLF001 - what the retry loop reads
    service._sleep, service._join_budget, service._join_timeout_seconds = time.sleep, None, 1.2  # noqa: SLF001
    with pytest.raises(OrgFsError) as ended:
        service._join_with_retry("space")  # noqa: SLF001 - the org join's retry loop
    assert len(calls) > 1
    assert (ended.value.code, ended.value.details.get("reason")) == ("unavailable", earlier or holders.SYNC_INTERRUPTED)
