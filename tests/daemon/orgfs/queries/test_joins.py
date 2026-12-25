"""A join while its holder is busy or not ready, and what other devices answer (#1833, O2a; #2588)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
import json
from pathlib import Path
import random
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network import service as org_network
from mobe.core.domain.cells.kinds.org.network.ipc import _translate
from mobe.core.domain.cells.kinds.org.network.tailnet.budget import JoinBudget
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import (
    SyncFailure,
    SyncRequest,
    decode_reply,
    encode_error,
    encode_request,
)
from mobe.core.edge.api.request_catalog.org import ORG_JOIN_SPEC
from mobe.core.edge.api.request_catalog.registry import BoundMethod, MethodRegistry
from mobe.kernel import DaemonRequestError

from .support import BOB, KEYS, Serving, background

ABSENT = "11111111-1111-4111-8111-111111111111"
JOINERS = 8
ANSWER_SECONDS = 0.1
SLACK_SECONDS = 5.0


class Joining:
    """A joining node whose queries go to ``answers``, one function for each holder."""

    def __init__(self, state_dir: Path, answers: dict[str, Callable[[str, bytes], list[bytes]]]) -> None:
        self.answers = answers
        self.asked: list[tuple[str, float]] = []
        self.serving = Serving(state_dir, holder_candidates=lambda: tuple(answers), supplier_online=lambda _node: True)
        self.serving.node.runtime.author = self.serving.node.runtime.facade.author = BOB
        self.serving.wire.on_query = self._query
        self.serving.bind()
        self.serving.runtime._node_gate_refusal = lambda _space: lambda _node: None  # noqa: SLF001 - trusted holders

    def _query(self, key: str, payload: bytes) -> list[Any]:
        holder = key.rsplit("/", 1)[-1]
        self.asked.append((holder, time.monotonic()))
        return [SimpleNamespace(key=key, payload=body) for body in self.answers[holder](key, payload)]

    def join(self, space: str = ABSENT) -> Any:
        return self.serving.runtime.join(space)

    def refused(self, space: str = ABSENT) -> OrgFsError:
        with pytest.raises(OrgFsError) as error:
            self.join(space)
        return error.value


class Questions(list[tuple[float, float, "float | None"]]):
    """When the join decided on each question, until when it may run, and the limit the join has by then."""

    def assert_one_limit(self, seconds: float, first: int) -> None:
        """One limit ends the join: the question at place ``first`` has it, set ``seconds`` after the answer before it."""

        assert [place for place, (_at, _until, limit) in enumerate(self) if limit is not None][:1] == [first]
        limit = self[first][2]
        assert limit is not None
        assert self[first - 1][0] + seconds <= limit <= self[first][0] + seconds
        assert {own for _at, _until, own in self[first:]} == {limit}
        assert all(until <= limit for _at, until, _own in self[first:])
        assert all(at < limit for at, _until, _own in self), "asked on after the limit"


def refuse(code: str) -> Callable[[str, bytes], list[bytes]]:
    def answer(key: str, payload: bytes) -> list[bytes]:
        request = json.loads(payload)
        return [encode_error(space_id=request["spaceId"], round=request["round"],
                             supplier=key.rsplit("/", 1)[-1], code=code, message=code)]

    return answer


def silent(_key: str, _payload: bytes) -> list[bytes]:
    return []


@pytest.fixture
def joining(tmp_path: Path) -> Iterator[Callable[..., Joining]]:
    made: list[Joining] = []

    def make(answers: dict[str, Callable[[str, bytes], list[bytes]]]) -> Joining:
        made.append(Joining(tmp_path / f"joiner-{len(made)}", answers))
        return made[-1]

    yield make
    for node in made:
        node.serving.close()


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> float:
    monkeypatch.setattr(holders, "JOIN_ROUND_TIMEOUT_SECONDS", 0.5)
    return 0.5


@pytest.fixture
def questions(monkeypatch: pytest.MonkeyPatch) -> Questions:
    """Records the questions; a join that never stops is cut off, so that its test fails."""

    seen, decide = Questions(), holders.HolderRounds._until  # noqa: SLF001 - decides on every question

    def recorded(asking: Any, most: float | None) -> float | None:
        at = time.monotonic()
        until = decide(asking, most)
        if until is not None:
            seen.append((at, until, asking._deadline))  # noqa: SLF001 - the limit itself
        return None if seen and at - seen[0][0] > SLACK_SECONDS else until

    monkeypatch.setattr(holders.HolderRounds, "_until", recorded)
    return seen


def test_eight_devices_that_join_one_new_space_at_once_all_succeed(tmp_path: Path, joining: Any) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        host = dispatcher.runtime._meshes[space].host  # noqa: SLF001 - the only holder takes its time
        read = host.read_vectors

        def slowly(ids: Any) -> Any:
            time.sleep(ANSWER_SECONDS)
            return read(ids)

        host.read_vectors = slowly
        busy: list[bytes] = []

        def ask(key: str, payload: bytes) -> list[bytes]:
            frames = dispatcher.wire.ask(key.replace("/node-b", "/node-a"), payload)
            named = [frame.replace(b'"supplier":"node-a"', b'"supplier":"node-b"') for frame in frames]
            busy.extend(frame for frame in named if b'"code":"busy"' in frame)
            return named

        nodes = [joining({"node-b": ask}) for _ in range(JOINERS)]
        together = threading.Barrier(JOINERS)

        def join(node: Joining) -> Any:
            together.wait(5)
            return node.join(space).space_id

        with background(*[lambda node=node: join(node) for node in nodes]) as joined:
            pass
        assert joined == [space] * JOINERS
        assert busy, "the holder was never busy, so nothing was tested"
    finally:
        dispatcher.close()


def test_the_joiners_do_not_ask_again_in_step(joining: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    random.seed(1833)
    waits: dict[int, list[float]] = {}
    lanes: set[str] = set()
    nodes = [joining({"node-b": refuse("busy")}) for _ in range(JOINERS)]
    for index, node in enumerate(nodes):
        def waited(seconds: float, index: int = index) -> bool:
            waits.setdefault(index, []).append(seconds)
            lanes.add(threading.current_thread().name)
            return len(waits[index]) >= 4

        monkeypatch.setattr(node.serving.runtime, "_closed_event", SimpleNamespace(wait=waited, set=lambda: None, is_set=lambda: False))
        node.refused()
    assert lanes and all("orgfs-directory-lifecycle" in name for name in lanes), lanes
    for turn in range(4):
        pauses = sorted(row[turn] for row in waits.values())
        limit = min(holders.BUSY_WAIT_SECONDS * 2**turn, holders.BUSY_WAIT_LIMIT_SECONDS)
        assert len(set(pauses)) == JOINERS
        assert limit / 4 < pauses[-1] - pauses[0] <= limit
        assert 0 < pauses[0] and pauses[-1] <= limit


def test_a_holder_that_stays_busy_ends_in_an_error_within_the_limit(joining: Any, short: float, questions: Questions) -> None:
    node = joining({"node-b": refuse("busy")})
    started = time.monotonic()
    error = node.refused()
    elapsed = time.monotonic() - started
    assert (error.code, error.details["reason"]) == ("unavailable", "busy")
    assert len(node.asked) > 1
    questions.assert_one_limit(short, first=1)
    assert elapsed < short + SLACK_SECONDS


def test_the_limit_counts_from_the_first_busy_answer(joining: Any, short: float) -> None:
    def slow(_key: str, _payload: bytes) -> list[bytes]:
        time.sleep(2 * short)
        return []

    node = joining({"node-b": slow, "node-c": refuse("busy")})
    assert node.refused().details["reason"] == "busy"
    names = [holder for holder, _at in node.asked]
    assert names.count("node-b") == 1 and names.count("node-c") > 1


def test_a_join_that_nobody_waits_for_stops_asking(joining: Any) -> None:
    node = joining({"node-b": refuse("busy")})
    started = time.monotonic()
    with pytest.raises(OrgFsError) as error:
        node.serving.runtime.join(ABSENT, timeout=0.3)
    assert error.value.details["leg"] == "join-orgfs"
    time.sleep(holders.BUSY_WAIT_LIMIT_SECONDS + 0.5)
    asked = len(node.asked)
    assert 1 < asked and node.asked[-1][1] - started < 0.3 + holders.BUSY_WAIT_LIMIT_SECONDS
    time.sleep(2 * holders.BUSY_WAIT_LIMIT_SECONDS)
    assert len(node.asked) == asked


def test_a_join_goes_on_while_a_second_caller_waits(joining: Any) -> None:
    node = joining({"node-b": refuse("busy")})
    runtime = node.serving.runtime

    def patient() -> OrgFsError:
        with pytest.raises(OrgFsError) as error:
            runtime.join(ABSENT, timeout=3.0)
        return error.value

    started = time.monotonic()
    with background(patient) as ended:
        with pytest.raises(OrgFsError):
            runtime.join(ABSENT, timeout=0.2)
    assert ended[0].details["leg"] == "join-orgfs"
    assert node.asked[-1][1] - started > 1.5


def test_org_join_passes_on_that_the_holder_was_busy(joining: Any, short: float) -> None:
    error = joining({"node-b": refuse("busy")}).refused()
    sent = _translate(error, declared_errors=ORG_JOIN_SPEC.errors)
    assert (sent.code, sent.data["reason"]) == ("unavailable", "busy")


def test_no_holder_is_asked_after_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr(holders, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def pause(seconds: float) -> bool:
        now[0] += seconds
        return False

    asking = holders.HolderRounds(["node-b", "node-c"], pause)
    asked = []
    for holder, timeout in asking:
        asked.append((holder, timeout))
        if len(asked) > 2:
            now[0] = holders.JOIN_ROUND_TIMEOUT_SECONDS
        asking.failed(holder, OrgFsError("unavailable", {"reason": "busy"}))
    assert [holder for holder, _timeout in asked] == ["node-b", "node-c", "node-b"]
    assert all(timeout > 0 for _holder, timeout in asked)


@pytest.mark.parametrize(("code", "expected"), [
    ("not-a-member", "not-a-member"), ("invalid-argument", "invalid-argument"), ("no-holder-online", "no-holder-online"),
])
def test_other_refusals_end_the_join_at_once(joining: Any, code: str, expected: str) -> None:
    node = joining({"node-b": refuse(code)})
    assert node.refused().code == expected
    assert len(node.asked) == 1


@pytest.mark.parametrize("code", ["not-a-member", "invalid-argument"])
def test_a_refusal_for_good_ends_the_join_although_another_holder_is_busy(joining: Any, code: str) -> None:
    for order in (("busy", code), (code, "busy")):
        node = joining({"node-b": refuse(order[0]), "node-c": refuse(order[1])})
        assert node.refused().code == code
        assert len(node.asked) == 2


@pytest.mark.parametrize("other", [silent, refuse("no-holder-online")])
def test_only_the_busy_holder_is_asked_again(joining: Any, short: float, other: Any) -> None:
    node = joining({"node-b": other, "node-c": refuse("busy")})
    error = node.refused()
    assert (error.code, error.details["reason"]) == ("unavailable", "busy")
    names = [holder for holder, _at in node.asked]
    assert names.count("node-b") == 1 and names.count("node-c") > 1


@pytest.mark.parametrize("answer", [refuse("no-holder-online"), silent])
def test_a_device_that_does_not_hold_the_space_counts_as_no_holder(joining: Any, answer: Any) -> None:
    """The org join repeats ``no-holder-online``; such a device was silent before."""

    node = joining({"node-b": answer})
    assert node.refused().code == "no-holder-online"
    assert len(node.asked) == 1


def test_a_holder_that_stays_not_ready_ends_in_an_error_within_the_limit(joining: Any, short: float, questions: Questions) -> None:
    node = joining({"node-b": refuse("unavailable")})
    started = time.monotonic()
    error = node.refused()
    elapsed = time.monotonic() - started
    assert (error.code, error.details["reason"], error.details["supplier"]) == ("unavailable", "holder-not-ready", "node-b")
    assert str(error).endswith("cannot serve the space yet; try again shortly")
    assert len(node.asked) > 1
    questions.assert_one_limit(short, first=1)
    assert elapsed < short + SLACK_SECONDS


@pytest.mark.parametrize(("order", "first"), [(("busy", "unavailable"), 1), (("unavailable", "busy"), 2)])
def test_a_busy_and_a_not_ready_holder_share_one_limit_and_busy_is_reported(
    joining: Any, short: float, questions: Questions, order: tuple[str, str], first: int,
) -> None:
    node = joining({"node-b": refuse(order[0]), "node-c": refuse(order[1])})
    error = node.refused()
    assert (error.code, error.details["reason"]) == ("unavailable", "busy")
    names = [holder for holder, _at in node.asked]
    assert names.count("node-b") > 1 and names.count("node-c") > 1
    questions.assert_one_limit(short, first)


@pytest.mark.parametrize("code", ["not-a-member", "invalid-argument"])
def test_a_refusal_for_good_ends_the_join_although_another_holder_is_not_ready(joining: Any, code: str) -> None:
    for order in (("unavailable", code), (code, "unavailable")):
        node = joining({"node-b": refuse(order[0]), "node-c": refuse(order[1])})
        assert node.refused().code == code
        assert len(node.asked) == 2


def test_org_join_passes_on_that_the_holder_was_not_ready(joining: Any, short: float) -> None:
    error = joining({"node-b": refuse("unavailable")}).refused()
    sent = _translate(error, declared_errors=ORG_JOIN_SPEC.errors)
    assert (sent.code, sent.data["reason"]) == ("unavailable", "holder-not-ready")


def test_closing_ends_the_wait_of_a_join(joining: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(holders, "BUSY_WAIT_SECONDS", 60.0)
    monkeypatch.setattr(holders, "BUSY_WAIT_LIMIT_SECONDS", 60.0)
    monkeypatch.setattr(holders, "JOIN_ROUND_TIMEOUT_SECONDS", 600.0)
    node = joining({"node-b": refuse("busy")})
    with background(node.refused) as refused:
        while not node.asked:
            time.sleep(0.005)
        node.serving.runtime._closed_event.set()  # noqa: SLF001 - what close does first
    assert refused[0].code == "unavailable"


def _serve_as(dispatcher: Serving, name: str) -> Callable[[str, bytes], list[bytes]]:
    """``name`` answers with the pages of the dispatcher, which holds the space."""

    def answer(key: str, payload: bytes) -> list[bytes]:
        frames = dispatcher.wire.ask(key.replace(f"/{name}", "/node-a"), payload)
        return [frame.replace(b'"supplier":"node-a"', f'"supplier":"{name}"'.encode()) for frame in frames]

    return answer


def _in_turn(*answers: Callable[[str, bytes], list[bytes]]) -> Callable[[str, bytes], list[bytes]]:
    calls = iter(answers)
    return lambda key, payload: next(calls)(key, payload)


def _after(event: threading.Event, answer: Callable[[str, bytes], list[bytes]]) -> Callable[[str, bytes], list[bytes]]:
    def held(key: str, payload: bytes) -> list[bytes]:
        assert event.wait(WAIT_SECONDS)
        time.sleep(0.05)
        return answer(key, payload)

    return held


WAIT_SECONDS = 5.0


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(holders, "BUSY_WAIT_SECONDS", 0.01)
    monkeypatch.setattr(holders, "BUSY_WAIT_LIMIT_SECONDS", 0.01)


def _left_alone(tmp_path: Path, answers: dict[str, Callable[[str, bytes], list[bytes]]], space: str,
                left: threading.Event) -> tuple[list[tuple[str, float]], float, list[str]]:
    """One caller joins with a short wait and leaves; then the node is closed and opened again."""

    node = Joining(tmp_path / "joiner", answers)
    try:
        with pytest.raises(OrgFsError) as error:
            node.serving.runtime.join(space, timeout=0.5)
        gone = time.monotonic()
        left.set()
        time.sleep(1.0)
        assert error.value.details["leg"] == "join-orgfs"
        asked = list(node.asked)
    finally:
        node.serving.close()
    again = Serving(tmp_path / "joiner")
    try:
        kept = [info.space_id for info in again.runtime.facade.spaces()]
    finally:
        again.close()
    return asked, gone, kept


def test_no_holder_is_asked_after_the_last_caller_left(tmp_path: Path, quick: None) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        left = threading.Event()
        asked, gone, kept = _left_alone(tmp_path, {
            "node-b": _in_turn(refuse("busy"), _after(left, refuse("busy"))),
            "node-c": _in_turn(refuse("busy"), _serve_as(dispatcher, "node-c")),
        }, space, left)
    finally:
        dispatcher.close()
    assert [holder for holder, _at in asked] == ["node-b", "node-c", "node-b"]
    assert all(at < gone for _holder, at in asked)
    assert space not in kept


def test_an_answer_that_arrives_after_the_caller_left_does_not_keep_the_space(tmp_path: Path) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        left = threading.Event()
        asked, _gone, kept = _left_alone(
            tmp_path, {"node-c": _after(left, _serve_as(dispatcher, "node-c"))}, space, left,
        )
    finally:
        dispatcher.close()
    assert [holder for holder, _at in asked] == ["node-c"]
    assert space not in kept


def test_a_caller_that_waits_still_gets_the_space(tmp_path: Path, joining: Any, quick: None) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        node = joining({
            "node-b": refuse("busy"),
            "node-c": _in_turn(refuse("busy"), _serve_as(dispatcher, "node-c")),
        })
        assert node.serving.runtime.join(space, timeout=5.0).space_id == space
    finally:
        dispatcher.close()


def test_the_busy_limit_also_holds_for_the_rest_of_the_first_round(joining: Any, short: float) -> None:
    def slow(_key: str, _payload: bytes) -> list[bytes]:
        time.sleep(0.6 * short)
        return []

    node = joining({"node-b": refuse("busy"), "node-c": slow, "node-d": slow, "node-e": refuse("busy")})
    node.refused()
    first = node.asked[0][1]
    assert all(at - first < short for _holder, at in node.asked)
    assert "node-e" not in [holder for holder, _at in node.asked]


@pytest.mark.parametrize("code", ["not-a-member", "invalid-argument"])
def test_a_refusal_for_good_in_a_later_round_ends_the_join(joining: Any, quick: None, code: str) -> None:
    node = joining({"node-b": _in_turn(refuse("busy"), refuse(code)), "node-c": refuse("busy")})
    assert node.refused().code == code
    assert [holder for holder, _at in node.asked] == ["node-b", "node-c", "node-b"]


def test_closing_during_a_later_round_asks_nobody_else(joining: Any, quick: None) -> None:
    nodes: list[Joining] = []

    def closing(key: str, payload: bytes) -> list[bytes]:
        nodes[0].serving.runtime._closed_event.set()  # noqa: SLF001 - what close does first
        return refuse("busy")(key, payload)

    nodes.append(joining({"node-b": _in_turn(refuse("busy"), closing), "node-c": refuse("busy")}))
    nodes[0].refused()
    assert [holder for holder, _at in nodes[0].asked] == ["node-b", "node-c", "node-b"]



def _joined(runtime: Any, space: str, timeout: float) -> Any:
    try:
        return runtime.join(space, timeout=timeout).space_id
    except OrgFsError as error:
        return error.code, error.details.get("reason"), error.details.get("leg"), error.message


def _late_callers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timeouts: tuple[float, ...], *,
                  closing: bool = False, expire: bool = False) -> tuple[list[Any], list[str], list[str]]:
    """The only caller leaves before the holder answers; others come while the join is rolled back."""

    dispatcher = Serving(tmp_path / "dispatcher").bind()
    space = dispatcher.space("task", BOB, text="the task")
    left, cleaning, resume = threading.Event(), threading.Event(), threading.Event()
    node = Joining(tmp_path / "joiner", {"node-c": _in_turn(_after(left, _serve_as(dispatcher, "node-c")),
                                                         *[_serve_as(dispatcher, "node-c")] * 4)})
    runtime = node.serving.runtime
    close_temporary = runtime._close_temporary  # noqa: SLF001

    def rolled_back(*args: Any, **kwargs: Any) -> Any:
        if not cleaning.is_set():
            cleaning.set()
            assert resume.wait(WAIT_SECONDS)
        return close_temporary(*args, **kwargs)

    monkeypatch.setattr(runtime, "_close_temporary", rolled_back)
    joins = _join_questions(runtime, monkeypatch)
    late: list[Any] = []
    try:
        first = _joined(runtime, space, 0.45)
        assert first[2] == "join-orgfs", first
        left.set()
        assert cleaning.wait(WAIT_SECONDS)
        callers = [threading.Thread(target=lambda timeout=timeout: late.append(_joined(runtime, space, timeout)))
                   for timeout in timeouts]
        for caller in callers:
            caller.start()
        _until(lambda: _aliases(runtime) == len(timeouts))
        if expire:
            for caller in callers:
                caller.join(WAIT_SECONDS)
        closer = threading.Thread(target=runtime.close) if closing else None
        if closer is not None:
            closer.start()
            _until(lambda: runtime._lifecycle_closing)  # noqa: SLF001
        resume.set()
        for caller in callers:
            caller.join(WAIT_SECONDS)
        if closer is not None:
            closer.join(WAIT_SECONDS)
        else:
            _until(lambda: space not in runtime._join_locks)  # noqa: SLF001
        asked = list(joins)
    finally:
        left.set()
        resume.set()
        node.serving.close()
        dispatcher.close()
    again = Serving(tmp_path / "joiner")
    try:
        kept = [info.space_id for info in again.runtime.facade.spaces()]
    finally:
        again.close()
    return late, asked, [space] if space in kept else []


def _join_questions(runtime: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The holders that joins asked; the pulls of a space after it was joined are not counted."""

    asked: list[str] = []
    new_sync = runtime._new_sync  # noqa: SLF001

    def counted(*args: Any, **kwargs: Any) -> Any:
        sync = new_sync(*args, **kwargs)
        if kwargs.get("node_level") is False:
            sync_from = sync.sync_from

            def asking(holder: str, *more: Any, **options: Any) -> Any:
                asked.append(holder)
                return sync_from(holder, *more, **options)

            sync.sync_from = asking
        return sync

    monkeypatch.setattr(runtime, "_new_sync", counted)
    return asked


def _aliases(runtime: Any) -> int:
    authority = runtime._lifecycle_authority  # noqa: SLF001
    with runtime._lifecycle_lock:  # noqa: SLF001
        return sum(1 for row in authority.aliases.values() for item in row if item in authority.waiters)


def _until(done: Callable[[], bool]) -> None:
    end = time.monotonic() + WAIT_SECONDS
    while not done():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_a_caller_that_comes_while_an_unwanted_join_is_rolled_back_gets_the_space(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    late, asked, kept = _late_callers(tmp_path, monkeypatch, (3.0,))
    assert late == kept and len(kept) == 1
    assert asked == ["node-c", "node-c"]


def test_two_late_callers_give_one_join(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    late, asked, kept = _late_callers(tmp_path, monkeypatch, (3.0, 3.0))
    assert late == kept * 2 and len(kept) == 1
    assert asked == ["node-c", "node-c"]


def test_a_late_caller_during_close_gets_an_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = time.monotonic()
    late, asked, kept = _late_callers(tmp_path, monkeypatch, (WAIT_SECONDS - 1,), closing=True)
    assert len(late) == 1 and late[0][0] == "unavailable" and "closing" in late[0][3], late
    assert late[0][2] is None, "it waited until its own limit"
    assert time.monotonic() - started < WAIT_SECONDS
    assert asked == ["node-c"] and kept == []


def test_a_late_caller_whose_time_is_over_causes_no_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    late, asked, kept = _late_callers(tmp_path, monkeypatch, (0.3,), expire=True)
    assert len(late) == 1 and late[0][2] == "join-orgfs", late
    time.sleep(0.5)
    assert asked == ["node-c"] and kept == []


def test_a_cut_at_the_first_callers_deadline_asks_again_for_the_later_one(
    tmp_path: Path, joining: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        serve = _serve_as(dispatcher, "node-c")
        held, go = threading.Event(), threading.Event()

        node = joining({"node-b": refuse("not-a-member"), "node-c": serve})
        runtime = node.serving.runtime
        query = runtime._session.query  # noqa: SLF001

        def cut_once(key: str, payload: bytes, **options: Any) -> Any:
            if go.is_set() or not key.endswith("/node-c"):
                return query(key, payload, **options)
            held.set()
            assert go.wait(WAIT_SECONDS)
            raise TimeoutError

        monkeypatch.setattr(runtime._session, "query", cut_once, raising=False)  # noqa: SLF001
        try:
            with background(lambda: _joined(runtime, space, 0.45)) as first:
                assert held.wait(WAIT_SECONDS)
                second = threading.Thread(target=lambda: first.append(_joined(runtime, space, 3.0)))
                second.start()
                _until(lambda: _aliases(runtime) == 1)
            go.set()
            second.join(WAIT_SECONDS)
        finally:
            go.set()
    finally:
        dispatcher.close()
    assert first[0][2] == "join-orgfs", first
    assert first[1] == space, first


def test_a_holder_found_while_the_search_is_cut_is_still_asked(
    tmp_path: Path, joining: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        nodes: list[Joining] = []

        def cut(_key: str, *, timeout: float) -> list[Any]:
            raise TimeoutError

        def first_not_ready(key: str, payload: bytes) -> list[bytes]:
            nodes[0].answers["node-b"] = refuse("not-a-member")
            nodes[0].answers["node-c"] = _serve_as(dispatcher, "node-c")
            monkeypatch.setattr(nodes[0].serving.runtime._session, "get_liveliness", cut, raising=False)  # noqa: SLF001
            return refuse("unavailable")(key, payload)

        nodes.append(joining({"node-b": first_not_ready}))
        assert nodes[0].join(space).space_id == space
        assert [name for name, _at in nodes[0].asked][:3] == ["node-b", "node-b", "node-c"]
    finally:
        dispatcher.close()


def test_a_question_cut_short_by_the_first_caller_is_asked_again_for_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        node = Joining(tmp_path / "joiner", {"node-c": _serve_as(dispatcher, "node-c")})
        runtime = node.serving.runtime
        new_sync = runtime._new_sync  # noqa: SLF001
        reading, go = threading.Event(), threading.Event()

        def blocked(*args: Any, **kwargs: Any) -> Any:
            sync = new_sync(*args, **kwargs)
            read = sync.host.read_vectors

            def held(ids: Any) -> Any:
                if not go.is_set():
                    reading.set()
                    assert go.wait(WAIT_SECONDS)
                return read(ids)

            sync.host.read_vectors = held
            return sync

        monkeypatch.setattr(runtime, "_new_sync", blocked)
        try:
            with background(lambda: _joined(runtime, space, 0.45)) as first:
                assert reading.wait(WAIT_SECONDS)
                second = threading.Thread(target=lambda: first.append(_joined(runtime, space, 3.0)))
                second.start()
                _until(lambda: _aliases(runtime) == 1)
            go.set()
            second.join(WAIT_SECONDS)
        finally:
            go.set()
            node.serving.close()
    finally:
        dispatcher.close()
    assert first[0][2] == "join-orgfs", first
    assert first[1] == space, first



@pytest.mark.parametrize("callers", [1, 2])
def test_a_join_that_reads_its_vectors_while_the_node_closes_asks_nobody(
    joining: Any, monkeypatch: pytest.MonkeyPatch, callers: int,
) -> None:
    node = joining({"node-b": refuse("busy")})
    runtime = node.serving.runtime
    new_sync = runtime._new_sync  # noqa: SLF001
    reading, go = threading.Event(), threading.Event()

    def blocked(*args: Any, **kwargs: Any) -> Any:
        sync = new_sync(*args, **kwargs)
        read = sync.host.read_vectors

        def held(ids: Any) -> Any:
            reading.set()
            assert go.wait(WAIT_SECONDS)
            return read(ids)

        sync.host.read_vectors = held
        return sync

    monkeypatch.setattr(runtime, "_new_sync", blocked)
    try:
        with background(*[lambda: _joined(runtime, ABSENT, 4.0)] * callers) as answers:
            assert reading.wait(WAIT_SECONDS)
            _until(lambda: _aliases(runtime) == callers - 1)
            with background(runtime.close) as closed:
                assert runtime._closed_event.wait(WAIT_SECONDS)  # noqa: SLF001
                time.sleep(0.05)
                go.set()
            assert closed == [None], closed
    finally:
        go.set()
    assert node.asked == []
    for answer in answers:
        assert answer[0] == "unavailable" and "closing" in answer[3] and answer[2] is None, answers



@pytest.mark.parametrize("closing", [False, True])
def test_a_caller_that_leaves_while_its_deadline_is_read_counts_as_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, closing: bool,
) -> None:
    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")
        node = Joining(tmp_path / "joiner", {"node-c": _serve_as(dispatcher, "node-c")})
        runtime = node.serving.runtime
        reading, release, cleaning, resume = (threading.Event() for _ in range(4))
        deadline, close_temporary = runtime._join_deadline, runtime._close_temporary  # noqa: SLF001
        reads: list[bool] = []

        def read(space_id: str) -> float | None:
            if len(reads) == 1:
                reading.set()
                assert release.wait(WAIT_SECONDS)
            value = deadline(space_id)
            reads.append(value is not None)
            return value

        def rolled_back(*args: Any, **kwargs: Any) -> Any:
            cleaning.set()
            assert resume.wait(WAIT_SECONDS)
            return close_temporary(*args, **kwargs)

        monkeypatch.setattr(runtime, "_join_deadline", read)
        monkeypatch.setattr(runtime, "_close_temporary", rolled_back)
        late: list[Any] = []
        try:
            with background(lambda: _joined(runtime, space, 0.45)) as first:
                assert reading.wait(WAIT_SECONDS)
            release.set()
            assert cleaning.wait(WAIT_SECONDS)
            caller = threading.Thread(target=lambda: late.append(_joined(runtime, space, 4.0)))
            caller.start()
            _until(lambda: _aliases(runtime) == 1)
            if closing:
                with background(runtime.close) as closed:
                    assert runtime._closed_event.wait(WAIT_SECONDS)  # noqa: SLF001
                    resume.set()
                assert closed == [None], closed
            resume.set()
            caller.join(WAIT_SECONDS)
        finally:
            release.set()
            resume.set()
            node.serving.close()
    finally:
        dispatcher.close()
    assert first[0][2] == "join-orgfs", first
    if closing:
        assert len(late) == 1 and late[0][0] == "unavailable" and "closing" in late[0][3], late
    else:
        assert late == [space], late


RELEASED_ORG_JOIN_CODES = frozenset({
    "INVALID_ARGUMENT", "invalid-argument", "INVITE_MALFORMED", "INVITE_VERSION_UNSUPPORTED", "INVITE_DIGEST_MISMATCH",
    "INVITE_EXPIRED", "INVITE_INVALID", "MEMBER_CONFLICT", "INVITE_CONSUMED", "MEMBERSHIP_NOT_INITIALIZED",
    "MEMBERSHIP_SIDECAR_TIMEOUT", "DEVICE_RECORD_MISSING", "AUTHORITY_PIN_MISMATCH", "AUTHORITY_UNREACHABLE",
    "FORWARDING_UNAVAILABLE", "FORWARDING_RECONCILE_TIMEOUT", "FORWARDING_RECONCILE_FAILED", "no-holder-online",
    "not-a-member", "unknown-space", "unavailable", "ORG_ACTION_NOT_AUTHORIZED", "IDENTITY_CONFLICT", "IDENTITY_UNBOUND",
    "SERVICE_UNAVAILABLE", "RATE_LIMITED", "ORG_REQUESTS_CLOSED", "ORG_REQUEST_AUTHORITY_CHANGED",
    "ORG_REQUEST_OWNER_UNSUPPORTED", "REQUEST_PENDING", "MEMBER_REVOKED", "MEMBER_UNKNOWN", "ORG_ACTOR_TIMEOUT",
})


def test_a_released_requester_reads_a_busy_holder_as_a_generic_error() -> None:
    """Lead ruling r2 item 3: accepted, written in contract/wire/orgfs-sync.md.

    The codes are those of ``org.join`` in the released version; its frame decoder is the one here.
    A released join passes the holder's code on unchanged, and an undeclared code reaches the user
    as ``DAEMON_ERROR``.
    """

    space = ABSENT
    request = SyncRequest(space, "round-1", "node-a", BOB, (("meta", b"\0"),), 1 << 20)
    frame = refuse("busy")(KEYS.orgfs3_sync(space, "node-b"), encode_request(request))[0]
    reply = decode_reply(frame, space_id=space, round="round-1", supplier="node-b", requested=frozenset({"meta"}))
    assert isinstance(reply, SyncFailure) and reply.code == "busy"
    released = replace(ORG_JOIN_SPEC, errors=tuple(e for e in ORG_JOIN_SPEC.errors if e.code in RELEASED_ORG_JOIN_CODES))
    assert {e.code for e in released.errors} == RELEASED_ORG_JOIN_CODES
    passed_on = _translate(OrgFsError("busy", {"spaceId": space}), declared_errors=released.errors)
    with pytest.raises(DaemonRequestError) as sent:
        MethodRegistry._check_declared_error(BoundMethod(released, lambda *_args: None), passed_on)  # noqa: SLF001
    assert sent.value.code == "DAEMON_ERROR"


@pytest.fixture
def holder(tmp_path: Path) -> Iterator[SimpleNamespace]:
    """A real holder of one space, which answers under whatever name it is asked by."""

    dispatcher = Serving(tmp_path / "dispatcher").bind()
    try:
        space = dispatcher.space("task", BOB, text="the task")

        def answer(key: str, payload: bytes) -> list[bytes]:
            name = key.rsplit("/", 1)[-1]
            frames = dispatcher.wire.ask(f"{key.rsplit('/', 1)[0]}/node-a", payload)
            return [frame.replace(b'"supplier":"node-a"', f'"supplier":"{name}"'.encode()) for frame in frames]

        yield SimpleNamespace(space=space, answer=answer)
    finally:
        dispatcher.close()


def not_ready_then(nodes: list[Joining], answers: dict[str, Callable[[str, bytes], list[bytes]]]) -> Callable[[str, bytes], list[bytes]]:
    """A not-ready answer after which the joining node knows ``answers``."""

    def answer(key: str, payload: bytes) -> list[bytes]:
        nodes[0].answers.update(answers)
        return refuse("unavailable")(key, payload)

    return answer


def test_silent_devices_after_a_not_ready_one_do_not_hide_the_holder(joining: Any, short: float, holder: Any) -> None:
    def slow(_key: str, _payload: bytes) -> list[bytes]:
        time.sleep(0.7 * short)
        return []

    node = joining({"node-b": refuse("unavailable"), "node-c": slow, "node-d": slow, "node-e": holder.answer})
    assert node.join(holder.space).space_id == holder.space
    assert [name for name, _at in node.asked][:4] == ["node-b", "node-c", "node-d", "node-e"]


@pytest.mark.parametrize("known", [False, True])
def test_a_holder_found_after_the_first_round_is_joined(
    joining: Any, monkeypatch: pytest.MonkeyPatch, holder: Any, known: bool,
) -> None:
    monkeypatch.setattr(holders, "JOIN_ROUND_TIMEOUT_SECONDS", 3.0)
    nodes: list[Joining] = []

    def away_once(_key: str, _payload: bytes) -> list[bytes]:
        nodes[0].answers["node-c"] = holder.answer
        return []

    later = {} if known else {"node-c": holder.answer}
    answers = {"node-b": not_ready_then(nodes, later)}
    if known:
        answers["node-c"] = away_once
    nodes.append(joining(answers))
    started = time.monotonic()
    assert nodes[0].join(holder.space).space_id == holder.space
    assert time.monotonic() - started < 2.0


def test_an_org_join_finds_a_new_holder_with_less_than_a_round_left(joining: Any, holder: Any) -> None:
    nodes: list[Joining] = []
    nodes.append(joining({"node-b": not_ready_then(nodes, {"node-c": holder.answer})}))
    budget = JoinBudget()
    budget.deadline = budget.clock() + 4.0
    service = object.__new__(org_network.OrgNetworkService)
    service._fs = SimpleNamespace(join=lambda space, *, timeout=None: nodes[0].serving.runtime.join(space, timeout=timeout))
    service._sleep = time.sleep
    service._join_budget = budget
    service._join_timeout_seconds = 30.0

    service._join_with_retry(holder.space, await_reconciliation=True)

    assert holder.space in {info.space_id for info in nodes[0].serving.runtime.facade.spaces()}


def test_a_holder_found_later_that_refuses_for_good_ends_the_join(joining: Any, short: float) -> None:
    nodes: list[Joining] = []
    nodes.append(joining({"node-b": not_ready_then(nodes, {"node-c": refuse("not-a-member")})}))
    assert nodes[0].refused().code == "not-a-member"
    assert [name for name, _at in nodes[0].asked] == ["node-b", "node-b", "node-c"]


def test_the_read_of_the_candidates_is_limited_by_the_time_left(joining: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    node = joining({"node-b": refuse("busy")})
    runtime = node.serving.runtime
    limits: list[float] = []

    def get_liveliness(_key: str, *, timeout: float) -> list[Any]:
        limits.append(timeout)
        return []

    monkeypatch.setattr(runtime._session, "get_liveliness", get_liveliness, raising=False)  # noqa: SLF001
    runtime._join_candidates(ABSENT, 0.2)  # noqa: SLF001
    runtime._join_candidates(ABSENT, 5.0)  # noqa: SLF001
    assert limits == [0.2, 1.0]


def test_a_not_ready_holder_that_the_next_list_misses_is_still_joined(joining: Any, holder: Any) -> None:
    nodes: list[Joining] = []

    def first_not_ready(key: str, payload: bytes) -> list[bytes]:
        nodes[0].answers["node-b"] = holder.answer
        nodes[0].serving.runtime._holder_candidates = lambda: ("node-c",)  # noqa: SLF001
        return refuse("unavailable")(key, payload)

    nodes.append(joining({"node-b": first_not_ready}))
    nodes[0].answers["node-c"] = silent
    nodes[0].serving.runtime._holder_candidates = lambda: ("node-b",)  # noqa: SLF001
    assert nodes[0].join(holder.space).space_id == holder.space


def test_a_refusal_for_good_does_not_take_the_rest_of_the_round(joining: Any, holder: Any) -> None:
    nodes: list[Joining] = []
    later = {"node-c": refuse("not-a-member"), "node-d": holder.answer}
    nodes.append(joining({"node-b": not_ready_then(nodes, later)}))
    assert nodes[0].join(holder.space).space_id == holder.space
    assert [name for name, _at in nodes[0].asked][:4] == ["node-b", "node-b", "node-c", "node-d"]
