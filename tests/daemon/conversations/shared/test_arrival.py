"""New content on a device: every entry once, in the order it arrived (#2636, rule 5)."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.conversations import OwnerHomePlacement
from mobe.core.domain.messaging.conversations.interface import (
    InvalidContent,
    NotFound,
    open_conversations,
)
from mobe.core.domain.messaging.conversations.shared.index import ArrivalIndex
from mobe.core.domain.messaging.conversations.shared import entries
from tests.daemon.conversations.shared.shared_support import ANN, BOB, Device, texts
from tests.daemon.conversations.two_node.support import (
    announce_until_held,
    close as close_nodes,
    content_arrived,
    start_pair,
)


@pytest.fixture
def devices(tmp_path):
    made = [Device(tmp_path, "mac"), Device(tmp_path, "pc")]
    yield made
    for device in made:
        device.close()


def take(device: Device, reader: str) -> list[str]:
    """Process everything new, the way a reader does."""

    waiting = device.talk.updates(reader)
    if waiting:
        device.talk.done(reader, waiting[-1].position, operation=waiting[-1].position)
    return texts(waiting)


def test_a_restart_keeps_order_and_position(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, BOB, "one", operation="1")
    assert take(mac, BOB) == ["one"]
    mac.talk.send(ANN, BOB, "two", operation="2")
    mac.restart()
    assert take(mac, BOB) == ["two"]
    mac.restart()
    assert take(mac, BOB) == []


def test_a_crash_after_the_file_and_before_the_index(devices, monkeypatch) -> None:
    mac, _ = devices
    mac.talk.send(ANN, BOB, "one", operation="1")
    assert take(mac, BOB) == ["one"]
    monkeypatch.setattr(ArrivalIndex, "add", lambda self, file, rows: None)
    mac.talk.send(ANN, BOB, "two", operation="2")
    assert take(mac, BOB) == []
    monkeypatch.undo()
    mac.restart()
    assert mac.talk.send(ANN, BOB, "two", operation="2").state == "saved"
    assert take(mac, BOB) == ["two"]
    assert take(mac, BOB) == []


def test_a_crash_before_done_repeats_and_after_done_does_not(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, BOB, "one", operation="1")
    waiting = mac.talk.updates(BOB)
    mac.restart()
    assert mac.talk.updates(BOB) == waiting
    mac.talk.done(BOB, waiting[0].position, operation="1")
    mac.restart()
    assert mac.talk.updates(BOB) == ()


def test_everyone_is_told_only_after_the_arrival_is_on_disk(devices) -> None:
    import sqlite3

    mac, pc = devices
    name = mac.talk.send(ANN, BOB, "here", operation="1").conversation
    pc.talk.send(ANN, BOB, "there", operation="2")
    on_disk: list[int] = []

    def count(conversation: str) -> None:
        other = sqlite3.connect(mac.path / "mac.sqlite3")
        on_disk.append(other.execute("SELECT count(*) FROM entries").fetchone()[0])
        other.close()

    mac.talk.watch(count)
    mac.pull(pc, name)
    mac.talk.send(ANN, BOB, "again", operation="3")
    assert on_disk == [2, 3]


def test_what_a_crash_left_unrecorded_is_told_after_the_restart(devices, monkeypatch) -> None:
    mac, _ = devices
    mac.talk.send(ANN, BOB, "one", operation="1")
    monkeypatch.setattr(ArrivalIndex, "add", lambda self, file, rows: None)
    name = mac.talk.send(ANN, BOB, "two", operation="2").conversation
    monkeypatch.undo()
    mac.restart()
    told: list[str] = []
    mac.talk.watch(told.append)
    assert texts(mac.talk.updates(BOB)) == ["one", "two"]
    mac.talk.updates(BOB)
    assert told == [name]


def test_an_old_index_repeats_only_what_was_not_replied_to(devices) -> None:
    import shutil

    mac, _ = devices
    mac.talk.send(ANN, BOB, "before", operation="1")
    assert take(mac, BOB) == ["before"]
    mac._close()
    shutil.copy(mac.path / "mac.sqlite3", mac.path / "backup")
    mac._start()
    replied = mac.talk.send(ANN, BOB, "replied to", operation="2")
    mac.talk.send(BOB, ANN, "answer", operation="1", reply_to=replied.id)
    mac.talk.send(ANN, BOB, "only read", operation="3")
    assert take(mac, BOB) == ["only read"]
    mac._close()
    shutil.copy(mac.path / "backup", mac.path / "mac.sqlite3")
    mac._start()
    assert take(mac, BOB) == ["only read"]


def test_a_lost_index_repeats_what_was_done_without_a_reply_and_misses_nothing(devices) -> None:
    mac, _ = devices
    replied = mac.talk.send(ANN, BOB, "replied to", operation="1")
    mac.talk.send(BOB, ANN, "answer", operation="1", reply_to=replied.id)
    mac.talk.send(ANN, BOB, "only read", operation="2")
    assert take(mac, BOB) == ["only read"]
    mac.talk.send(ANN, BOB, "not read yet", operation="3")
    assert texts(mac.talk.updates(BOB)) == ["not read yet"]
    mac.lose_index()
    assert take(mac, BOB) == ["only read", "not read yet"]
    assert take(mac, BOB) == []


def test_unfinished_work_goes_on_after_a_restart_and_is_not_news(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, BOB, "one", operation="1")
    position = mac.talk.updates(BOB)[0].position
    mac.restart()
    told: list[str] = []
    mac.talk.watch(told.append)
    waiting = mac.talk.updates(BOB)
    assert (texts(waiting), waiting[0].position, told) == (["one"], position, [])
    mac.talk.done(BOB, position, operation="done")
    mac.restart()
    assert mac.talk.updates(BOB) == ()


def test_a_late_message_with_an_old_time_is_new(devices) -> None:
    mac, pc = devices
    pc.now = 5
    old = pc.talk.send(ANN, BOB, "written long ago", operation="old")
    mac.talk.send(ANN, BOB, "today", operation="1")
    assert take(mac, BOB) == ["today"]
    mac.pull(pc, old.conversation)
    assert take(mac, BOB) == ["written long ago"]
    assert texts(mac.talk.history(BOB, ANN)) == ["written long ago", "today"]


def test_two_copies_made_separately_agree_and_report_each_entry_once(devices) -> None:
    mac, pc = devices
    name = mac.talk.send(ANN, BOB, "mac 1", operation="m1").conversation
    pc.talk.send(ANN, BOB, "pc 1", operation="p1")
    seen = {device.name: take(device, BOB) for device in devices}
    for _ in range(2):
        mac.pull(pc, name)
        pc.pull(mac, name)
        for device in devices:
            seen[device.name] += take(device, BOB)
    mac.talk.send(ANN, BOB, "mac 2", operation="m2")
    pc.pull(mac, name)
    for device in devices:
        seen[device.name] += take(device, BOB)
    assert sorted(seen["mac"]) == sorted(seen["pc"]) == ["mac 1", "mac 2", "pc 1"]
    assert mac.talk.history(ANN, name) == pc.talk.history(ANN, name)


def test_the_same_operation_on_two_offline_devices_is_two_messages(devices) -> None:
    mac, pc = devices
    first = mac.talk.send(ANN, BOB, "from the mac", operation="same")
    second = pc.talk.send(ANN, BOB, "from the pc", operation="same")
    assert first.id != second.id
    mac.pull(pc, first.conversation)
    pc.pull(mac, first.conversation)
    for device, own, text in ((mac, first, "from the mac"), (pc, second, "from the pc")):
        assert sorted(texts(device.talk.history(ANN, BOB))) == ["from the mac", "from the pc"]
        assert sorted(take(device, BOB)) == ["from the mac", "from the pc"]
        assert device.talk.send(ANN, BOB, text, operation="same") == own
        assert device.talk.find(ANN, "same").message.id == own.id
        with pytest.raises(InvalidContent, match="the operation ID was used for other content"):
            device.talk.send(ANN, BOB, "something else", operation="same")
        assert len(device.talk.history(ANN, BOB)) == 2


def test_two_threads_append_at_once(devices) -> None:
    mac, _ = devices
    ready, failures = threading.Barrier(3), []

    def append(name: str) -> None:
        try:
            ready.wait()
            for index in range(25):
                mac.talk.send(ANN, BOB, f"{name}{index}", operation=f"{name}{index}")
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=append, args=(name,)) for name in "ab"]
    [thread.start() for thread in threads]
    ready.wait()
    seen: list[str] = []
    while any(thread.is_alive() for thread in threads):
        seen += take(mac, BOB)
    [thread.join(60) for thread in threads]
    seen += take(mac, BOB)
    assert failures == []
    assert len(seen) == len(set(seen)) == 50
    for name in "ab":
        assert [text for text in seen if text.startswith(name)] == [f"{name}{index}" for index in range(25)]


def test_a_position_of_a_lost_index_is_refused_and_nothing_is_skipped(devices) -> None:
    mac, _ = devices
    mac.talk.send(ANN, BOB, "one", operation="1")
    mac.talk.send(ANN, BOB, "two", operation="2")
    position = mac.talk.updates(BOB)[1].position
    mac.lose_index()
    with pytest.raises(NotFound):
        mac.talk.done(BOB, position, operation="1")
    assert take(mac, BOB) == ["one", "two"]


def test_an_entry_a_later_version_can_read_becomes_new(devices, monkeypatch) -> None:
    mac, _ = devices
    name = mac.talk.send(ANN, BOB, "one", operation="1").conversation
    with monkeypatch.context() as older:
        older.setattr(entries, "_FIELDS", {})
        mac.talk.send(ANN, BOB, "two", operation="2")
        assert take(mac, BOB) == []
    mac.restart()
    assert texts(mac.talk.history(BOB, name)) == ["one", "two"]
    assert take(mac, BOB) == ["one", "two"]


def test_the_first_use_reads_only_values_it_has_not_seen(devices, monkeypatch) -> None:
    mac, _ = devices
    for index in range(20):
        mac.talk.send(ANN, BOB, str(index), operation=str(index))
    mac.restart()
    asked: list[int] = []
    read = mac.talk._files.read

    def counted(name, keys):
        asked.append(len(tuple(keys)))
        return read(name, keys)

    monkeypatch.setattr(mac.talk._files, "read", counted)
    assert texts(mac.talk.history(BOB, ANN, limit=2)) == ["18", "19"]
    assert max(asked) == 2


class _Homes:
    """Two nodes with separate owner homes and independently opened conversation services."""

    def __init__(self, path, *, same_device: bool = False) -> None:
        self.path, self.same_device = path, same_device
        _, self.source, self.reader_node = start_pair(path)
        self.writer, self._close_writer = self._open(self.source, "writer")
        self.reader, self._close_reader = self._open(self.reader_node, "reader")

    def _open(self, node, label: str):
        at = 1_000 if label == "writer" or self.same_device else 2_000
        device = "shared" if self.same_device else node.node_id
        placement = OwnerHomePlacement(SimpleNamespace(), fs=node.fs)
        return open_conversations(
            placement,
            self.path / f"{label}.sqlite3",
            device=device,
            clock_ms=lambda: at,
        )

    def join(self) -> None:
        source = self.source.write_space()
        reader = self.reader_node.write_space()
        assert source is not None and reader is not None and source != reader
        announce_until_held(self.source, source, self.reader_node)
        self.reader_node.fs.join(source)
        content_arrived(self.reader_node, source)

    def restart_reader(self) -> None:
        self._close_reader()
        self.reader, self._close_reader = self._open(self.reader_node, "reader")

    def close(self) -> None:
        try:
            self._close_reader()
            self._close_writer()
        finally:
            close_nodes(self.reader_node, self.source)


@pytest.fixture
def make_homes(tmp_path):
    made = []

    def make(*, same_device: bool = False) -> _Homes:
        homes = _Homes(tmp_path, same_device=same_device)
        made.append(homes)
        return homes

    yield make
    for homes in made:
        homes.close()


def test_an_existing_message_appears_as_soon_as_its_second_home_joins(
    make_homes,
) -> None:
    homes = make_homes()
    old = homes.writer.send(ANN, BOB, "old", operation="old")
    first = homes.reader.send(ANN, BOB, "first", operation="first")
    assert old.conversation == first.conversation
    name = first.conversation
    assert texts(homes.reader.history(BOB, name)) == ["first"]
    told: list[str] = []
    homes.reader.watch(told.append)
    changes = homes.reader._changes.get(name, 0)
    assert len(homes.reader_node.homes()) == 1

    homes.join()
    assert homes.reader._changes.get(name, 0) == changes

    assert texts(homes.reader.history(BOB, name)) == ["old", "first"]
    assert texts(homes.reader.updates(BOB, name)) == ["first", "old"]
    assert told == [name]


def test_reopening_reads_an_existing_message_from_the_joined_second_home(
    make_homes,
) -> None:
    homes = make_homes()
    homes.writer.send(ANN, BOB, "old", operation="old")
    first = homes.reader.send(ANN, BOB, "first", operation="first")
    assert texts(homes.reader.history(BOB, first.conversation)) == ["first"]
    homes.join()

    homes.restart_reader()

    assert texts(homes.reader.history(BOB, first.conversation)) == ["old", "first"]
    assert texts(homes.reader.updates(BOB, first.conversation)) == ["first", "old"]


def test_the_same_message_in_two_homes_is_merged_once(make_homes) -> None:
    homes = make_homes(same_device=True)
    source = homes.writer.send(ANN, BOB, "shared", operation="same")
    reader = homes.reader.send(ANN, BOB, "shared", operation="same")
    assert source == reader
    homes.join()

    homes.restart_reader()

    assert texts(homes.reader.history(BOB, reader.conversation)) == ["shared"]
    assert texts(homes.reader.updates(BOB, reader.conversation)) == ["shared"]
