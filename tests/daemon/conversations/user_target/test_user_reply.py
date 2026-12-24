"""A reply to the bound owner's UID is delivered locally, recorded and consumed.

The recorder's observer acknowledges the durable reply through ``message.ack``
after recording. The delivery does not require a hidden Agent.

UA2b: past the hold TTL the inbox builds an "expired unread" notice for the
never-fetched control row (ALPHA to BETA) and never for the acked reply
(item 10b).  A pass whose acknowledgement failed reports itself failed for
the recorder's backoff, so the retry test drives passes itself instead of
``settle`` (item 5).

The entry of a cell answers for its Agent in every conversation (ruling of
2026-12-25).  An answer always goes to one message that was sent to this Agent
and is not processed yet; it goes only to the original sender or the original
group; the Agents in a terminal already had this scope.
"""

from __future__ import annotations

import json
import time

import pytest

from mobe.kernel import DaemonRequestError, ipc_errors, reply_message_id
from mobe.core.domain.messaging.inbox import DEFAULT_HOLD_TTL_MS, DeliveryLifecycle, InboxMessage
from tests.daemon.acceptance.acceptance_support import HOUR_MS, session
from tests.daemon.conversations.bypass.bypass_support import settle, stored
from tests.daemon.conversations.user_target.user_target_support import (
    BOUND_TARGET,
    boot_with_bound_owner,
    operator_send,
    pin_owner,
    record_ends,
)
from tests.support.golden.app import ALPHA, OWNER_USER, golden_daemon as golden_daemon


def _reply(app, message_id: str, text: str = "answer for the owner") -> dict:
    return app.handle(
        "message.reply",
        {**session(ALPHA), "messageId": message_id, "message": text, "summary": "answer"},
    )


def settled_status(booted, message_id: str) -> dict[str, str]:
    """The recorder index status of each source row of one message."""

    from contextlib import closing
    import sqlite3

    from mobe.core.domain.messaging.conversations import RECORDS_DATABASE

    with closing(sqlite3.connect(booted.app.state_dir / RECORDS_DATABASE)) as db:
        rows = db.execute("SELECT source, position, payload_sha256, status FROM records").fetchall()
    found = {}
    for source in ("inbox", "sender_copies"):
        for row in booted.app._inbox.interaction_rows_after(source, 0, limit=256).rows:
            if row.message.message_id == message_id:
                for stored_source, position, digest, status in rows:
                    if (stored_source, position, digest) == (source, row.position, row.payload_sha256):
                        found[source] = status
    return found


def _outbox_ids(app) -> set[str]:
    return {item.message.message_id for item in app._inbox.outbox_items()}


def test_reply_to_the_owner_is_recorded_acked_and_never_dead_lettered(
    golden_daemon, monkeypatch
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    question = operator_send(app, ALPHA, "question", sender=BOUND_TARGET)["messageId"]

    replied = _reply(app, question)

    assert (replied["replied"], replied["acknowledged"]) == (True, True)
    reply_id = replied["replyMessageId"]
    assert reply_id not in _outbox_ids(app)
    assert [m.message_id for m in app._inbox.pending_messages(BOUND_TARGET)] == [reply_id]
    settled = settle(booted)
    assert settled.sources(reply_id) == ["inbox", "sender_copies"]
    assert record_ends(app, reply_id) == {
        ("inbox", ALPHA, BOUND_TARGET), ("sender_copies", ALPHA, BOUND_TARGET),
    }
    assert app._inbox.pending_messages(BOUND_TARGET) == ()

    noticed = _spy_expired_notices(monkeypatch)
    booted.daemon.clock.advance(DEFAULT_HOLD_TTL_MS + HOUR_MS)
    now = booted.daemon.clock.ms()
    app._inbox.retry_due(now_ms=now)
    pruned = app._inbox.prune_inbox(now_ms=now)
    assert reply_id not in {item.message_id for item in pruned}
    assert reply_id not in _outbox_ids(app)
    assert booted.control in noticed
    assert reply_id not in noticed


def _spy_expired_notices(monkeypatch) -> list[str]:
    """Message ids the inbox asked to build an "expired unread" notice for."""

    from mobe.core.domain.messaging.inbox.service.delivery.notices import InboxServiceNoticesMixin

    noticed: list[str] = []
    real = InboxServiceNoticesMixin._expired_sender_notice

    def spy(self, row, now_ms):
        noticed.append(str(row["message_id"]))
        return real(self, row, now_ms)

    monkeypatch.setattr(InboxServiceNoticesMixin, "_expired_sender_notice", spy)
    return noticed


@pytest.mark.parametrize(("sender", "binding_available", "recipient"), [
    (BOUND_TARGET, True, BOUND_TARGET), (BOUND_TARGET, False, None),
    ("agent:op:node-9:mobe-user", True, None),
])
def test_reply_to_a_durable_request_from_the_owners_other_machine(
    golden_daemon, monkeypatch, sender, binding_available, recipient
) -> None:

    app = golden_daemon(user_agent=True, links=False).app
    settings = pin_owner(app, monkeypatch)
    app._inbox.receive(InboxMessage(
        message_id="from-other-instance",
        conversation_id="conv-instance",
        sender=sender,
        recipient=ALPHA,
        payload=json.dumps({"message": "hello from my laptop"}).encode(),
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        idempotency_key="instance-1",
        created_at_ms=time.time_ns() // 1_000_000,
        summary="hello",
    ))

    if not binding_available:
        persisted = json.loads(settings.read_text())
        del persisted["homeAccount"]
        settings.write_text(json.dumps(persisted))
    if recipient is None:
        with pytest.raises(DaemonRequestError) as refused:
            _reply(app, "from-other-instance")
        assert refused.value.code == ipc_errors.TARGET_UNRESOLVED
        assert not stored(app, reply_message_id("from-other-instance"))
        retained, = app._inbox.pending_messages(ALPHA)
        assert (retained.message_id, retained.conversation_id, retained.sender) == (
            "from-other-instance", "conv-instance", sender,
        )
        return
    reply = _reply(app, "from-other-instance")
    inbox = stored(app, reply["replyMessageId"])["inbox"]
    assert (inbox["recipient"], inbox["conversation_id"]) == (recipient, "conv-instance")


def test_a_placeholder_record_is_not_acknowledged(golden_daemon, monkeypatch) -> None:
    """S2: a row recorded without its body keeps its body, so it stays queued."""

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    question = operator_send(app, ALPHA, "redacted-question", sender=BOUND_TARGET)["messageId"]
    reply_id = _reply(app, question)["replyMessageId"]
    monkeypatch.setattr(
        booted.recorder, "_redact",
        lambda draft: None if draft.message.message_id == reply_id else draft,
    )
    settle(booted)
    assert settled_status(booted, reply_id) == {"inbox": "redacted", "sender_copies": "redacted"}

    assert [m.message_id for m in app._inbox.pending_messages(BOUND_TARGET)] == [reply_id]
    booted.daemon.clock.advance(DEFAULT_HOLD_TTL_MS + HOUR_MS)
    pruned = app._inbox.prune_inbox(now_ms=booted.daemon.clock.ms())
    assert {(item.message_id, item.reason) for item in pruned if item.recipient == BOUND_TARGET} == {
        (reply_id, "TTL_EXPIRED")
    }


def test_a_recorded_row_left_unacknowledged_is_acknowledged_at_the_next_start(
    golden_daemon, monkeypatch
) -> None:
    """The observer is replayed once per recorder: a stop between record and ack heals."""

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    observer = booted.recorder._observer
    monkeypatch.setattr(booted.recorder, "_observer", None)
    question = operator_send(app, ALPHA, "crash-question", sender=BOUND_TARGET)["messageId"]
    reply_id = _reply(app, question)["replyMessageId"]
    settle(booted)
    assert [m.message_id for m in app._inbox.pending_messages(BOUND_TARGET)] == [reply_id]

    monkeypatch.setattr(booted.recorder, "_observer", observer)
    monkeypatch.setattr(booted.recorder, "_replayed", False)
    booted.recorder.run_once()

    assert app._inbox.pending_messages(BOUND_TARGET) == ()


def test_a_failed_ack_is_retried_on_the_next_pass(golden_daemon, monkeypatch) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    question = operator_send(app, ALPHA, "flaky-ack-question", sender=BOUND_TARGET)["messageId"]
    reply_id = _reply(app, question)["replyMessageId"]
    real_handle = app.handle
    refused: list[str] = []

    def refuse_first_ack(method, params, **kwargs):
        if method == "message.ack" and not refused:
            refused.append(params["messageId"])
            return {"ok": False, "messageId": params["messageId"], "acknowledged": False}
        return real_handle(method, params, **kwargs)

    monkeypatch.setattr(app, "handle", refuse_first_ack)
    for _ in range(16):
        booted.recorder.run_once()
    assert refused == [reply_id]

    assert app._inbox.pending_messages(BOUND_TARGET) == ()


@pytest.mark.parametrize(("operator", "recipient"), [(OWNER_USER, BOUND_TARGET), (BOUND_TARGET, BOUND_TARGET)])
def test_a_message_from_the_owner_to_the_owner_is_recorded_and_acked(
    golden_daemon, monkeypatch, operator, recipient
) -> None:
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app

    answer = operator_send(app, recipient, "self-note", sender=operator)
    settle(booted)

    assert record_ends(app, answer["messageId"]) == {
        ("inbox", recipient, recipient), ("sender_copies", recipient, recipient),
    }
    assert app._inbox.pending_messages(recipient) == ()


REMOTE_USER = "user:u.ou_" + "c" * 32
REMOTE_DEVICE = "d." + "d" * 32
OTHER_USER = "user:u.ou_" + "e" * 32
OTHER_DEVICE = "d." + "f" * 32


@pytest.mark.parametrize("late", [False, True])
def test_remote_user_reply_returns_to_question_device(golden_daemon, monkeypatch, late):
    booted = boot_with_bound_owner(golden_daemon, monkeypatch, user_agent=True)
    app = booted.app
    network = booted.daemon.transport
    network.set_online(REMOTE_DEVICE, not late)
    question = InboxMessage(
        message_id="from-another-user", conversation_id="remote-question",
        sender=REMOTE_USER, recipient=ALPHA, payload=b'{"message":"ready?"}',
        intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=time.time_ns() // 1_000_000, origin_node=REMOTE_DEVICE,
    )
    app._inbox.receive(question)
    expected = reply_message_id(question.message_id)
    network.confirm_direct(expected)
    answer = _reply(app, question.message_id)
    assert answer["acknowledged"] is True
    assert answer["queued"] is late
    assert not app._inbox.pending_messages(ALPHA)
    assert not app._inbox.pending_messages(REMOTE_USER)
    assert not booted.daemon.user_delivery.requests
    if late:
        pending, = app._inbox.outbox_items()
        assert pending.message.recipient == REMOTE_USER
        assert pending.message.conversation_id == question.conversation_id
        assert json.loads(pending.message.payload)["replyTo"] == question.message_id
        network.set_online(REMOTE_DEVICE, True)
        app._inbox.retry_due(now_ms=pending.next_attempt_ms + 1)
    assert expected not in _outbox_ids(app)
    assert network.delivered.count(expected) == 1

@pytest.mark.parametrize("replacement", [False, True])
def test_cell_entry_answers_each_unprocessed_message_of_its_agent(
    golden_daemon, monkeypatch, replacement,
):
    from dataclasses import replace
    from types import SimpleNamespace

    from mobe.core.domain.cells.actor.contracts import CellActorState
    from mobe.core.domain.cells.actor.snapshot import CellActorSnapshot
    from tests.support.golden.app import BETA
    from tests.support.members import bring_member_online

    booted = boot_with_bound_owner(golden_daemon, monkeypatch)
    app = booted.app
    agent = app.agents.require("alpha")
    current = CellActorSnapshot(
        cell_id=agent.cell_id, epoch="current", revision=1, effective_revision=1,
        state=CellActorState.ACTIVE, entry_member="first",
    )
    registry = SimpleNamespace(detach=lambda: None, snapshot=lambda cell: current if cell == agent.cell_id else None)
    monkeypatch.setattr(app, "_cell_actor_registry", registry, raising=False)
    members = {
        name: bring_member_online(
            app, "alpha", f"ref-{name}", harness="pi", member=name, create=False,
        )
        for name in ("first", "second")
    }

    def reply(name, message_id):
        return app.handle("message.reply", {
            "from": members[name], "sessionRef": f"ref-{name}",
            "messageId": message_id, "message": "entry answer", "summary": "answer",
        })

    def refuse(name, message_id):
        with pytest.raises(DaemonRequestError) as exc:
            reply(name, message_id)
        assert exc.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE

    question = operator_send(app, ALPHA, "question", sender=BOUND_TARGET)
    question_id = question["messageId"]
    original, = app._inbox.pending_messages(ALPHA)
    for item in (
        replace(original, message_id="different", conversation_id="another", idempotency_key="other"),
        replace(original, message_id="foreign", recipient=BETA, idempotency_key="foreign"),
        replace(original, message_id="peer", sender=REMOTE_USER, idempotency_key="peer"),
    ):
        assert app._inbox.receive(item).accepted

    entry = "first"
    refuse("second", question_id)
    with pytest.raises(DaemonRequestError) as superseded:
        _reply(app, question_id)
    assert superseded.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    if replacement:
        pending = app._inbox.pending_messages

        def found_then_switched(key, **options):
            nonlocal current
            rows = pending(key, **options)
            if key == ALPHA:
                current = replace(current, entry_member="second", revision=2, effective_revision=2)
            return rows

        with monkeypatch.context() as scope:
            scope.setattr(app._inbox, "pending_messages", found_then_switched)
            refuse("first", question_id)
        assert current.entry_member == "second"
        entry = "second"
        followup = operator_send(app, ALPHA, "followup", sender=BOUND_TARGET)["messageId"]
        refuse("first", question_id)
        assert reply("second", followup)["acknowledged"]
        assert followup not in {item.message_id for item in app._inbox.pending_messages(ALPHA)}

    later = operator_send(app, ALPHA, "later", sender=BOUND_TARGET)["messageId"]
    refuse(entry, "foreign")
    processed = operator_send(app, ALPHA, "processed", sender=BOUND_TARGET)["messageId"]
    assert app._inbox.ack(ALPHA, processed).acknowledged
    refuse(entry, processed)
    assert app._consumer_read_keys(members[entry]) == (members[entry], ALPHA)
    assert {m.message_id for m in app._inbox.pending_messages(ALPHA)} >= {question_id, "different", "peer"}
    answer = reply(entry, question_id)
    assert answer["replied"] and answer["acknowledged"]
    assert reply(entry, question_id)["replyMessageId"] == answer["replyMessageId"]
    conflict = app.handle("message.reply", {
        "from": members[entry], "sessionRef": f"ref-{entry}",
        "messageId": question_id, "message": "changed", "summary": "answer",
    })
    assert conflict["code"] == "REPLY_ALREADY_SUBMITTED"
    sent, = (item for item in app._inbox.pending_messages(BOUND_TARGET)
             if item.message_id == answer["replyMessageId"])
    assert (sent.sender, sent.recipient, sent.conversation_id) == (ALPHA, BOUND_TARGET, original.conversation_id)
    assert json.loads(sent.payload)["replyTo"] == question_id
    assert {m.message_id for m in app._inbox.pending_messages(ALPHA)} >= {"different", "peer", later}
    for other, conversation in (("different", "another"), (later, original.conversation_id)):
        before = {item.message_id for item in app._inbox.pending_messages(BOUND_TARGET)}
        elsewhere = reply(entry, other)
        assert elsewhere["acknowledged"]
        row, = (item for item in app._inbox.pending_messages(BOUND_TARGET) if item.message_id not in before)
        assert (row.message_id, row.sender, row.conversation_id) == (elsewhere["replyMessageId"], ALPHA, conversation)
        assert json.loads(row.payload)["replyTo"] == other
        assert row.message_id not in _outbox_ids(app)
    assert {"different", later}.isdisjoint(m.message_id for m in app._inbox.pending_messages(ALPHA))
    assert "peer" in {m.message_id for m in app._inbox.pending_messages(ALPHA)}
    assert [m.message_id for m in app._inbox.pending_messages(BETA)] == [booted.control, "foreign"]
    personal = replace(original, recipient=members["first"], message_id="personal", idempotency_key="private")
    assert app._inbox.receive(personal).accepted
    if replacement:
        refuse(entry, "personal")
    else:
        assert reply(entry, "personal")["acknowledged"]
    settle(booted)
    assert record_ends(app, sent.message_id) == {
        ("inbox", ALPHA, BOUND_TARGET), ("sender_copies", ALPHA, BOUND_TARGET),
    }


@pytest.mark.parametrize("entry", ["alpha", "reviewer"])
def test_registered_cell_reply_returns_to_the_sender_and_device_of_each_message(
    golden_daemon, monkeypatch, entry,
):
    from dataclasses import replace
    from types import SimpleNamespace

    from mobe.core.domain.cells.actor.contracts import CellActorState
    from mobe.core.domain.cells.actor.snapshot import CellActorSnapshot
    from tests.support.members import bring_member_online

    daemon = golden_daemon(bound_owner=True, id_form=True)
    app = daemon.app
    agent = app.agents.require("alpha")
    assert agent.uri.endswith(agent.agent_id)
    actor = bring_member_online(
        app, "alpha", "ref", harness="claude", member=entry, create=False,
    )
    current = CellActorSnapshot(
        cell_id=agent.cell_id, epoch="current", revision=1, effective_revision=1,
        state=CellActorState.ACTIVE, entry_member=agent.uri if entry == "alpha" else entry,
    )
    registry = SimpleNamespace(detach=lambda: None, snapshot=lambda cell: current)
    monkeypatch.setattr(app, "_cell_actor_registry", registry, raising=False)
    original = InboxMessage(
        message_id="remote", conversation_id="remote-question", sender=REMOTE_USER,
        recipient=agent.uri, payload=b'{"message":"ready?"}', intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE, created_at_ms=time.time_ns() // 1_000_000,
        origin_node=REMOTE_DEVICE,
    )
    assert app._inbox.receive(original).accepted
    assert app._inbox.receive(replace(
        original, message_id="other", conversation_id="another", sender=OTHER_USER, origin_node=OTHER_DEVICE,
    )).accepted

    def reply(message_id):
        return app.handle("message.reply", {
            "from": actor, "sessionRef": "ref", "messageId": message_id,
            "message": "answer", "summary": "answer",
        })

    for device in (REMOTE_DEVICE, OTHER_DEVICE):
        daemon.transport.set_online(device, False)
    result = reply("remote")
    assert result["acknowledged"] and result["queued"]
    assert reply("remote") == result
    pending, = app._inbox.outbox_items()
    assert pending.message.sender == agent.uri
    assert pending.message.recipient == REMOTE_USER
    assert pending.message.reply_device == REMOTE_DEVICE
    assert [item.message_id for item in app._inbox.pending_messages(agent.uri)] == ["other"]
    second = reply("other")
    assert second["acknowledged"] and second["queued"]
    waiting = {item.message.message_id: item.message for item in app._inbox.outbox_items()}
    assert {
        key: (row.sender, row.recipient, row.reply_device, row.conversation_id) for key, row in waiting.items()
    } == {
        result["replyMessageId"]: (agent.uri, REMOTE_USER, REMOTE_DEVICE, "remote-question"),
        second["replyMessageId"]: (agent.uri, OTHER_USER, OTHER_DEVICE, "another"),
    }
    assert app._inbox.pending_messages(agent.uri) == ()
