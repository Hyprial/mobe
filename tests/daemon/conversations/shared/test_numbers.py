"""Every message carries its writer and that writer's number (#2636)."""

from __future__ import annotations

import json
import threading

import pytest

from mobe.core.domain.messaging.conversations.interface import (
    InvalidContent,
    OutcomeUnknown,
    Unavailable,
    open_conversations,
)
from mobe.core.domain.messaging.conversations.shared.index import ArrivalIndex
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from tests.daemon.conversations.shared.shared_support import ANN, BOB, HELPER, Device, Placement
from tests.daemon.orgfs.coordinator.support import Node


@pytest.fixture
def devices(tmp_path):
    made = [Device(tmp_path, "mac"), Device(tmp_path, "pc")]
    yield made
    for device in made:
        device.close()


def numbers(device: Device, conversation: str) -> dict[str, dict[int, str]]:
    """Text by number, for each writer."""

    found: dict[str, dict[int, str]] = {}
    for entry in device.stored(conversation):
        if entry["kind"] == "message":
            texts = found.setdefault(entry["writer"], {})
            assert entry["n"] not in texts
            texts[entry["n"]] = entry["text"]
    return found


def test_each_device_numbers_its_own_messages_whoever_the_author_is(devices) -> None:
    mac, pc = devices
    name = mac.talk.send(ANN, BOB, "m1", operation="1").conversation
    mac.talk.send(BOB, ANN, "m2", operation="1")
    pc.talk.send(ANN, BOB, "p1", operation="1")
    mac.pull(pc, name)
    pc.pull(mac, name)
    mac.talk.send(ANN, BOB, "m3", operation="3")
    other = mac.talk.send(ANN, HELPER, "elsewhere", operation="4").conversation
    found = numbers(mac, name)
    assert sorted(found.values(), key=len) == [{1: "p1"}, {1: "m1", 2: "m2", 3: "m3"}]
    assert list(numbers(mac, other).values()) == [{1: "elsewhere"}]
    writers = [*found, *numbers(mac, other)]
    assert len(set(writers)) == 3 and not {"mac", "pc"} & set(writers)


@pytest.mark.parametrize("again", ["restart", "lose_index"])
def test_numbers_go_on_and_a_repeated_operation_keeps_its_own(devices, again) -> None:
    mac, _ = devices
    for text in ("one", "two"):
        name = mac.talk.send(ANN, BOB, text, operation=text).conversation
    getattr(mac, again)()
    mac.talk.send(ANN, BOB, "one", operation="one")
    mac.talk.send(ANN, BOB, "three", operation="three")
    mac.talk.edit(ANN, mac.talk.find(ANN, "one").message.id, "one!", operation="edit")
    mac.talk.send(ANN, BOB, "four", operation="four")
    assert list(numbers(mac, name).values()) == [{1: "one", 2: "two", 3: "three", 4: "four"}]


def test_sends_at_once_leave_no_gap_and_no_repeat(devices) -> None:
    mac, _ = devices
    failures: list[BaseException] = []

    def send(thread: int) -> None:
        try:
            for index in range(20):
                mac.talk.send(ANN, BOB, f"{thread}.{index}", operation=f"{thread}.{index}")
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=send, args=(thread,), daemon=True) for thread in range(3)]
    [thread.start() for thread in threads]
    [thread.join(60) for thread in threads]
    assert failures == []
    name = mac.talk.history(ANN, BOB)[0].conversation
    assert [sorted(found) for found in numbers(mac, name).values()] == [list(range(1, 61))]


@pytest.mark.parametrize("saved", [False, True])
def test_a_failed_write_leaves_no_gap(devices, monkeypatch, saved) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "one", operation="1").conversation
    put = mac.node.fs.put_entry

    def fail(*arguments, **options):
        if saved:
            put(*arguments, **options)
            raise OrgFsError("SUBMIT_OUTCOME_UNKNOWN", {"commitState": "unknown"})
        raise OrgFsError("unavailable", {})

    with monkeypatch.context() as broken:
        broken.setattr(mac.node.fs, "put_entry", fail)
        with pytest.raises(OutcomeUnknown if saved else Unavailable):
            mac.talk.send(ANN, BOB, "two", operation="2")
    mac.talk.send(ANN, BOB, "three", operation="3")
    expected = {1: "one", 2: "two", 3: "three"} if saved else {1: "one", 2: "three"}
    assert list(numbers(mac, name).values()) == [expected]
    assert mac.talk.send(ANN, BOB, "two", operation="2").state == "saved"
    assert sorted(*numbers(mac, name).values()) == [1, 2, 3]


def test_numbers_go_on_while_the_index_cannot_be_written(devices, monkeypatch) -> None:
    import sqlite3

    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "one", operation="1").conversation

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "add", fail)
        mac.talk.send(ANN, BOB, "two", operation="2")
        mac.talk.send(ANN, BOB, "three", operation="3")
    mac.restart()
    mac.talk.send(ANN, BOB, "four", operation="4")
    assert list(numbers(mac, name).values()) == [{1: "one", 2: "two", 3: "three", 4: "four"}]


def test_two_readers_that_find_the_same_message_tell_of_it_once(devices, monkeypatch) -> None:
    mac, _ = devices
    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "add", lambda self, file, rows: [])
        mac.talk.send(ANN, BOB, "one", operation="1")
    mac.restart()
    told: list[str] = []
    mac.talk.watch(told.append)
    both, missing = threading.Barrier(2), ArrivalIndex.missing

    def together(self, file, keys):
        found = missing(self, file, keys)
        both.wait(10)
        return found

    monkeypatch.setattr(ArrivalIndex, "missing", together)
    threads = [threading.Thread(target=mac.talk.updates, args=(BOB,), daemon=True) for _ in range(2)]
    [thread.start() for thread in threads]
    [thread.join(30) for thread in threads]
    assert len(told) == 1


def test_a_repeated_send_after_switching_home_space_keeps_its_number(tmp_path) -> None:
    node = Node("user:mac", "mac")
    try:
        lower, higher = sorted(node.fs.create_space(name).space_id for name in ("home-a", "home-b"))
        spaces = [higher]

        class Homes(Placement):
            def read_spaces(self, fs, authority):
                return tuple(spaces)

            def write_space(self, authority):
                return min(spaces)

        now = 1_000

        def clock() -> int:
            nonlocal now
            now += 1
            return now

        talk, close = open_conversations(Homes(node.fs, higher), tmp_path / "mac.sqlite3", device="mac", clock_ms=clock)
        try:
            first = talk.send(ANN, BOB, "one", operation="1")
            talk.send(ANN, BOB, "two", operation="2")
            spaces.append(lower)
            assert talk.send(ANN, BOB, "one", operation="1") == first
            with pytest.raises(InvalidContent):
                talk.send(ANN, BOB, "other", operation="1")
            talk.send(ANN, BOB, "three", operation="3")
            path = f"conversations/{first.conversation}.conversation"
            merged: dict[str, str] = {}
            for space in (higher, lower):
                merged.update(node.fs.read_entries(space, path, node.fs.entry_keys(space, path)))
            numbered = {entry["n"]: entry["text"] for entry in (json.loads(raw) for raw in merged.values())}
            assert numbered == {1: "one", 2: "two", 3: "three"}
            assert node.fs.read_entries(lower, path, (first.id,)) == {}
        finally:
            close()
    finally:
        node.close()
