"""Existing daemon requests on conversation files, behind a switch only tests set (#2636)."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.composition.conversations import compose_conversation_recorder
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.app.application import DaemonRequestError
from mobe.core.app.application.messaging.inbox_surface import shared_files
from mobe.core.app.application.messaging.inbox_surface.shared_files import edit_in_file
from tests.daemon.conversations.conversation_support import FlakyOrgFs
from tests.daemon.conversations.group_messages.group_message_support import handle
from tests.daemon.conversations.group_requests.group_request_support import OWNER, GroupDaemon, group_daemon
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner
from tests.support.golden.app import golden_daemon as golden_daemon

FRIEND = "user:u.0190aaaa-bbbb-7ccc-8ddd-eeeeffff0001"


@pytest.fixture
def booted(golden_daemon, monkeypatch) -> GroupDaemon:
    daemon = golden_daemon(id_form=True, user_agent=True)
    app = daemon.app
    fs = FlakyOrgFs(LocalOrgFs(author=OWNER, actor_host=app._actor_hosts.host_for("orgfs")))
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs), raising=False)
    compose_conversation_recorder(app, fs=fs, start=False, clock_ms=daemon.clock.ms, conversation_files=True)
    pin_owner(app, monkeypatch)
    from mobe.core.app.application.messaging.direct_users import peer

    monkeypatch.setattr(peer, "recipient_pin", lambda *arguments, **options: "agent-dm:" + "0" * 64)
    return GroupDaemon(daemon, fs)


def say(booted: GroupDaemon, target: str, text: str, key: str, who: str = BOUND_TARGET, **extra):
    booted.advance()
    return handle(booted, "message.send", who, to=[target], message=text, summary=text,
                  idempotencyKey=key, **extra)


def cell(booted: GroupDaemon, sent: dict, sender: str, recipient: str) -> str:
    from mobe.core.app.application.messaging.inbox_surface.history import _thread_key, conversation_authority
    from mobe.core.domain.messaging.interface import conversation_cell_id, row_conversation

    thread, _ = row_conversation(sender, recipient, None, _thread_key(booted.app))
    return conversation_cell_id(conversation_authority(booted.app), thread, sent["conversationId"])


def test_two_people_talk_through_send_and_history(booted) -> None:
    first = say(booted, FRIEND, "hello", "k1")
    again = say(booted, FRIEND, "hello", "k1")
    assert first["messageId"] == again["messageId"]
    second = say(booted, FRIEND, "more", "k2", replyTo=first["messageId"])
    booted.app._conversation_files.send(
        FRIEND, BOUND_TARGET, "their answer", operation="theirs", reply_to=second["messageId"])
    document = cell(booted, first, BOUND_TARGET, FRIEND)
    page = handle(booted, "conversations.history", BOUND_TARGET, conversationId=document)
    assert [(entry["message"], entry["from"], entry["intent"]) for entry in page["entries"]] == [
        ("hello", BOUND_TARGET, "request"), ("more", BOUND_TARGET, "reply"), ("their answer", FRIEND, "reply"),
    ]
    assert page["legacyConversationId"] == first["conversationId"]
    tail = handle(booted, "conversations.history", BOUND_TARGET, conversationId=document, mode="tail", limit=2)
    assert [entry["message"] for entry in tail["entries"]] == ["more", "their answer"]
    older = handle(booted, "conversations.history", BOUND_TARGET, conversationId=document, mode="older",
                   cursor=tail["nextOlderCursor"])
    assert [entry["message"] for entry in older["entries"]] == ["hello"]
    say(booted, FRIEND, "last", "k3")
    newer = handle(booted, "conversations.history", BOUND_TARGET, conversationId=document, mode="after",
                   cursor=tail["headCursor"])
    assert [entry["message"] for entry in newer["entries"]] == ["last"]
    assert booted.app._inbox.outbox_items() == ()


def test_history_of_a_quiet_conversation_after_a_restart(booted) -> None:
    from mobe.core.app.composition.conversations.wiring import _open_conversation_files

    app = booted.app
    document = cell(booted, say(booted, FRIEND, "long ago", "k1"), BOUND_TARGET, FRIEND)
    app._close_conversation_files()
    _open_conversation_files(app, app._conversation_placement, booted.daemon.clock.ms)
    page = handle(booted, "conversations.history", BOUND_TARGET, conversationId=document)
    assert [entry["message"] for entry in page["entries"]] == ["long ago"]


def test_history_keeps_its_answers_for_strangers_and_unknown_ids(booted) -> None:
    alpha = booted.address("alpha")
    sent = say(booted, FRIEND, "private", "k1")
    with pytest.raises(DaemonRequestError) as refused:
        handle(booted, "conversations.history", "alpha", conversationId=cell(booted, sent, BOUND_TARGET, FRIEND))
    assert (refused.value.code, refused.value.data) == ("CONVERSATION_NOT_MEMBER", None)
    unknown = cell(booted, sent, BOUND_TARGET, alpha)
    assert shared_files.history_from_file(booted.app, {}, BOUND_TARGET, unknown) is None


def test_a_key_used_for_other_content_is_refused(booted) -> None:
    say(booted, FRIEND, "hello", "k1")
    with pytest.raises(DaemonRequestError) as refused:
        say(booted, FRIEND, "other", "k1")
    assert refused.value.code == "INVALID_ARGUMENT"


def test_an_unreachable_store_is_an_error_the_request_declares(booted) -> None:
    booted.fs.down = True
    with pytest.raises(DaemonRequestError) as refused:
        say(booted, FRIEND, "hello", "k1")
    assert refused.value.code == "DAEMON_UNAVAILABLE"
    booted.fs.down = False
    assert say(booted, FRIEND, "hello", "k1")["ok"]


def test_the_author_edits_through_the_existing_request(booted) -> None:
    sent = say(booted, FRIEND, "helo", "k1")
    document = cell(booted, sent, BOUND_TARGET, FRIEND)
    answer = handle(booted, "conversations.block.edit", BOUND_TARGET, conversationId=document,
                    blockId=sent["messageId"], message="hello")
    assert answer["message"] == "hello"
    page = handle(booted, "conversations.history", BOUND_TARGET, conversationId=document)
    assert [(entry["message"], entry["editedAtMs"]) for entry in page["entries"]] == [("hello", answer["editedAtMs"])]


def test_only_the_author_edits_through_the_existing_request(booted) -> None:
    alpha = booted.address("alpha")
    message = say(booted, alpha, "mine", "k1")["messageId"]
    outsider = "u." + "z" * 26
    for person in (alpha, outsider):
        with pytest.raises(DaemonRequestError) as refused:
            edit_in_file(booted.app, person, "c.any", message, "changed")
        assert refused.value.code == "CALLER_NOT_AUTHORIZED"
    assert handle(booted, "message.read_body", "alpha", messageId=message)["message"] == "mine"


def test_an_agent_lists_reads_and_settles_its_messages(booted) -> None:
    alpha = booted.address("alpha")
    first = say(booted, alpha, "first\nwith detail", "k1")["messageId"]
    second = say(booted, alpha, "second", "k2")["messageId"]
    listed = handle(booted, "message.pending.list", "alpha")["messages"]
    assert [(row["messageId"], row["summary"]) for row in listed if row["kind"] == "message"] == [
        (first, "first"), (second, "second")]
    body = handle(booted, "message.read_body", "alpha", messageId=first)
    assert (body["message"], body["pending"], body["from"]) == ("first\nwith detail", True, BOUND_TARGET)
    assert handle(booted, "message.ack", "alpha", messageId=second)["acknowledged"]
    listed = handle(booted, "message.pending.list", "alpha")["messages"]
    assert [row["messageId"] for row in listed if row["kind"] == "message"] == [first]
    assert handle(booted, "message.ack", "alpha", messageId=second)["code"] == "MESSAGE_ALREADY_SETTLED"
    assert handle(booted, "message.ack", "alpha", messageId=first)["acknowledged"]
    assert not [row for row in handle(booted, "message.pending.list", "alpha")["messages"] if row["kind"] == "message"]


def test_history_answers_states_and_known_reactions(booted) -> None:
    from jsonschema import Draft202012Validator

    from mobe.core.edge.api.request_catalog.conversations import CONVERSATIONS_HISTORY_SPEC

    alpha, files = booted.address("alpha"), booted.app._conversation_files
    sent = say(booted, alpha, "please", "k1")
    for label in ("like", "check", "todo"):
        files.mark(alpha, sent["messageId"], label, operation=label)
    position = files.updates(alpha)[0].position
    document = cell(booted, sent, BOUND_TARGET, alpha)

    def entry() -> dict:
        page = handle(booted, "conversations.history", BOUND_TARGET, conversationId=document)
        Draft202012Validator(CONVERSATIONS_HISTORY_SPEC.result_schema).validate(page)
        return page["entries"][0]

    assert (entry()["states"], entry()["reactions"]) == (
        [{"state": "saved", "agent": alpha}], [{"label": "check", "by": alpha}, {"label": "like", "by": alpha}])
    files.done(alpha, position, operation="start", state="working")
    files.done(alpha, position, operation="stop", state="interrupted", reason="agent-failed")
    assert entry()["states"] == [{"state": "interrupted", "reason": "agent-failed", "agent": alpha}]
    assert files.find(alpha, sent["messageId"]).message.marks == (("check", alpha), ("like", alpha), ("todo", alpha))


def pending(booted: GroupDaemon, who: str) -> list[dict]:
    rows = handle(booted, "message.pending.list", who)["messages"]
    return [row for row in rows if row["kind"] == "message"]


def test_an_agent_settles_each_interruption_by_its_own_id(booted) -> None:
    alpha, beta, files = booted.address("alpha"), booted.address("beta"), booted.app._conversation_files
    other = beta[:-1] + ("a" if beta[-1] != "a" else "b")
    asked = files.send(alpha, "g." + "a" * 26, "do this", operation="ask", mentions=[beta, other]).id
    for agent in (beta, other):
        position = files.updates(agent)[0].position
        files.done(agent, position, operation="start", state="working")
        files.done(agent, position, operation="stop", state="interrupted", reason="agent-stopped")
    rows = pending(booted, "alpha")
    assert [(row["from"], row["to"], row["summary"]) for row in rows] == [
        (agent, alpha, "Interrupted (agent-stopped): do this") for agent in (beta, other)]
    first, second = (row["messageId"] for row in rows)
    assert len({first, second, asked}) == 3 and [row["deliveryId"] for row in rows] == [first, second]
    body = handle(booted, "message.read_body", "alpha", messageId=second)
    assert (body["message"], body["messageId"], body["pending"]) == ("do this", second, True)
    assert [row["origin"] for row in (*rows, body)] == [{"interruptedMessageId": asked}] * 3
    assert handle(booted, "message.ack", "alpha", messageId=second)["acknowledged"]
    assert handle(booted, "message.ack", "alpha", messageId=second)["code"] == "MESSAGE_ALREADY_SETTLED"
    assert [row["messageId"] for row in pending(booted, "alpha")] == [first]
    assert handle(booted, "message.ack", "alpha", messageId=first)["acknowledged"]
    assert pending(booted, "alpha") == []


def test_a_started_message_is_not_pending_and_can_be_acknowledged(booted) -> None:
    alpha, files = booted.address("alpha"), booted.app._conversation_files
    sent = say(booted, alpha, "work", "k1")["messageId"]
    files.done(alpha, files.updates(alpha)[0].position, operation="start", state="working")
    assert pending(booted, "alpha") == []
    assert handle(booted, "message.read_body", "alpha", messageId=sent)["pending"]
    assert handle(booted, "message.ack", "alpha", messageId=sent)["acknowledged"]
    assert files.updates(alpha) == ()


def test_an_ack_of_what_is_not_the_callers_is_refused(booted) -> None:
    alpha, files = booted.address("alpha"), booted.app._conversation_files
    own = files.send(alpha, BOUND_TARGET, "mine", operation="own").id
    others = files.send(FRIEND, BOUND_TARGET, "not for alpha", operation="other").id
    recalled = say(booted, alpha, "gone", "k1")["messageId"]
    files.recall(BOUND_TARGET, recalled, operation="away")
    for id in (own, others, recalled, "entry.none", "interruption.none"):
        answer = handle(booted, "message.ack", "alpha", messageId=id)
        assert (answer["ok"], answer["acknowledged"], answer["code"]) == (False, False, "MESSAGE_ACK_UNAVAILABLE")


def test_what_the_file_cannot_say_stays_on_the_queue(booted) -> None:
    alpha = booted.address("alpha")
    say(booted, alpha, "explicit", "k1", conversationId="conv-explicit")
    assert [row.conversation_id for row in booted.app._inbox.pending_messages(alpha)] == ["conv-explicit"]


def test_closing_ends_it(booted) -> None:
    from mobe.core.app.composition.conversations import close_conversation_recorder

    say(booted, FRIEND, "hello", "k1")
    close_conversation_recorder(booted.app)
    assert booted.app._conversation_files is None


def test_without_the_switch_nothing_goes_to_a_file(golden_daemon, monkeypatch) -> None:
    plain = group_daemon(golden_daemon, monkeypatch)
    pin_owner(plain.app, monkeypatch)
    alpha = plain.address("alpha")
    say(plain, alpha, "hello", "k1")
    assert getattr(plain.app, "_conversation_files", None) is None
    assert len(plain.app._inbox.pending_messages(alpha)) == 1
    assert not (plain.app.state_dir / "conversation-arrivals.sqlite3").exists()
    for space in plain.fs.spaces():
        names = [node.name for node in plain.fs.listdir(space.space_id, "", recursive=True)]
        assert not [name for name in names if name.endswith(".conversation")]


def test_without_the_switch_every_hook_leaves_the_request_alone() -> None:
    app = SimpleNamespace()
    sent = shared_files.send_to_file(
        app, source=BOUND_TARGET, targets=(FRIEND,), params={}, block={}, text="hello", operation="k1", reply_to=None,
    )
    assert sent is None
    assert shared_files.history_from_file(app, {}, BOUND_TARGET, "c.any") is None
    assert shared_files.edit_in_file(app, BOUND_TARGET, "c.any", "m", "text") is None
    assert shared_files.pending_from_files(app, BOUND_TARGET) == []
    assert shared_files.body_from_file(app, BOUND_TARGET, "m") is None
    assert shared_files.ack_in_file(app, BOUND_TARGET, "m") is None
    assert vars(app) == {}


OPENERS = {"open_conversations", "_open_conversation_files", "compose_conversation_recorder"}


def opening_calls(source: str) -> list[tuple[str, bool]]:
    """The calls in ``source`` that can open conversation files, and whether each asks for it."""

    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            words = {word.arg for word in node.keywords}
            if name in OPENERS or "conversation_files" in words:
                found.append((name, bool(words & {None, "conversation_files"})))
    return found


def test_no_product_code_turns_the_switch_on() -> None:
    """Nothing in the product opens conversation files yet."""

    import mobe

    default = inspect.signature(compose_conversation_recorder).parameters["conversation_files"]
    assert default.default is False and default.kind is inspect.Parameter.KEYWORD_ONLY
    assert opening_calls("wiring.compose_conversation_recorder(app, conversation_files=True)") == [
        ("compose_conversation_recorder", True)]
    calls = []
    for path in Path(mobe.__file__).parent.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if any(name in source for name in (*OPENERS, "conversation_files")):
            calls += opening_calls(source)
    assert sorted(calls) == sorted((name, False) for name in OPENERS)
