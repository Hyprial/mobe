"""How far a message is: progress of its readers, interruptions and their notice (#2698)."""

from __future__ import annotations

import json
import random
import sqlite3

import pytest

from mobe.core.domain.messaging.conversations.interface import (
    Conversations,
    InvalidContent,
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


def settle(device: Device, reader: str) -> None:
    """The reader is done with everything that waits."""

    positions = [each.position for each in device.talk.updates(reader)]
    device.talk.done(reader, positions, operation=positions[-1])


def fail_index(*arguments) -> None:
    raise sqlite3.OperationalError("disk I/O error")


def fail_store(*arguments, **options) -> None:
    raise OrgFsError("unavailable", {})


def progress(device: Device, conversation: str) -> list[dict]:
    return [entry for entry in device.stored(conversation) if entry["kind"] == "progress"]


def seed(device: Device, other: Device, conversation: str) -> None:
    """Take a conversation this device has no file of yet."""

    device.raw(conversation, "entry.seed", "{}")
    device.pull(other, conversation)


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


def test_a_reused_number_is_given_after_the_index_is_lost(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "own", operation="1").conversation
    raw_message(mac, name, "one", 1)
    settle(mac, BOB)
    raw_message(mac, name, "again", 1)
    mac.lose_index()
    assert "again" in texts(mac.talk.updates(BOB))


def test_a_number_that_is_missing_stops_the_count(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "own", operation="1").conversation
    raw_message(mac, name, "one", 1)
    raw_message(mac, name, "three", 3, at=5_002)
    settle(mac, BOB)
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
    settle(mac, BOB)
    assert states(mac, ANN, name) == [("read",), ("saved",), ("read",), ("read",), ("read",), ("read",)]
    assert sorted(progress(mac, name)[0]["handled"].values()) == [2, 3]


def test_a_repeated_number_never_hides_a_message(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "a", operation="1").conversation
    raw_message(mac, name, "one", 1)
    settle(mac, BOB)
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
        assert [(each.message.text, each.started, each.message.states) for each in waiting] == [
            ("work", True, (State("working", agent=HELPER),))]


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
    with pytest.raises(NotFound):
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
    assert (states(mac, ANN, HELPER), mac.talk.updates(HELPER)) == ([("handled",)], ())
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
    settle(mac, BOB)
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
    mac.talk.done(HELPER, [each.position for each in waiting], operation="all")
    assert mac.talk.updates(HELPER) == ()
    mac.lose_index()
    assert not any(each.interrupted for each in mac.talk.updates(HELPER))


def test_a_notice_stays_when_the_agent_replies_after_all(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    pc.talk.send(WORKER, HELPER, "here it is", operation="late", reply_to=mac.talk.find(HELPER, "ask").message.id)
    mac.pull(pc, name)
    waiting = mac.talk.updates(HELPER)
    assert mac.talk.find(HELPER, "ask").message.states == (State("replied", agent=WORKER),)
    assert [each.interrupted for each in waiting if each.interrupted] == [
        State("interrupted", "mobe-restarted", WORKER)]


def test_a_started_notice_comes_again_after_a_restart_until_it_is_done(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    mac.pull(pc, name)
    first = mac.talk.updates(HELPER)[0]
    assert first.message.id == mac.talk.find(HELPER, "ask").message.id != first.id
    for again in (mac.restart, mac.restart, mac.lose_index):
        step(mac, HELPER, "working")
        assert [each.started for each in mac.talk.updates(HELPER)] == [True]
        again()
        assert [(each.id, each.message.id, each.started) for each in mac.talk.updates(HELPER)] == [
            (first.id, first.message.id, False)]
    step(mac, HELPER, "handled")
    for again in (mac.restart, mac.lose_index):
        again()
        assert mac.talk.updates(HELPER) == ()


def test_a_started_notice_is_listed_as_started_until_it_is_handled(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    mac.pull(pc, name)
    with pytest.raises(InvalidContent):
        step(mac, HELPER, "interrupted", "agent-stopped")
    told: list[str] = []
    mac.talk.watch(told.append)
    position = step(mac, HELPER, "working", operation="start")
    mac.talk.done(HELPER, position, operation="start again", state="working")
    assert told == [name]
    assert [each.started for each in mac.talk.updates(HELPER)] == [True]
    assert mac.talk.updates(HELPER, started=False) == ()
    step(mac, HELPER, "handled")
    assert mac.talk.updates(HELPER) == ()
    mac.lose_index()
    assert mac.talk.updates(HELPER) == ()


def test_a_notice_whose_agent_stopped_comes_again_after_a_restart(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    mac.pull(pc, name)
    first = mac.talk.updates(HELPER)[0]
    step(mac, HELPER, "working")
    step(mac, HELPER, "interrupted", "agent-stopped")
    assert mac.talk.updates(HELPER, started=False) == ()
    mac.restart()
    again = mac.talk.updates(HELPER, started=False)
    assert [(each.id, each.message.id) for each in again] == [(first.id, first.message.id)]
    assert not [entry for entry in progress(mac, name) if entry["by"] == HELPER]


def test_each_interrupted_agent_has_a_notice_of_its_own(devices) -> None:
    mac, _ = devices
    third = HELPER.replace("h" * 26, "m" * 26)
    sent = mac.talk.send(HELPER, GROUP, "both", operation="1", mentions=[WORKER, third])
    for agent in (WORKER, third):
        step(mac, agent, "working")
        step(mac, agent, "interrupted", "agent-stopped")
    first, second = mac.talk.updates(HELPER)
    assert {first.interrupted.agent, second.interrupted.agent} == {WORKER, third}
    assert len({first.id, second.id, sent.id}) == 3
    with pytest.raises(NotFound):
        mac.talk.find(HELPER, first.id)
    mac.lose_index()
    assert {each.id for each in mac.talk.updates(HELPER)} == {first.id, second.id}
    place = next(each.position for each in mac.talk.updates(HELPER) if each.id == second.id)
    mac.talk.done(HELPER, place, operation="only this")
    assert [each.id for each in mac.talk.updates(HELPER)] == [first.id]


def test_being_done_with_a_notice_leaves_the_message_before_it(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    pc.talk.send(WORKER, HELPER, "in between", operation="2")
    mac.pull(pc, name)
    notice = next(each for each in mac.talk.updates(HELPER) if each.interrupted)
    mac.talk.done(HELPER, notice.position, operation="noted")
    assert texts(mac.talk.updates(HELPER)) == ["in between"]


@pytest.mark.parametrize("again", [None, "restart", "lose_index"])
def test_a_recalled_message_is_given_once_it_is_restored(devices, again) -> None:
    mac, _ = devices
    old = mac.talk.send(ANN, HELPER, "recalled", operation="1")
    mac.talk.send(ANN, HELPER, "after", operation="2")
    mac.talk.recall(ANN, old.id, operation="away")
    step(mac, HELPER, "handled")
    if again:
        getattr(mac, again)()
    assert mac.talk.updates(HELPER) == ()
    mac.talk.recall(ANN, old.id, operation="back", recalled=False)
    assert states(mac, ANN, HELPER) == [("saved",), ("handled",)]
    assert texts(mac.talk.updates(HELPER)) == ["recalled"]
    step(mac, HELPER, "working")
    assert states(mac, ANN, HELPER)[0] == ("working",)
    step(mac, HELPER, "handled")
    if again:
        getattr(mac, again)()
    assert (mac.talk.updates(HELPER), states(mac, ANN, HELPER)) == ((), [("handled",), ("handled",)])


@pytest.mark.parametrize("again", [None, "restart", "lose_index"])
def test_a_handled_message_does_not_come_back_when_it_is_restored(devices, again) -> None:
    mac, _ = devices
    old = mac.talk.send(ANN, BOB, "one", operation="1")
    step(mac, BOB, "handled")
    mac.talk.recall(ANN, old.id, operation="away")
    mac.talk.send(ANN, BOB, "two", operation="2")
    step(mac, BOB, "handled")
    if again:
        getattr(mac, again)()
    mac.talk.recall(ANN, old.id, operation="back", recalled=False)
    assert mac.talk.updates(BOB) == ()
    assert states(mac, ANN, BOB) == [("read",), ("read",)]


def test_a_message_restored_before_done_is_not_settled(devices) -> None:
    mac, _ = devices
    away = mac.talk.send(ANN, BOB, "away", operation="1")
    mac.talk.send(ANN, BOB, "last", operation="2")
    mac.talk.recall(ANN, away.id, operation="3")
    waiting = mac.talk.updates(BOB)
    assert texts(waiting) == ["last"]
    mac.restart()
    mac.talk.recall(ANN, away.id, operation="4", recalled=False)
    mac.talk.done(BOB, waiting[0].position, operation="read")
    assert texts(mac.talk.updates(BOB)) == ["away"]


def test_another_query_with_a_limit_settles_nothing(devices) -> None:
    mac, _ = devices
    sent = {text: mac.talk.send(ANN, BOB, text, operation=text) for text in ("first", "away", "last")}
    mac.talk.recall(ANN, sent["away"].id, operation="1")
    waiting = mac.talk.updates(BOB)
    assert texts(waiting) == ["first", "last"]
    mac.talk.recall(ANN, sent["away"].id, operation="2", recalled=False)
    assert texts(mac.talk.updates(BOB, limit=1)) == ["first"]
    mac.talk.done(BOB, waiting[1].position, operation="read")
    assert "away" in texts(mac.talk.updates(BOB))
    assert texts(mac.talk.updates(BOB)) == ["first", "away"]


def test_a_repeat_after_a_failure_settles_the_same_messages(devices, monkeypatch) -> None:
    mac, _ = devices
    sent = {text: mac.talk.send(ANN, BOB, text, operation=text) for text in ("a", "c", "last")}
    for text in "ac":
        mac.talk.recall(ANN, sent[text].id, operation=f"away {text}")
    position = mac.talk.updates(BOB)[0].position
    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "advance", fail_index)
        with pytest.raises(Unavailable):
            mac.talk.done(BOB, position, operation="read")
    for text in "ac":
        mac.talk.recall(ANN, sent[text].id, operation=f"back {text}", recalled=False)
    assert texts(mac.talk.updates(BOB, limit=1)) == ["a"]
    mac.talk.done(BOB, position, operation="read")
    assert texts(mac.talk.updates(BOB)) == ["a", "c"]


def test_what_is_done_after_a_missing_number_is_not_given_again(devices, monkeypatch) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "own", operation="1").conversation
    raw_message(mac, name, "one", 1)
    raw_message(mac, name, "three", 3, at=5_002)
    step(mac, BOB, "handled")
    step(mac, BOB, "handled")
    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "advance", fail_index)
        with pytest.raises(Unavailable):
            step(mac, BOB, "handled")
    for again in (mac.restart, mac.lose_index):
        again()
        assert mac.talk.updates(BOB) == ()
    assert progress(mac, name)[0]["apart"] == ["entry.three"]
    raw_message(mac, name, "two", 2)
    assert texts(mac.talk.updates(BOB)) == ["two"]
    settle(mac, BOB)
    assert (progress(mac, name)[0]["apart"], progress(mac, name)[0]["handled"]["far"]) == ([], 3)


def test_the_set_of_positions_is_checked_before_anything_changes(devices) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, GROUP, "to all", operation="1").conversation
    for text in ("one", "two"):
        mac.talk.send(ANN, GROUP, text, operation=text, mentions=[HELPER])
    mac.talk.send(ANN, HELPER, "elsewhere", operation="2")
    others = mac.talk.updates(BOB, name)[0].position
    one, two = (each.position for each in mac.talk.updates(HELPER, name))
    elsewhere = mac.talk.updates(HELPER)[-1].position
    for wrong in ([one, others], [one, "1.wrong"], [one, elsewhere], [], [one, ""]):
        with pytest.raises(NotFound if wrong in ([one, others], [one, "1.wrong"]) else InvalidContent):
            mac.talk.done(HELPER, wrong, operation="x")
    with pytest.raises(InvalidContent):
        mac.talk.done(HELPER, [one, two], operation="x", state="working")
    assert progress(mac, name) == []
    first = mac.talk.done(HELPER, [two, one, two], operation="x")
    before = progress(mac, name)
    assert mac.talk.done(HELPER, [one, two], operation="x") == first
    mac.talk.done(HELPER, one, operation="again")
    assert (progress(mac, name), texts(mac.talk.updates(HELPER))) == (before, ["elsewhere"])


def test_what_was_started_does_not_use_up_the_limit(devices) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    for text in ("one", "two"):
        mac.talk.send(ANN, HELPER, text, operation=text)
        step(mac, HELPER, "working", at=-1)
    mac.pull(pc, name)
    waiting = mac.talk.updates(HELPER, limit=1, started=False)
    assert [bool(each.interrupted) for each in waiting] == [True]
    assert mac.talk.updates(HELPER, id=waiting[0].id) == waiting
    for operation in ("noted", "noted again"):
        mac.talk.done(HELPER, waiting[0].position, operation=operation)
        assert mac.talk.updates(HELPER, id=waiting[0].id) == ()
    with pytest.raises(NotFound):
        mac.talk.updates(BOB, id=waiting[0].id)


def test_a_notice_whose_start_failed_is_not_started(devices, monkeypatch) -> None:
    mac, pc = devices
    name = interrupted(mac, pc)
    mac.pull(pc, name)
    for started in (False, True):
        with monkeypatch.context() as broken:
            broken.setattr(ArrivalIndex, "keep", fail_index)
            with pytest.raises(Unavailable):
                step(mac, HELPER, "working", operation="fails")
        assert [each.started for each in mac.talk.updates(HELPER)] == [started]
        step(mac, HELPER, "working", operation="start")
        assert [each.started for each in mac.talk.updates(HELPER)] == [True]


def meanwhile(monkeypatch, owner: type, method: str, act, *, before: bool) -> None:
    """Run ``act`` once, just before or just after the next call of a method."""

    original, acted = getattr(owner, method), []

    def call(self, *arguments):
        if before and not acted:
            acted.append(True)
            act()
        result = original(self, *arguments)
        if not acted:
            acted.append(True)
            act()
        return result

    monkeypatch.setattr(owner, method, call)


@pytest.mark.parametrize("by_id", [False, True])
@pytest.mark.parametrize("end", ["handled", "interrupted", "replied"])
def test_what_is_settled_during_a_query_is_not_given(devices, monkeypatch, end, by_id) -> None:
    mac, _ = devices
    sent = mac.talk.send(ANN, HELPER, "work", operation="1")
    position = mac.talk.updates(HELPER)[0].position
    if end != "replied":
        mac.talk.done(HELPER, position, operation="start", state="working")

    def settle_it() -> None:
        if end == "replied":
            mac.talk.send(HELPER, ANN, "answer", operation="end", reply_to=sent.id)
        else:
            mac.talk.done(HELPER, position, operation="end", state=end,
                          reason="agent-stopped" if end == "interrupted" else None)

    meanwhile(monkeypatch, Conversations, "_waiting", settle_it, before=False)
    assert mac.talk.updates(HELPER, id=sent.id if by_id else None) == ()


def test_what_is_passed_over_during_a_query_is_not_called_settled(devices, monkeypatch) -> None:
    mac, _ = devices
    first = mac.talk.send(ANN, HELPER, "first", operation="1")
    mac.talk.send(ANN, HELPER, "second", operation="2")
    position = mac.talk.updates(HELPER)[1].position
    meanwhile(monkeypatch, ArrivalIndex, "waiting",
              lambda: mac.talk.done(HELPER, position, operation="end"), before=True)
    assert texts(mac.talk.updates(HELPER, id=first.id)) == ["first"]


def test_being_done_with_one_restored_message_leaves_the_next(devices) -> None:
    mac, _ = devices
    sent = [mac.talk.send(ANN, BOB, text, operation=text) for text in ("one", "two", "three")]
    for each in sent[:2]:
        mac.talk.recall(ANN, each.id, operation=f"away {each.id}")
    step(mac, BOB, "handled")
    for each in sent[:2]:
        mac.talk.recall(ANN, each.id, operation=f"back {each.id}", recalled=False)
    assert texts(mac.talk.updates(BOB)) == ["one", "two"]
    step(mac, BOB, "handled")
    assert texts(mac.talk.updates(BOB)) == ["two"]


def test_a_started_message_that_is_recalled_can_still_be_ended(devices) -> None:
    mac, _ = devices
    sent = mac.talk.send(ANN, HELPER, "work", operation="1")
    step(mac, HELPER, "working")
    mac.talk.recall(ANN, sent.id, operation="away")
    mac.restart()
    assert [(each.id, each.started) for each in mac.talk.updates(HELPER)] == [(sent.id, True)]
    step(mac, HELPER, "interrupted", "mobe-restarted")
    assert mac.talk.updates(HELPER) == ()


def test_an_agent_on_another_device_starts_with_its_own_progress(devices) -> None:
    mac, pc = devices
    moved = HELPER.replace(":mac:", ":pc:")
    sent = mac.talk.send(ANN, HELPER, "to the mac", operation="1")
    step(mac, HELPER, "handled")
    pc.talk.send(BOB, moved, "elsewhere", operation="0")
    mac.talk.send(ANN, moved, "to the pc", operation="2")
    mac.talk.send(ANN, HELPER, "to the mac again", operation="3")
    seed(pc, mac, sent.conversation)
    assert texts(pc.talk.updates(moved, sent.conversation)) == ["to the pc"]
    assert texts(mac.talk.updates(HELPER)) == ["to the mac again"]
    assert [state.state for state in pc.talk.find(ANN, sent.id).message.states] == ["handled"]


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
    for call in (lambda: mac.talk.find(BOB, key), lambda: mac.talk.history(ANN, name, before=key)):
        with pytest.raises(NotFound):
            call()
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


class View:
    """One reader on one device, and what must be true for it; a notice counts as ``<message>!``."""

    def __init__(self, device: Device, reader: str) -> None:
        self.device, self.reader, self.agent = device, reader, reader != BOB
        self.held: dict[str, str] = {}
        self.notices: dict[str, str] = {}
        self.done: set[str] = set()
        self.started: set[str] = set()
        self.stopped: set[str] = set()
        self.failed: list[tuple[list[str], list[str], str]] = []

    def updates(self, limit: int = 500, started: bool = True) -> tuple:
        return self.device.talk.updates(self.reader, GROUP, limit=limit, started=started)

    def key(self, update) -> str:
        if not update.interrupted:
            return update.id
        assert self.notices.setdefault(update.message.id, update.id) == update.id
        return f"{update.message.id}!"

    def forget(self) -> None:
        self.started = {key for key in self.started if not key.endswith("!")}


class AnyOrder:
    """Random steps on two devices; ``mentions`` is what was sent to whom."""

    def __init__(self, devices, monkeypatch, seed: int) -> None:
        self.devices, self.patch, self.random = devices, monkeypatch, random.Random(seed)
        mac, pc = devices
        self.views = [View(mac, HELPER), View(mac, BOB), View(pc, WORKER), View(pc, BOB)]
        self.mentions: dict[str, list[str]] = {}
        self.count, self.log = 0, []
        self.far = self.random.sample(range(1, 7), 6)
        for device in devices:
            self.send(device)

    def name(self) -> str:
        self.count += 1
        return f"o{self.count}"

    def shown(self, device: Device) -> dict:
        return {each.id: each for each in device.talk.history(ANN, GROUP, limit=500)}

    def send(self, device: Device | None = None) -> None:
        device = device or self.random.choice(self.devices)
        to = [agent for agent in (HELPER, WORKER) if self.random.random() < 0.8]
        self.mentions[device.talk.send(ANN, GROUP, "x", operation=self.name(), mentions=to).id] = to

    def ask(self) -> None:
        sent = self.devices[0].talk.send(HELPER, GROUP, "x", operation=self.name(), mentions=[WORKER])
        self.mentions[sent.id] = [WORKER]

    def late(self) -> None:
        if self.far:
            n, both = self.far.pop(), [HELPER, WORKER]
            self.mentions[f"entry.far{n}"] = both
            self.random.choice(self.devices).raw(GROUP, f"entry.far{n}", json.dumps({
                "kind": "message", "by": ANN, "text": "x", "writer": "far", "n": n, "at": 5_000 + n, "mentions": both}))

    def recall(self) -> None:
        mac = self.devices[0]
        message = self.random.choice([each for each in self.shown(mac).values() if each.sender == ANN])
        mac.talk.recall(ANN, message.id, operation=self.name(), recalled=not message.recalled)

    def pull(self) -> None:
        here, there = self.random.sample(self.devices, 2)
        here.pull(there, GROUP)

    def look(self) -> None:
        view = self.random.choice(self.views)
        found = view.updates(self.random.randint(1, 4), self.random.random() < 0.5)
        view.held.update({view.key(each): each.position for each in found})

    def start(self) -> None:
        view = self.random.choice(self.views[::2])
        if found := view.updates(self.random.randint(1, 3), False):
            each = self.random.choice(found)
            key, broken = view.key(each), self.random.random() < 0.2
            assert key not in view.started
            with self.patch.context() as patch:
                if broken:
                    patch.setattr(ArrivalIndex, "keep", fail_index)
                try:
                    view.device.talk.done(view.reader, each.position, operation=self.name(), state="working")
                except Unavailable:
                    assert broken
            if not (broken and each.interrupted):
                view.started.add(key)
            view.held[key] = each.position

    def stop(self) -> None:
        view = self.random.choice(self.views[::2])
        if found := [each for each in view.updates() if each.started]:
            each = self.random.choice(found)
            view.device.talk.done(
                view.reader, each.position, operation=self.name(), state="interrupted", reason="agent-stopped")
            if not each.interrupted:
                view.stopped.add(each.id)

    def finish(self) -> None:
        view = self.random.choice(self.views)
        if view.held:
            ids = self.random.sample(sorted(view.held), self.random.randint(1, len(view.held)))
            fault = self.random.choice((None, None, "index", "store"))
            self.end(view, ids, [view.held[id] for id in ids], self.name(), fault)

    def repeat(self) -> None:
        if waiting := [view for view in self.views if view.failed]:
            view = self.random.choice(waiting)
            self.end(view, *view.failed.pop(), None)

    def end(self, view: View, ids: list[str], positions: list[str], operation: str, fault: str | None) -> None:
        with self.patch.context() as broken:
            if fault == "index":
                broken.setattr(ArrivalIndex, "advance", fail_index)
            elif fault == "store":
                broken.setattr(view.device.node.fs, "put_entry", fail_store)
            try:
                view.device.talk.done(view.reader, positions, operation=operation)
            except Unavailable:
                assert fault
                view.failed.append((ids, positions, operation))
                if fault == "store":
                    return
        view.done.update(ids)

    def refuse(self) -> None:
        helper, person = self.views[:2]
        wrong = [person.held[id] for id in person.held if HELPER not in self.mentions[id]] or ["1.wrong"]
        with pytest.raises(NotFound):
            helper.device.talk.done(HELPER, [*helper.held.values(), wrong[0]], operation=self.name())

    def restart(self) -> None:
        device = self.random.choice(self.devices)
        device.restart()
        for view in self.views:
            if view.device is device:
                view.forget()

    def lose(self) -> None:
        device = self.random.choice(self.devices)
        device.lose_index()
        for view in self.views:
            if view.device is device:
                for position in list(view.held.values())[:1]:
                    with pytest.raises(NotFound):
                        device.talk.done(view.reader, position, operation=self.name())
                view.held, view.failed = {}, []
                view.forget()

    def check(self, views: list[View]) -> None:
        for view in views:
            shown, ended = self.shown(view.device), view.done | view.stopped
            waiting = {view.key(each): each.started for each in view.updates()}
            notices = {
                f"{id}!" for id, message in shown.items() if message.sender == view.reader
                and any(state.state == "interrupted" for state in message.states)
            }
            assert set(waiting) == (notices - ended) | {
                id for id, message in shown.items()
                if id not in ended and (not view.agent or view.reader in self.mentions[id])
                and (id in view.started or not message.recalled)
            }, view.reader
            assert {id for id, started in waiting.items() if started} == view.started - ended
            handled = {
                id for id, message in shown.items() for state in message.states
                if (state.agent, state.state) == (view.reader, "handled")
            }
            assert handled <= view.done

    def play(self, steps: int) -> None:
        actions = (self.send, self.ask, self.late, self.recall, self.recall, self.pull, self.look, self.look,
                   self.start, self.stop, self.finish, self.finish, self.repeat, self.refuse, self.restart, self.lose)
        for _ in range(steps):
            action = self.random.choice(actions)
            self.log.append(action.__name__)
            action()
            self.check([self.random.choice(self.views)])
        self.check(self.views)


@pytest.mark.parametrize("seed", range(24))
def test_only_what_was_named_is_settled_in_any_order(devices, monkeypatch, seed) -> None:
    order = AnyOrder(devices, monkeypatch, seed)
    try:
        order.play(25)
    except BaseException:
        print(f"seed {seed}: {' '.join(order.log)}")
        raise
