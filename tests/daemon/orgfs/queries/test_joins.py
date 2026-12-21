"""A join while its holder is busy, and what other devices answer meanwhile (#1833, O2a)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
import json
from pathlib import Path
import random
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.ipc import _translate
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import holders
from mobe.core.edge.adapters.storage.replicated_spaces.sync.frames import encode_error
from mobe.core.edge.api.request_catalog.org import ORG_JOIN_SPEC

from .support import BOB, Serving, background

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
        self.serving.runtime._node_gate = lambda _space: lambda _node: True  # noqa: SLF001 - trusted holders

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

        monkeypatch.setattr(node.serving.runtime, "_closed_event", SimpleNamespace(wait=waited, set=lambda: None))
        node.refused()
    assert lanes and all("orgfs-directory-lifecycle" in name for name in lanes), lanes
    for turn in range(4):
        pauses = sorted(row[turn] for row in waits.values())
        limit = min(holders.BUSY_WAIT_SECONDS * 2**turn, holders.BUSY_WAIT_LIMIT_SECONDS)
        assert len(set(pauses)) == JOINERS
        assert limit / 4 < pauses[-1] - pauses[0] <= limit
        assert 0 < pauses[0] and pauses[-1] <= limit


def test_a_holder_that_stays_busy_ends_in_an_error_within_the_limit(joining: Any, short: float) -> None:
    node = joining({"node-b": refuse("busy")})
    started = time.monotonic()
    error = node.refused()
    elapsed = time.monotonic() - started
    assert (error.code, error.details["reason"]) == ("unavailable", "busy")
    assert len(node.asked) > 1
    assert node.asked[-1][1] - started <= short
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


@pytest.mark.parametrize("other", [silent, refuse("no-holder-online"), refuse("unavailable")])
def test_only_the_busy_holder_is_asked_again(joining: Any, short: float, other: Any) -> None:
    node = joining({"node-b": other, "node-c": refuse("busy")})
    error = node.refused()
    assert (error.code, error.details["reason"]) == ("unavailable", "busy")
    names = [holder for holder, _at in node.asked]
    assert names.count("node-b") == 1 and names.count("node-c") > 1


@pytest.mark.parametrize("code", ["no-holder-online", "unavailable"])
def test_a_device_that_cannot_serve_the_space_counts_as_no_holder(joining: Any, code: str) -> None:
    """The org join repeats ``no-holder-online``; such a device was silent before."""

    node = joining({"node-b": refuse(code)})
    assert node.refused().code == "no-holder-online"
    assert len(node.asked) == 1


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
