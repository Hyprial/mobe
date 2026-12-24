"""How far a message is: progress of its readers, interruptions and their notice (#2698)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from mobe.core.domain.messaging.conversations.interface import (
    InvalidContent,
    NotAllowed,
    NotFound,
    State,
    Unavailable,
)
from mobe.core.domain.messaging.conversations.shared import entries
from mobe.core.domain.messaging.conversations.shared.index import ArrivalIndex
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from tests.daemon.conversations.shared.shared_support import (
    ANN,
    BOB,
    GROUP,
    HELPER,
    WORKER,
    Device,
    texts,
)


class Known:
    """What a transport would answer; each answer starts as "not known"."""

    def __init__(self) -> None:
        self.connected: bool | None = None
        self.answer: State | None = None
        self.changed = lambda conversation: None

    def state(self, conversation: str, message: str, recipient: str) -> State | None:
        return self.answer

    def online(self, agent: str) -> bool | None:
        return self.connected

    def watch(self, changed) -> None:
        self.changed = changed


@pytest.fixture
def devices(tmp_path):
    made = [Device(tmp_path, "mac", Known()), Device(tmp_path, "pc", Known())]
    yield made
    for device in made:
        device.close()


def states(device: Device, reader: str, conversation: str) -> list[tuple]:
    return [
        tuple((each.state, each.reason) if each.reason else each.state for each in message.states)
        for message in device.talk.history(reader, conversation)
    ]


def step(device: Device, reader: str, state: str, reason: str | None = None, *, at: int = 0, operation: str = "") -> str:
    """Record a step for the reader's unprocessed message number ``at``; return its position."""

    position = device.talk.updates(reader)[at].position
    device.talk.done(reader, position, operation=operation or f"{state}{position}", state=state, reason=reason)
    return position


def progress(device: Device, conversation: str) -> list[dict]:
    return [entry for entry in device.stored(conversation) if entry["kind"] == "progress"]


def raw_message(device: Device, conversation: str, text: str, n: int, *, at: int = 5_000, key: str = "") -> None:
    device.raw(conversation, f"entry.{key or text}", json.dumps({
        "kind": "message", "by": ANN, "to": BOB, "text": text, "writer": "far", "n": n, "at": at}))


def test_two_devices_of_a_person_both_keep_their_progress(devices) -> None:
    mac, pc = devices
    name = mac.talk.send(ANN, BOB, "from mac", operation="1").conversation
    pc.talk.send(ANN, BOB, "from pc", operation="1")
    step(mac, BOB, "handled")
    step(pc, BOB, "handled")
    mac.pull(pc, name)
    pc.pull(mac, name)
    assert states(mac, ANN, name) == states(pc, ANN, name) == [("read",), ("read",)]
    assert [entry["by"] for entry in progress(mac, name)] == [BOB, BOB]


def test_a_number_that_is_missing_stops_the_count(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "own", operation="1").conversation
    raw_message(mac, name, "one", 1)
    raw_message(mac, name, "three", 3, at=5_002)
    step(mac, BOB, "handled", at=-1)
    assert mac.talk.updates(BOB) == ()
    assert states(mac, ANN, name) == [("read",), ("read",), ("saved",)]
    raw_message(mac, name, "two", 2, at=1)
    assert states(mac, ANN, name)[0] == ("saved",)
    step(mac, BOB, "handled")
    assert states(mac, ANN, name) == [("read",)] * 4


def test_the_count_passes_messages_of_the_reader_and_repeated_numbers(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "a", operation="1").conversation
    mac.talk.send(BOB, ANN, "mine", operation="2")
    mac.talk.send(ANN, BOB, "b", operation="3")
    raw_message(mac, name, "one", 1)
    raw_message(mac, name, "again", 1)
    raw_message(mac, name, "two", 2)
    step(mac, BOB, "handled", at=-1)
    assert states(mac, ANN, name) == [("read",), ("saved",), ("read",), ("read",), ("read",), ("read",)]
    assert sorted(progress(mac, name)[0]["handled"].values()) == [2, 3]


def test_a_repeated_number_never_hides_a_message(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "a", operation="1").conversation
    raw_message(mac, name, "one", 1)
    step(mac, BOB, "handled", at=-1)
    raw_message(mac, name, "other", 1)
    assert texts(mac.talk.updates(BOB)) == ["other"]


def test_a_start_is_on_disk_before_it_returns(devices, monkeypatch) -> None:
    mac, _ = devices
    sent = mac.talk.send(ANN, HELPER, "work", operation="1")

    def fail(*arguments, **options):
        raise OrgFsError("unavailable", {})

    with monkeypatch.context() as broken:
        broken.setattr(mac.node.fs, "put_entry", fail)
        with pytest.raises(Unavailable):
            step(mac, HELPER, "working", operation="start")
    assert states(mac, ANN, HELPER) == [("saved",)]
    step(mac, HELPER, "working", operation="start")
    assert progress(mac, sent.conversation)[0]["working"] == [sent.id]
    for again in (mac.restart, mac.lose_index):
        again()
        waiting = mac.talk.updates(HELPER)
        assert [(each.message.text, each.message.states) for each in waiting] == [
            ("work", (State("working", agent=HELPER),))]


@pytest.mark.parametrize("end", ["handled", "replied"])
def test_what_is_handled_does_not_go_back(devices, end) -> None:
    mac, _ = devices
    sent = mac.talk.send(ANN, HELPER, "work", operation="1")
    position = step(mac, HELPER, "working")
    if end == "handled":
        mac.talk.done(HELPER, position, operation="end")
    else:
        mac.talk.send(HELPER, ANN, "answer", operation="end", reply_to=sent.id)
    before = progress(mac, sent.conversation)
    mac.talk.done(HELPER, position, operation="late start", state="working")
    mac.talk.done(HELPER, position, operation="late stop", state="interrupted", reason="agent-stopped")
    assert states(mac, ANN, HELPER)[0] == (end,)
    assert progress(mac, sent.conversation) == before


def test_an_interruption_counts_once_and_stays(devices) -> None:
    mac, _ = devices
    sent = mac.talk.send(ANN, HELPER, "first", operation="1")
    mac.talk.send(ANN, HELPER, "second", operation="2")
    position = step(mac, HELPER, "working")
    mac.talk.done(HELPER, position, operation="stop", state="interrupted", reason="agent-stopped")
    told: list[str] = []
    mac.talk.watch(told.append)
    mac.talk.done(HELPER, position, operation="again", state="interrupted", reason="agent-failed")
    mac.talk.done(HELPER, position, operation="restart", state="working")
    assert told == []
    assert texts(mac.talk.updates(HELPER)) == ["second"]
    step(mac, HELPER, "handled")
    assert states(mac, ANN, HELPER) == [(("interrupted", "agent-stopped"),), ("handled",)]
    mac.lose_index()
    assert states(mac, ANN, HELPER) == [(("interrupted", "agent-stopped"),), ("handled",)]
    assert sent.id not in [each.message.id for each in mac.talk.updates(HELPER)]


def test_every_step_counts_once_per_operation(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, HELPER, "first", operation="1")
    done, position = mac.talk.done, mac.talk.updates(HELPER)[0].position
    start = {"operation": "start", "state": "working"}
    stop = {"operation": "stop", "state": "interrupted", "reason": "agent-stopped"}
    for wanted in (start, stop):
        assert done(HELPER, position, **wanted) == done(HELPER, position, **wanted)
    for other in ({**start, "state": "handled"}, {**stop, "reason": "agent-failed"}, {**stop, "operation": "start"}):
        with pytest.raises(InvalidContent, match="used for other content"):
            done(HELPER, position, **other)
    with pytest.raises(InvalidContent, match="used for other content"):
        mac.talk.send(HELPER, ANN, "x", operation="start")


def test_a_start_is_refused_an_operation_the_index_failed_to_record(devices, monkeypatch) -> None:
    mac, _ = devices
    mac.talk.send(ANN, HELPER, "work", operation="1")
    position = mac.talk.updates(HELPER)[0].position

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "add", fail)
        mac.talk.send(HELPER, BOB, "elsewhere", operation="used")
        with pytest.raises(InvalidContent, match="used for other content"):
            mac.talk.done(HELPER, position, operation="used", state="working")
    assert states(mac, ANN, HELPER) == [("saved",)]


def test_steps_that_make_no_sense_are_refused(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, HELPER, "work", operation="1")
    mac.talk.send(ANN, BOB, "read", operation="2")
    agents, persons = mac.talk.updates(HELPER)[0].position, mac.talk.updates(BOB)[0].position
    for reader, position, state, reason in (
        (HELPER, agents, "interrupted", "agent-stopped"), (HELPER, agents, "interrupted", None),
        (HELPER, agents, "interrupted", "bored"), (HELPER, agents, "working", "agent-stopped"),
        (HELPER, agents, "sleeping", None), (BOB, persons, "working", None),
    ):
        with pytest.raises(InvalidContent):
            mac.talk.done(reader, position, operation="x", state=state, reason=reason)
    with pytest.raises(NotAllowed):
        mac.talk.done(WORKER, agents, operation="x", state="working")


def test_a_crash_between_the_file_and_the_position_repeats_the_step(devices, monkeypatch) -> None:
    mac, _ = devices
    mac.talk.send(ANN, HELPER, "work", operation="1")
    position = mac.talk.updates(HELPER)[0].position

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "advance", fail)
        with pytest.raises(Unavailable):
            mac.talk.done(HELPER, position, operation="end")
    mac.restart()
    assert (states(mac, ANN, HELPER), texts(mac.talk.updates(HELPER))) == ([("handled",)], ["work"])
    mac.talk.done(HELPER, position, operation="end")
    assert mac.talk.updates(HELPER) == ()


def test_what_only_the_transport_knows_comes_from_it(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "hello", operation="1").conversation
    assert states(mac, ANN, name) == [("saved",)]
    for answer in (
        State("waiting", "offline"), State("waiting", "peer-upgrade"), State("waiting", "roster-unreadable"),
        State("delivered"), State("undeliverable", "no-agent"), State("undeliverable", "not-member"),
    ):
        mac.delivery.answer = answer
        assert mac.talk.find(ANN, "1").message.states == (answer,)
    told: list[str] = []
    mac.talk.watch(told.append)
    mac.delivery.changed(name)
    assert told == [name]
    step(mac, BOB, "handled")
    assert states(mac, ANN, name) == [("read",)]


def test_working_is_shown_only_while_the_device_is_known_to_run(devices) -> None:
    mac, pc = devices
    name = mac.talk.send(ANN, WORKER, "work", operation="1").conversation
    pc.now = 9_000
    pc.talk.send(WORKER, ANN, "ready", operation="1")
    pc.pull(mac, name)
    step(pc, WORKER, "working")
    mac.pull(pc, name)
    assert states(pc, ANN, name)[0] == ("working",)
    for connected, shown in ((None, "delivered"), (False, "delivered"), (True, "working")):
        mac.delivery.connected = connected
        assert states(mac, ANN, name)[0] == (shown,)


def test_in_a_group_each_mentioned_agent_has_its_state(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, GROUP, "both", operation="1", mentions=[HELPER, WORKER, BOB])
    mac.talk.send(ANN, GROUP, "nobody", operation="2")
    step(mac, HELPER, "handled")
    step(mac, BOB, "handled", at=-1)
    both, nobody = mac.talk.history(ANN, GROUP)
    assert both.states == (State("handled", agent=HELPER), State("saved", agent=WORKER))
    assert nobody.states == (State("saved"),)


def interrupted(mac: Device, pc: Device) -> str:
    """The worker on the pc is interrupted in a message of the helper on the mac."""

    name = mac.talk.send(HELPER, WORKER, "do this", operation="ask").conversation
    pc.talk.send(WORKER, HELPER, "busy", operation="1")
    pc.pull(mac, name)
    mac.pull(pc, name)
    step(mac, HELPER, "handled")
    position = step(pc, WORKER, "working")
    pc.talk.done(WORKER, position, operation="stop", state="interrupted", reason="mobe-restarted")
    return name


def test_the_sending_agent_is_told_of_an_interruption_once(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    told: list[str] = []
    mac.talk.watch(told.append)
    mac.pull(pc, name)
    assert told == [name]
    for again in (lambda: None, mac.restart, mac.lose_index):
        again()
        news = [each for each in mac.talk.updates(HELPER) if each.interrupted]
        assert [(each.message.text, each.message.sender, each.interrupted) for each in news] == [
            ("do this", HELPER, State("interrupted", "mobe-restarted", WORKER))]
    assert [each for each in pc.talk.updates(HELPER.replace(":mac:", ":pc:")) if each.interrupted] == []
    assert [each for each in mac.talk.updates(WORKER) if each.interrupted] == []
    mac.talk.done(HELPER, news[0].position, operation="noted")
    for again in (lambda: None, mac.restart, mac.lose_index):
        again()
        assert [each for each in mac.talk.updates(HELPER) if each.interrupted] == []


def test_an_interruption_takes_its_place_among_the_messages(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    mac.pull(pc, name)
    pc.talk.send(WORKER, HELPER, "later", operation="2")
    mac.pull(pc, name)
    waiting = mac.talk.updates(HELPER)
    assert [(each.message.text, bool(each.interrupted)) for each in waiting] == [("do this", True), ("later", False)]
    mac.talk.done(HELPER, waiting[1].position, operation="all")
    assert mac.talk.updates(HELPER) == ()
    mac.lose_index()
    assert not any(each.interrupted for each in mac.talk.updates(HELPER))


def test_a_person_is_not_told_of_an_interruption(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, HELPER, "work", operation="1")
    position = step(mac, HELPER, "working")
    mac.talk.done(HELPER, position, operation="stop", state="interrupted", reason="agent-failed")
    assert mac.talk.updates(ANN) == ()


def test_every_change_of_state_is_told_here_and_on_the_other_device(devices) -> None:
    mac, pc = devices
    name = mac.talk.send(ANN, WORKER, "work", operation="1").conversation
    pc.now = 9_000
    pc.talk.send(WORKER, ANN, "ready", operation="1")
    pc.pull(mac, name)
    mac.pull(pc, name)
    mac.delivery.connected = True
    here: list[str] = []
    there: list[tuple] = []
    pc.talk.watch(here.append)
    mac.talk.watch(lambda conversation: there.append(states(mac, ANN, conversation)[0]))
    position = step(pc, WORKER, "working")
    mac.pull(pc, name)
    pc.talk.done(WORKER, position, operation="end")
    pc.talk.done(WORKER, position, operation="end again")
    mac.pull(pc, name)
    assert (here, there) == ([name, name], [("working",), ("handled",)])


def test_a_change_of_state_is_told_after_a_comparison_failed(devices, monkeypatch) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, HELPER, "work", operation="1").conversation
    step(mac, HELPER, "working")
    told: list[str] = []
    mac.talk.watch(told.append)

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "add", fail)
        step(mac, HELPER, "interrupted", "agent-failed")
        broken.setattr(ArrivalIndex, "ends", fail)
        with pytest.raises(Unavailable):
            mac.talk.updates(HELPER)
    assert told == []
    assert states(mac, ANN, name) == [(("interrupted", "agent-failed"),)]
    mac.talk.updates(HELPER)
    assert told == [name]


def test_progress_is_no_message_and_holds_no_time(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "hello", operation="1").conversation
    step(mac, BOB, "handled")
    assert texts(mac.talk.history(ANN, name)) == ["hello"]
    assert mac.talk.updates(ANN) == ()
    key = next(key for key in mac.node.fs.entry_keys(mac.space, mac.file(name)) if key.startswith("progress."))
    with pytest.raises(NotFound):
        mac.talk.find(BOB, key)
    assert [entry["at"] for entry in progress(mac, name)] == [0]


def test_a_late_message_with_an_old_time_is_not_shown_as_read(devices) -> None:
    mac, pc = devices
    pc.now = 5
    name = pc.talk.send(ANN, BOB, "long ago", operation="old").conversation
    mac.talk.send(ANN, BOB, "today", operation="1")
    step(mac, BOB, "handled")
    mac.pull(pc, name)
    assert states(mac, ANN, name) == [("saved",), ("read",)]


def test_a_version_without_progress_keeps_it(devices, monkeypatch) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, HELPER, "work", operation="1").conversation
    step(mac, HELPER, "working")
    before = progress(mac, name)
    with monkeypatch.context() as older:
        older.delitem(entries._FIELDS, entries.PROGRESS)
        mac.lose_index()
        assert texts(mac.talk.updates(HELPER)) == ["work"]
        mac.talk.send(ANN, HELPER, "more", operation="2")
        assert texts(mac.talk.updates(ANN)) == []
    assert progress(mac, name) == before
    mac.restart()
    assert states(mac, ANN, name) == [("working",), ("saved",)]


@pytest.mark.parametrize("lost", [False, True])
def test_states_are_the_same_after_the_index_is_lost(devices, lost) -> None:
    mac, _ = devices
    for text in ("one", "two", "three"):
        mac.talk.send(ANN, HELPER, text, operation=text)
    step(mac, HELPER, "handled")
    step(mac, HELPER, "working")
    if lost:
        mac.lose_index()
    assert states(mac, ANN, HELPER) == [("handled",), ("working",), ("saved",)]
