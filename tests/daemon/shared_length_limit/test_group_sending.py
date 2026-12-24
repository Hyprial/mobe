"""Group create, member changes and group posts check the shared length limit first."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.app.application.messaging.inbox_surface.groups import create_group, within_group
from mobe.core.app.application.messaging.inbox_surface.groups.messages import overlong_entry
from mobe.core.app.application.messaging.inbox_surface.groups.remote import authority
from mobe.core.app.application.messaging.inbox_surface.groups.requests import add_member, group_log, remove_member
from mobe.kernel import ipc_errors
from tests.daemon.conversations.group_messages.group_message_support import (
    OWNER,
    deliver_row,
    group_daemon,
    make_group,
    messages,
    pending_ids,
    refused,
    reply,
    reply_refused,
    send,
    send_params,
)
from tests.support.golden.app import golden_daemon as golden_daemon


def _refused(call, data: dict[str, object]) -> None:
    with pytest.raises(DaemonRequestError) as raised:
        call()
    assert raised.value.code == ipc_errors.INVALID_ARGUMENT
    assert raised.value.data == data


def _groups(booted) -> tuple[str, ...]:
    return tuple(group_log(booted.app).groups())


@pytest.mark.parametrize(("extra", "data"), [
    ({"members": ["a" * 1025]}, {"field": "members", "maxBytes": 1024}),
    ({"idempotencyKey": "k" * 1025}, {"field": "idempotencyKey", "maxBytes": 1024}),
    ({"title": "é" * 1024 + "x"}, {"field": "title", "maxBytes": 2048}),
], ids=["member", "key", "title"])
def test_an_over_long_group_create_writes_nothing(golden_daemon, monkeypatch, extra, data) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    params = {**booted.caller(OWNER), "title": "release", "members": ["alpha"],
              "idempotencyKey": "k-limit", **extra}

    _refused(lambda: create_group(booted.app, params, trusted_origin="ipc"), data)

    assert _groups(booted) == ()
    assert booted.create(["alpha"], key="k-limit")["ok"] is True


def test_a_member_display_name_over_the_limit_writes_nothing(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups import members, requests

    booted = group_daemon(golden_daemon, monkeypatch)
    resolve = requests.resolve_member
    monkeypatch.setattr(
        requests, "resolve_member",
        lambda app, reference, **kwargs: members.Candidate(
            booted.agent_id(reference), "agent", "n" * 2049, booted.address(reference)
        ),
    )

    error = booted.refused("conversations.create", title="release", members=["alpha"],
                           idempotencyKey="k-limit")

    assert error.data == {"field": "displayName", "maxBytes": 2048}
    assert _groups(booted) == ()
    monkeypatch.setattr(requests, "resolve_member", resolve)
    assert booted.create(["alpha"], key="k-limit")["ok"] is True


def test_an_over_long_conversation_title_writes_nothing(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    before = _groups(booted)
    params = {**booted.caller(OWNER), "groupId": group, "title": "t" * 2049, "idempotencyKey": "k"}

    _refused(
        lambda: within_group(booted.app, params, method="conversations.group.create",
                             trusted_origin="ipc"),
        {"field": "title", "maxBytes": 2048},
    )

    assert _groups(booted) == before


@pytest.mark.parametrize(("method", "extra", "field"), [
    ("conversations.members.add", {"member": "a" * 1025}, "member"),
    ("conversations.members.add", {"member": "gamma", "idempotencyKey": "k" * 1025}, "idempotencyKey"),
    ("conversations.members.remove", {"memberId": "a" * 1025}, "memberId"),
], ids=["add-member", "add-key", "remove-unknown"])
def test_an_over_long_member_change_writes_nothing(
    golden_daemon, monkeypatch, method, extra, field
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    before = booted.call("conversations.get", conversationId=group)["members"]

    error = booted.refused(method, conversationId=group, **{"idempotencyKey": "k", **extra})

    assert error.data == {"field": field, "maxBytes": 1024}
    assert booted.call("conversations.get", conversationId=group)["members"] == before


@pytest.mark.parametrize(("extra", "data"), [
    ({"mentions": [f"m{n}" for n in range(257)]}, {"field": "mentions", "maxItems": 256}),
    ({"mentions": ["m" * 1025]}, {"field": "mentions", "maxBytes": 1024}),
    ({"replyTo": "r" * 1025}, {"field": "replyTo", "maxBytes": 1024}),
    ({"idempotencyKey": "k" * 1025}, {"field": "idempotencyKey", "maxBytes": 1024}),
], ids=["mention-count", "mention", "reply-to", "key"])
def test_an_over_long_group_post_appends_nothing(golden_daemon, monkeypatch, extra, data) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)

    error = refused(booted, "message.send", **{**send_params(group, "hello", "k-post"), **extra})

    assert error.data == data
    assert messages(booted, group) == []
    assert send(booted, group, "hello", key="k-post")["deliveries"][0].get("duplicate") is None


def test_an_over_long_application_is_refused_before_it_is_routed() -> None:
    params = {"conversationId": "g." + "a" * 26, "title": "release", "confirm": True,
              "recipient": "agent:op:node-1:" + "a" * 1025}

    _refused(lambda: authority._apply(None, None, params), {"field": "recipient", "maxBytes": 1024})


def test_an_owner_record_over_the_limit_creates_no_group(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups import members, requests

    booted = group_daemon(golden_daemon, monkeypatch)
    monkeypatch.setattr(
        requests, "owner_candidate",
        lambda app: members.Candidate("user:" + "a" * 1025, "user", "owner", None),
    )

    error = booted.refused("conversations.create", title="release", members=["alpha"], idempotencyKey="k")

    assert error.data == {"field": "memberId", "maxBytes": 1024}
    assert _groups(booted) == ()


@pytest.mark.parametrize(("extra", "field"), [
    ({"groupId": "g" * 1025}, "groupId"),
    ({"idempotencyKey": "k" * 1025}, "idempotencyKey"),
], ids=["group", "key"])
def test_an_over_long_identifier_for_a_conversation_is_refused(
    golden_daemon, monkeypatch, extra, field
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    before = _groups(booted)
    params = {**booted.caller(OWNER), "groupId": group, "title": "t", "idempotencyKey": "k", **extra}

    _refused(
        lambda: within_group(booted.app, params, method="conversations.group.create", trusted_origin="ipc"),
        {"field": field, "maxBytes": 1024},
    )
    assert _groups(booted) == before


def test_an_over_long_removal_key_removes_no_member(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    before = booted.call("conversations.get", conversationId=group)["members"]

    error = booted.refused("conversations.members.remove", conversationId=group,
                           memberId=booted.agent_id("alpha"), idempotencyKey="k" * 1025)

    assert error.data == {"field": "idempotencyKey", "maxBytes": 1024}
    assert booted.call("conversations.get", conversationId=group)["members"] == before


def test_an_over_long_application_title_is_refused_before_it_is_routed() -> None:
    params = {"conversationId": "g." + "a" * 26, "title": "t" * 2049, "confirm": True,
              "recipient": "agent:op:node-1:helper"}

    _refused(lambda: authority._apply(None, None, params), {"field": "title", "maxBytes": 2048})


def _alpha_post_with_a_row_for_beta(booted, members: list[str]) -> str:
    """A group holding *members*, a message by alpha, and beta's pending row for it."""

    group = create_group(booted.app, {
        **booted.caller(OWNER), "title": "release", "members": members, "idempotencyKey": "k-group",
    }, trusted_origin="ipc")["conversationId"]
    posted = send(booted, group, "hello", "alpha", key="k-post")["messageId"]
    deliver_row(booted, group, posted, "beta", row_id="row-1")
    return group


def test_a_reply_with_too_many_mentions_writes_nothing(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups import members, requests

    booted = group_daemon(golden_daemon, monkeypatch)
    resolve = requests.resolve_member
    monkeypatch.setattr(requests, "resolve_member", lambda app, reference, **kwargs: (
        members.Candidate(f"user:{reference}", "user", reference, None) if reference.startswith("m-")
        else resolve(app, reference, **kwargs)
    ))
    extra = [f"m-{n}" for n in range(256)]
    group = _alpha_post_with_a_row_for_beta(booted, ["alpha", "beta", *extra])
    log = group_log(booted.app)
    before = log.read(group)
    assert any(b"hello" in entry.body for entry in before)
    mentions = [f"user:{name}" for name in extra]

    error = reply_refused(booted, "beta", "row-1", "answer", mentions=mentions)

    assert error.code == ipc_errors.INVALID_ARGUMENT
    assert error.data == {"field": "mentions", "maxItems": 256}
    assert log.read(group) == before
    assert "row-1" in pending_ids(booted, "beta")
    assert reply(booted, "beta", "row-1", "answer", mentions=mentions, noMention=True)["ok"] is True
    assert len(log.read(group)) == len(before) + 1


def test_a_reply_to_an_over_long_stored_message_writes_nothing(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups.messages import _message, append_message

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    log = group_log(booted.app)
    long_id = "é" * 600
    append_message(booted.app, log, _message(
        booted.app, log.read_status(group), group_id=group, entry_id=long_id, author="user:op",
        sender="user:op", text="note", summary="note", reply_to=None, mentions=(),
    ))
    booted.advance()
    deliver_row(booted, group, long_id, "beta", row_id="row-1")
    before = messages(booted, group)

    error = reply_refused(booted, "beta", "row-1", "answer")

    assert error.data == {"field": "replyTo.messageId", "maxBytes": 1024}
    assert messages(booted, group) == before
    assert "row-1" in pending_ids(booted, "beta")


@pytest.mark.parametrize(("change", "extra"), [
    (add_member, {"member": "gamma"}),
    (remove_member, {"memberId": "gamma"}),
], ids=["add", "remove"])
def test_an_over_long_conversation_id_for_a_member_change_is_refused(
    golden_daemon, monkeypatch, change, extra
) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    params = {**booted.caller(OWNER), "conversationId": "g." + "a" * 1025, "idempotencyKey": "k", **extra}

    _refused(
        lambda: change(booted.app, params, trusted_origin="ipc"),
        {"field": "conversationId", "maxBytes": 1024},
    )


def test_a_new_member_with_an_over_long_name_is_not_added(golden_daemon, monkeypatch) -> None:
    from mobe.core.app.application.messaging.inbox_surface.groups import members, requests

    booted = group_daemon(golden_daemon, monkeypatch)
    group = make_group(booted)
    before = booted.call("conversations.get", conversationId=group)["members"]
    monkeypatch.setattr(requests, "resolve_member", lambda app, reference, **kwargs: members.Candidate(
        booted.agent_id("gamma"), "agent", "n" * 2049, booted.address("gamma"),
    ))

    error = booted.refused("conversations.members.add", conversationId=group, member="gamma",
                           idempotencyKey="k")

    assert error.data == {"field": "displayName", "maxBytes": 2048}
    assert booted.call("conversations.get", conversationId=group)["members"] == before


def _entry(**changes) -> SimpleNamespace:
    member = SimpleNamespace(added_by="a", address="b", display_name="c")
    fields = dict(
        entry_id="e", conversation_id="g", sender="s", writer="w", from_address="f", intent="i",
        operation_key_sha256=None, payload_sha256=None, sender_join=None, mention_joins=(), mentions=(),
        reply_to=SimpleNamespace(message_id="m", sender="s", excerpt="x"),
        system=SimpleNamespace(member_id="m", title="t", member=member),
    )
    return SimpleNamespace(**{**fields, **changes})


@pytest.mark.parametrize("field", [
    "entryId", "conversationId", "from", "writer", "fromAddress", "intent", "operationKeySha256",
    "payloadSha256", "senderJoin", "mentionJoins", "mentions", "replyTo.messageId", "replyTo.from",
    "replyTo.excerpt", "system.memberId", "system.title", "system.member.addedBy",
    "system.member.address", "system.member.displayName",
])
def test_each_field_of_a_group_entry_is_checked(field: str) -> None:
    long_id, long_name = "i" * 1025, "n" * 2049
    entry = _entry()
    own = {
        "entryId": ("entry_id", long_id), "conversationId": ("conversation_id", long_id),
        "from": ("sender", long_id), "writer": ("writer", long_id), "fromAddress": ("from_address", long_id),
        "intent": ("intent", long_id), "operationKeySha256": ("operation_key_sha256", long_id),
        "payloadSha256": ("payload_sha256", long_id), "senderJoin": ("sender_join", long_id),
        "mentionJoins": ("mention_joins", (long_id,)), "mentions": ("mentions", (long_id,)),
    }
    nested = {
        "replyTo.messageId": (entry.reply_to, "message_id", long_id),
        "replyTo.from": (entry.reply_to, "sender", long_id),
        "replyTo.excerpt": (entry.reply_to, "excerpt", long_name),
        "system.memberId": (entry.system, "member_id", long_id),
        "system.title": (entry.system, "title", long_name),
        "system.member.addedBy": (entry.system.member, "added_by", long_id),
        "system.member.address": (entry.system.member, "address", long_id),
        "system.member.displayName": (entry.system.member, "display_name", long_name),
    }
    assert overlong_entry(entry) is None
    if field in own:
        setattr(entry, *own[field])
    else:
        setattr(*nested[field])

    found = overlong_entry(entry)

    assert found is not None and found.field == field
