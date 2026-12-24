"""What the nine verbs of the conversation interface promise (#2636)."""

from __future__ import annotations

import inspect
import sqlite3
import threading

import pytest

from mobe.core.domain.messaging.conversations import interface
from mobe.core.domain.messaging.conversations.interface import (
    InvalidContent,
    NotAllowed,
    NotFound,
    OutcomeUnknown,
    Unavailable,
    Unknown,
)
from mobe.core.domain.messaging.conversations.keys import direct_key
from mobe.core.domain.messaging.conversations.read import row_conversation
from mobe.core.domain.messaging.conversations.record.contracts import conversation_cell_id
from mobe.core.domain.messaging.conversations.shared import entries
from mobe.core.domain.messaging.conversations.shared.index import ArrivalIndex
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.runtime.ports import StorageError
from tests.daemon.conversations.shared.shared_support import ANN, BOB, GROUP, HELPER, Device, texts

VERBS = {"send", "edit", "recall", "mark", "history", "find", "updates", "done", "watch"}


@pytest.fixture
def device(tmp_path):
    made = Device(tmp_path, "mac")
    yield made
    made.close()


def test_the_public_names_are_the_interface_table() -> None:
    public = {name for name, _ in inspect.getmembers(interface.Conversations) if not name.startswith("_")}
    assert public == VERBS
    assert all(hasattr(interface, name) for name in interface.__all__)


def test_send_and_history_for_both_ends(device) -> None:
    first = device.talk.send(ANN, BOB, "hello", operation="1")
    second = device.talk.send(BOB, first.conversation, "hi", operation="1", reply_to=first.id)
    assert (first.state, first.conversation) == ("saved", second.conversation)
    for reader, name in ((ANN, BOB), (BOB, ANN), (ANN, first.conversation)):
        page = device.talk.history(reader, name)
        assert texts(page) == ["hello", "hi"]
        assert [(item.sender, item.to, item.reply_to) for item in page] == [
            (ANN, BOB, None), (BOB, ANN, first.id),
        ]


def test_only_the_two_ends_may_use_a_private_conversation(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    for call in (
        lambda: device.talk.history("user:u.eve", sent.conversation),
        lambda: device.talk.send("user:u.eve", sent.conversation, "x", operation="1"),
        lambda: device.talk.find("user:u.eve", sent.id),
        lambda: device.talk.mark("user:u.eve", sent.id, "like", operation="1"),
    ):
        with pytest.raises(NotAllowed):
            call()
    assert device.talk.updates("user:u.eve") == ()


def test_what_does_not_exist_is_not_found(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    for call in (
        lambda: device.talk.history(ANN, "user:u.nobody"),
        lambda: device.talk.history(ANN, "dc.unknown"),
        lambda: device.talk.history(ANN, "anything"),
        lambda: device.talk.history(ANN, BOB, before="entry.none"),
        lambda: device.talk.send(ANN, BOB, "x", operation="2", reply_to="entry.none"),
        lambda: device.talk.edit(ANN, "entry.none", "x", operation="2"),
        lambda: device.talk.find(ANN, "none"),
        lambda: device.talk.done(BOB, "1.wrong", operation="2"),
        lambda: device.talk.done("user:u.eve", device.talk.updates(BOB)[0].position, operation="2"),
        lambda: device.talk.done(ANN, device.talk.updates(BOB)[0].position, operation="2"),
        lambda: device.talk.done(BOB, "\u00b2.x", operation="2"),
    ):
        with pytest.raises(NotFound):
            call()
    assert texts(device.talk.history(ANN, sent.conversation)) == ["hello"]


def test_every_write_counts_once_per_operation(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="send")
    position = device.talk.updates(BOB)[0].position
    writes = {
        "send": lambda text: device.talk.send(ANN, BOB, text, operation="send"),
        "edit": lambda text: device.talk.edit(ANN, sent.id, text, operation="edit"),
        "recall": lambda text: device.talk.recall(ANN, sent.id, operation="recall", recalled=text != "hello"),
        "mark": lambda text: device.talk.mark(BOB, sent.id, text, operation="mark"),
    }
    for name, write in writes.items():
        assert write("hello") == write("hello"), name
        with pytest.raises(InvalidContent):
            write("other")
    assert device.talk.done(BOB, position, operation="done") == device.talk.done(BOB, position, operation="done")
    later = device.talk.send(ANN, BOB, "later", operation="later")
    with pytest.raises(InvalidContent):
        device.talk.done(BOB, device.talk.updates(BOB)[0].position, operation="done")
    with pytest.raises(InvalidContent):
        device.talk.send(ANN, HELPER, "hello", operation="send")
    with pytest.raises(InvalidContent):
        device.talk.edit(ANN, later.id, "hello", operation="send")
    with pytest.raises(InvalidContent):
        device.talk.mark(ANN, sent.id, "like", operation="send")
    with pytest.raises(InvalidContent):
        device.talk.send(BOB, ANN, "hello", operation="done")
    assert texts(device.talk.history(ANN, BOB)) == ["hello", "later"]


def test_operations_hold_without_the_local_index(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="send")
    device.lose_index()
    assert device.talk.send(ANN, BOB, "hello", operation="send") == sent
    with pytest.raises(InvalidContent):
        device.talk.send(ANN, BOB, "other", operation="send")
    assert texts(device.talk.history(ANN, BOB)) == ["hello"]


def test_an_operation_cannot_be_reused_in_another_conversation_after_losing_the_index(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="send")
    device.talk.mark(ANN, sent.id, "like", operation="marked")
    device.lose_index()
    device.restart()
    with pytest.raises(InvalidContent):
        device.talk.send(ANN, HELPER, "hello", operation="send")
    with pytest.raises(InvalidContent):
        device.talk.send(ANN, HELPER, "hello", operation="marked")
    with pytest.raises(NotFound):
        device.talk.history(ANN, HELPER)


@pytest.mark.parametrize("lost", [False, True])
def test_a_repeated_mark_does_not_undo_a_later_one(device, lost) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    device.talk.mark(BOB, sent.id, "like", operation="on")
    device.talk.mark(BOB, sent.id, "like", False, operation="off")
    if lost:
        device.lose_index()
    device.talk.mark(BOB, sent.id, "like", operation="on")
    assert device.talk.find(ANN, sent.id).message.marks == ()
    with pytest.raises(InvalidContent):
        device.talk.mark(BOB, sent.id, "like", operation="off")
    device.talk.mark(BOB, sent.id, "like", operation="on again")
    device.talk.mark(ANN, sent.id, "todo", operation="todo")
    assert device.talk.find(ANN, sent.id).message.marks == (("like", BOB), ("todo", ANN))


def test_a_mark_carries_a_bounded_number_of_operations(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    for index in range(entries.MARK_OPERATIONS + 5):
        device.talk.mark(BOB, sent.id, "like", index % 2 == 0, operation=f"m{index}")
    stored = [entry for entry in device.stored(sent.conversation) if entry["kind"] == "mark"]
    assert [len(entry["operations"]) for entry in stored] == [entries.MARK_OPERATIONS]
    device.lose_index()
    device.talk.mark(BOB, sent.id, "like", False, operation="m5")
    assert device.talk.find(ANN, sent.id).message.marks == (("like", BOB),)


def test_one_operation_used_by_two_threads_at_once_is_saved_once(device, monkeypatch) -> None:
    device.talk.send(ANN, BOB, "earlier", operation="0")
    device.talk.send(ANN, HELPER, "earlier", operation="00")
    ready, outcomes = threading.Barrier(2), []
    put = device.talk._files.put

    def slow(*arguments, **options) -> None:
        threading.Event().wait(0.1)
        put(*arguments, **options)

    monkeypatch.setattr(device.talk._files, "put", slow)

    def send(to: str) -> None:
        ready.wait(10)
        try:
            outcomes.append(device.talk.send(ANN, to, "hello", operation="same").state)
        except InvalidContent:
            outcomes.append("refused")

    threads = [threading.Thread(target=send, args=(to,), daemon=True) for to in (BOB, HELPER)]
    [thread.start() for thread in threads]
    [thread.join(30) for thread in threads]
    assert sorted(outcomes) == ["refused", "saved"]
    assert sorted(texts(device.talk.history(ANN, BOB)) + texts(device.talk.history(ANN, HELPER))) == [
        "earlier", "earlier", "hello"]


def test_bad_content_is_refused_and_saves_nothing(device) -> None:
    for text, operation in (("", "1"), ("  ", "1"), ("x", ""), ("\ud800", "1"), ("x" * (3 * 1024 * 1024), "1"), (None, "1")):
        with pytest.raises(InvalidContent):
            device.talk.send(ANN, BOB, text, operation=operation)
    with pytest.raises(NotFound):
        device.talk.history(ANN, BOB)


def test_the_author_edits_and_recalls_and_nobody_else(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    for change in (
        lambda: device.talk.edit(BOB, sent.id, "x", operation="2"),
        lambda: device.talk.recall(BOB, sent.id, operation="2"),
    ):
        with pytest.raises(NotAllowed):
            change()
    device.talk.edit(ANN, sent.id, "one", operation="2")
    device.now = 10
    device.talk.edit(ANN, sent.id, "two", operation="3")
    found = device.talk.find(BOB, sent.id)
    assert (found.message.text, [edit.text for edit in found.edits]) == ("two", ["hello", "one", "two"])
    device.talk.recall(ANN, sent.id, operation="4")
    found = device.talk.find(BOB, sent.id)
    assert (found.message.text, found.message.recalled, found.edits) == ("", True, ())
    assert device.talk.updates(BOB) == ()
    device.talk.recall(ANN, sent.id, operation="5", recalled=False)
    assert texts(device.talk.history(BOB, ANN)) == ["two"]


def test_a_forged_change_in_the_file_is_not_shown(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    device.raw(sent.conversation, "entry.forged", (
        '{"kind":"edit","target":"%s","text":"forged","by":"%s","at":9999}' % (sent.id, BOB)
    ))
    assert texts(device.talk.history(ANN, BOB)) == ["hello"]


def test_find_by_message_or_operation(device) -> None:
    sent = device.talk.send(ANN, BOB, "question", operation="ask")
    answer = device.talk.send(BOB, ANN, "answer", operation="tell", reply_to=sent.id)
    device.talk.edit(ANN, sent.id, "question?", operation="fix")
    for id in (sent.id, "ask", "fix"):
        found = device.talk.find(ANN, id)
        assert (found.message.text, texts(found.replies)) == ("question?", ["answer"])
    assert device.talk.find(ANN, answer.id).reply_to.id == sent.id
    with pytest.raises(NotFound):
        device.talk.find(BOB, "ask")
    device.talk.mark(BOB, sent.id, "like", operation="mine")
    device.talk.done(ANN, device.talk.updates(ANN)[0].position, operation="read")
    for _ in range(2):
        assert device.talk.find(BOB, "mine").message.id == sent.id
        for person, operation in ((ANN, "mine"), (ANN, "read")):
            with pytest.raises(NotFound):
                device.talk.find(person, operation)
        device.lose_index()


def test_history_pages(device) -> None:
    ids = [device.talk.send(ANN, BOB, str(index), operation=str(index)).id for index in range(7)]
    history = device.talk.history
    assert texts(history(BOB, ANN, limit=3)) == ["4", "5", "6"]
    assert texts(history(BOB, ANN, before=ids[4], limit=3)) == ["1", "2", "3"]
    assert texts(history(BOB, ANN, after=ids[4], limit=3)) == ["5", "6"]
    assert texts(history(BOB, ANN, after="", limit=2)) == ["0", "1"]


def test_updates_and_done(device) -> None:
    for index in range(4):
        device.talk.send(ANN, HELPER, str(index), operation=str(index))
    device.talk.send(HELPER, ANN, "own", operation="own")
    waiting = device.talk.updates(HELPER)
    assert texts(waiting) == ["0", "1", "2", "3"]
    assert texts(device.talk.updates(HELPER, limit=2)) == ["0", "1"]
    device.talk.done(HELPER, waiting[2].position, operation="a")
    assert texts(device.talk.updates(HELPER)) == ["0", "1", "3"]
    device.talk.done(HELPER, [waiting[3].position, waiting[0].position], operation="b")
    assert texts(device.talk.updates(HELPER)) == ["1"]
    assert texts(device.talk.updates(ANN)) == ["own"]


def test_done_in_one_conversation_leaves_the_others(device) -> None:
    device.talk.send(ANN, HELPER, "from ann", operation="1")
    device.talk.send(BOB, HELPER, "from bob", operation="1")
    waiting = device.talk.updates(HELPER)
    device.talk.done(HELPER, waiting[1].position, operation="1")
    assert texts(device.talk.updates(HELPER)) == ["from ann"]


def test_in_a_group_an_agent_gets_only_what_mentions_it(device) -> None:
    device.talk.send(ANN, GROUP, "to all", operation="1")
    device.talk.send(ANN, GROUP, "to you", operation="2", mentions=[HELPER, HELPER])
    assert texts(device.talk.updates(HELPER)) == ["to you"]
    assert texts(device.talk.updates(BOB)) == ["to all", "to you"]
    assert device.talk.history(BOB, GROUP)[1].mentions == (HELPER,)


def test_only_the_device_an_agent_address_names_has_it_to_handle(device) -> None:
    elsewhere = HELPER.replace(":mac:", ":pc:")
    device.talk.send(ANN, HELPER, "private", operation="1")
    device.talk.send(ANN, GROUP, "group", operation="2", mentions=[HELPER])
    assert device.talk.updates(elsewhere) == ()
    assert texts(device.talk.history(elsewhere, ANN)) == ["private"]
    assert texts(device.talk.updates(HELPER)) == ["private", "group"]
    with pytest.raises(InvalidContent):
        device.talk.send(ANN, GROUP, "no device", operation="3", mentions=["a." + "h" * 26])


def test_a_message_the_reader_replied_to_is_handled(device) -> None:
    first = device.talk.send(ANN, HELPER, "one", operation="1")
    device.talk.send(ANN, HELPER, "two", operation="2")
    device.talk.send(ANN, HELPER, "three", operation="3", reply_to=first.id)
    assert texts(device.talk.updates(HELPER)) == ["one", "two", "three"]
    device.talk.send(HELPER, ANN, "done with one", operation="1", reply_to=first.id)
    assert texts(device.talk.updates(HELPER)) == ["two", "three"]


def old_id(sender: str, recipient: str, conversation: str) -> str:
    """The ``c.`` id the page derives for a private conversation on this device."""

    thread, _ = row_conversation(sender, recipient, None, direct_key)
    return conversation_cell_id("user:home", thread, conversation)


@pytest.mark.parametrize("other", [BOB, HELPER])
def test_an_old_id_names_the_conversation_also_after_a_restart(device, other) -> None:
    sent = device.talk.send(ANN, other, "hello", operation="1")
    old = old_id(ANN, other, sent.conversation)
    assert old == old_id(other, ANN, sent.conversation)
    assert texts(device.talk.history(other, old)) == ["hello"]
    device.restart()
    assert texts(device.talk.history(ANN, old)) == ["hello"]
    assert device.talk.send(ANN, old, "more", operation="2").conversation == sent.conversation
    assert [message.to for message in device.talk.history(ANN, old)] == [other, other]
    assert texts(device.talk.updates(other, old)) == ["hello", "more"]


def test_an_old_id_works_for_a_file_without_its_row(device) -> None:
    sent = device.talk.send(ANN, BOB, "from before", operation="1")
    device._close()
    with sqlite3.connect(device.path / "mac.sqlite3") as database:
        assert database.execute("DELETE FROM old_ids").rowcount == 1
    database.close()
    device._start()
    assert texts(device.talk.history(BOB, old_id(ANN, BOB, sent.conversation))) == ["from before"]


def test_an_old_id_is_no_way_in_and_its_origin_stays_out_of_errors(device) -> None:
    sent = device.talk.send(ANN, BOB, "private", operation="1")
    old = old_id(ANN, BOB, sent.conversation)
    unknown = old_id(ANN, HELPER, sent.conversation)
    for person, name, failure in ((HELPER, old, NotAllowed), (ANN, unknown, NotFound)):
        with pytest.raises(failure) as refused:
            device.talk.history(person, name)
        assert "user:home" not in str(refused.value) and name not in str(refused.value)


def test_a_missed_old_id_does_not_undo_a_saved_message(device, monkeypatch) -> None:
    told: list[str] = []
    device.talk.watch(told.append)

    def fail(*arguments) -> None:
        raise sqlite3.OperationalError("disk is full")

    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "link", fail)
        sent = device.talk.send(ANN, BOB, "hello", operation="1")
        assert (sent.state, set(told)) == ("saved", {sent.conversation})
    assert texts(device.talk.history(BOB, old_id(ANN, BOB, sent.conversation))) == ["hello"]


def test_entries_of_a_later_version_are_kept_and_shown_as_unknown(device) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    odd = {
        "entry.later": '{"kind":"poll","at":1500,"by":"user:u.bob","question":"?"}',
        "entry.unnumbered": '{"kind":"message","at":1500,"by":"user:u.bob","to":"user:u.ann","text":"x"}',
        "entry.text": "not json", "entry.list": "[1]", "entry.at": '{"kind":"message","at":true}',
        "entry.deep": "[" * 100_000,
    }
    for key, value in odd.items():
        device.raw(sent.conversation, key, value)
    page = {item.id: item for item in device.talk.history(ANN, BOB)}
    assert set(page) == {sent.id, *odd}
    assert (page["entry.later"].kind, page["entry.later"].fields["question"]) == ("poll", "?")
    assert all(isinstance(page[key], Unknown) for key in odd)
    device.talk.send(ANN, BOB, "again", operation="2")
    stored = device.node.fs.read_entries(device.space, device.file(sent.conversation), odd)
    assert stored == odd
    assert texts(device.talk.updates(BOB)) == ["hello", "again"]


def test_watch_tells_of_every_change_until_closed(device) -> None:
    seen: list[str] = []
    watch = device.talk.watch(seen.append)
    broken = device.talk.watch(lambda conversation: 1 / 0)
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    device.talk.mark(BOB, sent.id, "like", operation="1")
    device.talk.mark(BOB, sent.id, "like", False, operation="2")
    assert seen == [sent.conversation] * 3
    watch.close()
    device.talk.send(ANN, BOB, "more", operation="2")
    assert len(seen) == 3
    broken.close()


def test_a_callback_may_read_but_a_write_is_refused_at_once(device) -> None:
    seen: list[str] = []

    def answer(conversation: str) -> None:
        seen.extend(texts(device.talk.updates(HELPER)))
        for write in (
            lambda: device.talk.send(HELPER, conversation, "got it", operation="answer"),
            lambda: device.talk.done(HELPER, device.talk.updates(HELPER)[0].position, operation="done"),
        ):
            with pytest.raises(RuntimeError, match="must not write"):
                write()
            seen.append("refused")

    device.talk.watch(answer)
    device.talk.send(ANN, HELPER, "hello", operation="1")
    assert seen == ["hello", "refused", "refused"]
    assert device.talk.send(HELPER, ANN, "got it", operation="answer").state == "saved"


def test_a_callback_that_writes_is_reported_and_the_others_are_still_told(device) -> None:
    told: list[str] = []
    device.talk.watch(lambda conversation: device.talk.send(HELPER, conversation, "secret", operation="answer"))
    device.talk.watch(told.append)
    sent = device.talk.send(ANN, HELPER, "hello", operation="1")
    assert (told, device.logged) == ([sent.conversation], ["RuntimeError"])
    assert texts(device.talk.history(ANN, HELPER)) == ["hello"]


@pytest.mark.parametrize(("code", "failure"), [
    ("unavailable", Unavailable), ("SUBMIT_OUTCOME_UNKNOWN", OutcomeUnknown),
    ("too-large", InvalidContent), ("not-a-member", NotAllowed),
])
def test_a_failing_store_is_one_of_the_five_failures(device, monkeypatch, code, failure) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")

    def fail(*arguments, **options):
        raise OrgFsError(code, {"commitState": "unknown"})

    monkeypatch.setattr(device.node.fs, "put_entry", fail)
    with pytest.raises(failure):
        device.talk.send(ANN, BOB, "more", operation="2")
    monkeypatch.undo()
    device.talk.send(ANN, BOB, "more", operation="2")
    assert texts(device.talk.history(ANN, sent.conversation)) == ["hello", "more"]


def test_saved_stays_saved_when_the_index_fails(device, monkeypatch) -> None:
    import sqlite3

    from mobe.core.domain.messaging.conversations.shared.index import ArrivalIndex

    device.talk.send(ANN, BOB, "hello", operation="1")

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(ArrivalIndex, "add", fail)
    assert device.talk.send(ANN, BOB, "more", operation="2").state == "saved"
    with pytest.raises(Unavailable):
        device.talk.history(ANN, BOB)
    told: list[list[str]] = []
    device.talk.watch(lambda conversation: told.append(texts(device.talk.updates(BOB))))
    device.talk.send(ANN, BOB, "again", operation="3")
    assert told == []
    monkeypatch.undo()
    assert texts(device.talk.updates(BOB)) == ["hello", "more", "again"]
    assert told == [["hello", "more", "again"]]


def test_a_second_mark_recovers_after_the_index_fails(device, monkeypatch) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    device.talk.mark(BOB, sent.id, "like", True, operation="m1")
    told: list[str] = []
    device.talk.watch(told.append)

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "add", fail)
        assert device.talk.mark(BOB, sent.id, "like", False, operation="m2").state == "saved"
        assert told == []
    assert device.talk.find(BOB, "m2").message.id == sent.id
    assert told == [sent.conversation]
    with pytest.raises(InvalidContent):
        device.talk.send(BOB, HELPER, "other", operation="m2")
    with pytest.raises(InvalidContent):
        device.talk.mark(BOB, sent.id, "like", True, operation="m2")
    assert device.talk.find(BOB, "m2").message.marks == ()
    assert told == [sent.conversation]


def test_an_unreadable_conversation_does_not_stop_writing_to_others(device, monkeypatch) -> None:
    broken = device.talk.send(ANN, HELPER, "hello", operation="1").conversation
    device.restart()
    keys = type(device.talk._files).keys

    def fail(files, name):
        if name == broken:
            raise StorageError("unavailable", {"message": "unreadable"})
        return keys(files, name)

    with monkeypatch.context() as unreadable:
        unreadable.setattr(type(device.talk._files), "keys", fail)
        assert device.talk.send(ANN, BOB, "still sent", operation="2").state == "saved"
    assert texts(device.talk.history(ANN, HELPER)) == ["hello"]


@pytest.mark.parametrize("used_by", ["send", "mark"])
def test_an_operation_in_an_unreadable_conversation_is_not_used_again(device, monkeypatch, used_by) -> None:
    sent = device.talk.send(ANN, HELPER, "hello", operation="first")
    if used_by == "mark":
        device.talk.mark(ANN, sent.id, "like", operation="used")
    else:
        device.talk.send(ANN, HELPER, "more", operation="used")
    device.lose_index()
    keys = type(device.talk._files).keys

    def fail(files, name):
        if name == sent.conversation:
            raise StorageError("unavailable", {"message": "unreadable"})
        return keys(files, name)

    with monkeypatch.context() as unreadable:
        unreadable.setattr(type(device.talk._files), "keys", fail)
        with pytest.raises(Unavailable):
            device.talk.send(ANN, BOB, "other", operation="used")
    with pytest.raises(InvalidContent):
        device.talk.send(ANN, BOB, "other", operation="used")
    with pytest.raises(NotFound):
        device.talk.history(ANN, BOB)
    if used_by == "send":
        assert device.talk.send(ANN, HELPER, "more", operation="used").conversation == sent.conversation
    assert device.talk.send(ANN, BOB, "other", operation="new").state == "saved"


@pytest.mark.parametrize("used_by", ["send", "mark"])
def test_an_operation_the_index_failed_to_record_is_not_used_elsewhere(device, monkeypatch, used_by) -> None:
    sent = device.talk.send(ANN, HELPER, "hello", operation="first")

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(ArrivalIndex, "add", fail)
    if used_by == "mark":
        device.talk.mark(ANN, sent.id, "like", operation="used")
    else:
        device.talk.send(ANN, HELPER, "more", operation="used")
    with pytest.raises(InvalidContent):
        device.talk.send(ANN, BOB, "other", operation="used")
    assert device.talk.send(ANN, BOB, "other", operation="new").state == "saved"


def test_a_comparison_that_fails_after_recording_still_tells(device, monkeypatch) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    device.talk.mark(BOB, sent.id, "like", operation="m1")
    device.lose_index()
    told: list[str] = []
    device.talk.watch(told.append)

    def fail(*arguments):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as broken:
        broken.setattr(ArrivalIndex, "ends", fail)
        with pytest.raises(Unavailable):
            device.talk.updates(BOB)
    assert told == []
    assert texts(device.talk.updates(BOB)) == ["hello"]
    device.talk.updates(BOB)
    assert told == [sent.conversation]


def test_a_failed_comparison_still_tells_when_another_thread_compared_meanwhile(device, monkeypatch) -> None:
    sent = device.talk.send(ANN, BOB, "hello", operation="1")
    device.lose_index()
    told: list[str] = []
    device.talk.watch(told.append)
    recorded, compared = threading.Event(), threading.Event()
    failures: list[Exception] = []
    add, ends = ArrivalIndex.add, ArrivalIndex.ends

    def slow_add(index, *arguments):
        added = add(index, *arguments)
        if threading.current_thread() is first:
            recorded.set()
            assert compared.wait(30)
        return added

    def failing_ends(index, *arguments):
        if threading.current_thread() is first:
            raise sqlite3.OperationalError("disk I/O error")
        return ends(index, *arguments)

    def read() -> None:
        try:
            device.talk.updates(BOB)
        except Unavailable as error:
            failures.append(error)

    monkeypatch.setattr(ArrivalIndex, "add", slow_add)
    monkeypatch.setattr(ArrivalIndex, "ends", failing_ends)
    first = threading.Thread(target=read)
    first.start()
    assert recorded.wait(30)
    assert texts(device.talk.updates(BOB)) == ["hello"]
    compared.set()
    first.join(30)
    assert len(failures) == 1
    assert told == []
    device.talk.updates(BOB)
    device.talk.updates(BOB)
    assert told == [sent.conversation]
