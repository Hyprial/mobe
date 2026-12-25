# #2588: ``HolderRounds`` alone, with a simulated clock and a fixed pause.  A
# holder that "stays silent" uses up the time its question was given.
"""Which devices a join asks again, and for how long."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders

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


def _no_holder() -> OrgFsError:
    return OrgFsError("no-holder-online")


def _listing(*names: str) -> Callable[[float], tuple[str, ...]]:
    return lambda _seconds: names


def test_a_silent_device_asked_again_does_not_use_up_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    given: dict[str, list[float]] = {"node-b": [], "node-c": []}
    for name, until in asking:
        given[name].append(until - now[0])
        if name == "node-c":
            now[0] = until
            asking.failed(name, _no_holder())
        else:
            asking.failed(name, _not_ready())
    assert given["node-c"][0] == holders.JOIN_ROUND_TIMEOUT_SECONDS
    assert given["node-c"][1:3] == pytest.approx([holders.OTHER_HOLDER_TIMEOUT_SECONDS * step for step in (1, 2)])
    assert len(given["node-b"]) == 4


def test_several_silent_devices_leave_the_not_ready_one_its_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    names = ["node-b", "node-c", "node-d", "node-e"]
    asking = holders.HolderRounds(names, pause, candidates=_listing(*names))
    given: dict[str, list[float]] = {name: [] for name in names}
    for name, until in asking:
        given[name].append(until - now[0])
        if name == "node-b":
            asking.failed(name, _not_ready())
        else:
            now[0] = until
            asking.failed(name, _no_holder())
    assert len(given["node-b"]) == 3
    assert given["node-c"][1] == pytest.approx(holders.OTHER_HOLDER_TIMEOUT_SECONDS)


@pytest.mark.parametrize(("callers", "end"), [(float("inf"), 40.0), (34.0, 34.0)])
def test_asking_silent_devices_again_ends_with_the_limit_or_the_callers(
    monkeypatch: pytest.MonkeyPatch, callers: float, end: float,
) -> None:
    now, pause = _frozen_clock(monkeypatch)
    names = ["node-b", "node-c", "node-d", "node-e"]
    asking = holders.HolderRounds(names, pause, lambda: callers, _listing(*names))
    asked: list[tuple[str, float]] = []
    for name, until in asking:
        asked.append((name, until))
        if name == "node-b":
            asking.failed(name, _not_ready())
        else:
            now[0] = until
            asking.failed(name, _no_holder())
    assert [name for name, _until in asked].count("node-b") >= 2
    assert max(until for _name, until in asked) <= end and now[0] <= end


def test_a_slow_reply_gets_in_during_the_second_round(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    given: list[float] = []
    for name, until in asking:
        if name == "node-b":
            asking.failed(name, _not_ready())
            continue
        given.append(until - now[0])
        if len(given) == 1:
            asking.failed(name, _no_holder())
        elif given[-1] < 3.0:
            now[0] = until
            asking.failed(name, _no_holder())
        else:
            break
    assert given[1:] == pytest.approx([2.0, 4.0])


def test_nothing_is_read_after_the_last_caller_left_during_the_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    waiting: list[float | None] = [100.0]
    reads: list[float] = []

    def leave(seconds: float) -> bool:
        waiting[0] = None
        return pause(seconds)

    def candidates(seconds: float = 99.0) -> tuple[str, ...]:
        reads.append(seconds)
        return ("node-b",)

    asking = holders.HolderRounds(["node-b"], leave, lambda: waiting[0], candidates)
    for name, _until in asking:
        asking.failed(name, _not_ready())
    assert reads == [] and asking.unwaited


def test_a_read_gets_no_more_than_the_time_left(monkeypatch: pytest.MonkeyPatch) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    reads: list[float] = []

    def candidates(seconds: float = 99.0) -> tuple[str, ...]:
        reads.append(seconds)
        return ("node-b",)

    asking = holders.HolderRounds(["node-b"], pause, lambda: 0.5, candidates)
    for name, _until in asking:
        asking.failed(name, _not_ready())
        if reads:
            break
    assert reads == pytest.approx([0.5 - PAUSE])


def test_a_new_silent_device_does_not_take_the_next_question(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b"], pause, candidates=_listing("node-b", "node-c"))
    asked: list[str] = []
    for name, until in asking:
        asked.append(name)
        if name == "node-c":
            now[0] = until
            asking.failed(name, _no_holder())
        elif asked.count("node-b") == 3:
            break
        else:
            asking.failed(name, _not_ready())
    assert asked == ["node-b", "node-b", "node-c", "node-b"]


@pytest.mark.parametrize(
    ("node_c", "later"),
    [(_busy, ["node-b"]), (_not_ready, ["node-b", "node-c"])],
    ids=["only-busy-stops-at-once", "not-ready-finishes-the-round"],
)
def test_a_refusal_for_good_ends_a_later_round_by_its_kind(
    monkeypatch: pytest.MonkeyPatch, node_c: Callable[[], OrgFsError], later: list[str],
) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        if name == "node-c":
            asking.failed(name, node_c())
        elif len(asked) == 1:
            asking.failed(name, _busy())
        else:
            asking.failed(name, OrgFsError("not-a-member", {"reason": "supplier-not-member"}))
    assert asked == ["node-b", "node-c", *later]


def test_a_silent_not_ready_device_does_not_take_the_turn_of_another(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    asked: list[str] = []
    for name, until in asking:
        asked.append(name)
        if len(asked) <= 2:
            asking.failed(name, _not_ready())
        elif name == "node-b":
            now[0] = until
            asking.failed(name, _no_holder())
        else:
            break
    assert asked == ["node-b", "node-c", "node-b", "node-c"]


def test_a_not_ready_device_cut_at_the_short_limit_is_asked_with_a_longer_one(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    given: list[float] = []
    for name, until in asking:
        if name == "node-c":
            now[0] = until
            asking.failed(name, _no_holder())
            continue
        given.append(until - now[0])
        if len(given) == 1:
            asking.failed(name, _not_ready())
        elif given[-1] < 3.0:
            now[0] = until
            asking.failed(name, _no_holder())
        else:
            break
    assert given[1:] == pytest.approx([2.0, 4.0])


def test_a_single_not_ready_device_gets_all_the_time_left(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b"], pause, candidates=_listing("node-b"))
    given: list[float] = []
    for name, until in asking:
        given.append(until - now[0])
        if len(given) == 2:
            break
        asking.failed(name, _not_ready())
    assert given[1] == pytest.approx(holders.JOIN_ROUND_TIMEOUT_SECONDS - PAUSE)


@pytest.mark.parametrize(("callers", "end"), [(float("inf"), 20.0), (14.0, 14.0)])
def test_a_not_ready_device_that_turns_silent_does_not_prolong_the_asking(
    monkeypatch: pytest.MonkeyPatch, callers: float, end: float,
) -> None:
    now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, lambda: callers, _listing("node-b", "node-c"))
    asked: list[tuple[str, float]] = []
    for name, until in asking:
        asked.append((name, until))
        if len(asked) == 1:
            asking.failed(name, _not_ready())
        else:
            now[0] = until
            asking.failed(name, _no_holder())
    assert [name for name, _until in asked].count("node-b") >= 2
    assert max(until for _name, until in asked) <= end and now[0] <= end


def test_a_quick_answer_without_the_space_ends_the_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b", "node-c"))
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        asking.failed(name, _not_ready() if len(asked) == 1 else _no_holder())
    assert asked == ["node-b", "node-c", "node-b", "node-c"]


def test_rounds_with_one_device_do_not_lengthen_the_short_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    now, pause = _frozen_clock(monkeypatch)
    reads: list[float] = []

    def candidates(seconds: float) -> tuple[str, ...]:
        reads.append(seconds)
        return ("node-b",) if len(reads) <= 3 else ("node-b", "node-c", "node-d")

    asking = holders.HolderRounds(["node-b"], pause, candidates=candidates)
    given: dict[str, float] = {}
    for name, until in asking:
        given[name] = until - now[0]
        if name == "node-d":
            break
        if name == "node-c":
            now[0] = until
            asking.failed(name, _no_holder())
        else:
            asking.failed(name, _not_ready())
    assert len(reads) == 4
    assert given["node-c"] == pytest.approx(holders.OTHER_HOLDER_TIMEOUT_SECONDS)
    assert "node-d" in given


def _unreadable(_seconds: float) -> tuple[str, ...]:
    raise OSError("unreadable")


@pytest.mark.parametrize("candidates", [_listing(), _unreadable])
def test_an_empty_or_unreadable_candidate_list_keeps_the_previous_one(
    monkeypatch: pytest.MonkeyPatch, candidates: Callable[[float], tuple[str, ...]],
) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b"], pause, candidates=candidates)
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        if len(asked) == 3:
            break
        asking.failed(name, _not_ready())
    assert asked == ["node-b"] * 3


def test_a_silent_device_that_is_no_longer_a_candidate_is_not_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    asking = holders.HolderRounds(["node-b", "node-c"], pause, candidates=_listing("node-b"))
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        if len(asked) == 4:
            break
        asking.failed(name, _not_ready() if name == "node-b" else _no_holder())
    assert asked == ["node-b", "node-c", "node-b", "node-b"]


def test_with_only_busy_holders_the_candidates_are_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    _now, pause = _frozen_clock(monkeypatch)
    reads: list[bool] = []

    def candidates(_seconds: float) -> tuple[str, ...]:
        reads.append(True)
        return ("node-b", "node-c")

    asking = holders.HolderRounds(["node-b"], pause, candidates=candidates)
    asked: list[str] = []
    for name, _until in asking:
        asked.append(name)
        asking.failed(name, _busy())
    assert set(asked) == {"node-b"} and len(asked) > 1 and reads == []
