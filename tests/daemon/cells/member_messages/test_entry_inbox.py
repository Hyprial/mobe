"""The entry member in a terminal reads and answers the Agent's mail (#2467).

A message from outside is kept at the Agent's address.  A named member has an
address of its own, so a named entry never saw such a message, and no error said
so.  The entry is asked for at every request: these tests change it in between.
The signed-in user has a stable uid from the home's account; only the registration
of that uid with the local delivery is a stand-in.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.batch import capture_batch
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.daemon.conversations.user_target.user_target_support import BOUND_TARGET, pin_owner

from .support import Cells, batch_ids


@pytest.fixture
def team(cells: Cells) -> tuple[str, str, str]:
    cells.publish("team", "router", "router", "coder")
    return cells.agent("team"), cells.start("team", "router"), cells.start("team", "coder")


def test_the_entry_is_told_reads_and_answers_as_the_agent(cells: Cells, team) -> None:
    agent, router, _ = team
    asker = cells.agent("asker")
    cells.use_daemon_inbox()
    message = cells.send(asker, agent)

    waited = cells.app.handle("message.pending.wait", cells.signed(router, holdMs=0))
    assert waited["changed"] is True
    assert cells.listed(router) == [message]
    shown = cells.batch(router)
    assert batch_ids(shown) == [message] and "please look" in shown["delivery"]["text"]
    assert cells.reply(router, message)["acknowledged"] is True

    (answer,) = cells.rows(asker)
    assert (answer.sender, answer.intent) == (agent, "reply")
    assert json.loads(answer.payload)["replyTo"] == message
    assert cells.rows(agent) == [] and cells.listed(router) == []


def test_a_signed_in_user_writes_and_the_entry_answers_as_the_agent(cells: Cells, team, monkeypatch) -> None:
    agent, router, coder = team
    app = cells.app
    pin_owner(app, monkeypatch, app.owner)
    registered: list[str] = []
    monkeypatch.setattr(app, "_local_delivery", SimpleNamespace(
        register_actor=lambda target: registered.append(target) or SimpleNamespace(close=lambda: None)))
    sent = app.handle(
        "message.send", {"from": BOUND_TARGET, "to": [agent], "summary": "question", "message": "question"},
        _trusted_message_origin="ipc",
    )
    message = sent["deliveries"][0]["messageId"]

    assert cells.listed(router) == [message] and cells.listed(coder) == []
    assert cells.reply(router, message)["replied"] is True

    (answer,) = cells.rows(BOUND_TARGET)
    assert (answer.sender, answer.intent) == (agent, "reply")
    assert json.loads(answer.payload)["replyTo"] == message
    assert registered == [BOUND_TARGET] and cells.rows(agent) == []


def test_the_shape_the_gui_builds_reaches_its_named_entry(cells: Cells) -> None:
    """The GUI adds a named harness beside the Agent's own member and makes it the entry."""

    agent = cells.agent("team")
    cells.publish("team", "harness", agent, "harness")
    entry = cells.start("team", "harness")
    message = cells.send(cells.agent("asker"), agent)

    assert batch_ids(cells.batch(entry)) == [message]
    assert cells.reply(entry, message)["replied"] is True


def test_a_member_that_is_not_the_entry_reads_and_answers_nothing(cells: Cells, team) -> None:
    agent, _, coder = team
    message = cells.send(cells.agent("asker"), agent)

    assert cells.listed(coder) == [] and batch_ids(cells.batch(coder)) == []
    assert cells.app.handle("message.ack", cells.signed(coder, messageId=message))["ok"] is False
    with pytest.raises(DaemonRequestError) as body:
        cells.app.handle("message.read_body", cells.signed(coder, messageId=message))
    assert body.value.code == ipc_errors.MESSAGE_BODY_UNAVAILABLE
    with pytest.raises(DaemonRequestError) as refused:
        cells.reply(coder, message)
    assert refused.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert [row.message_id for row in cells.rows(agent)] == [message]


def test_the_agents_own_member_reads_nothing_beside_a_named_entry(cells: Cells) -> None:
    agent = cells.agent("team")
    cells.publish("team", agent, agent, "router")
    own = cells.start("team")
    message = cells.send(cells.agent("asker"), agent)
    before = cells.batch(own)
    assert batch_ids(before) == [message]

    cells.publish("team", "router", agent, "router")

    assert cells.listed(own) == []
    assert batch_ids(cells.batch(own, afterCursor=before["cursor"])) == []
    with pytest.raises(DaemonRequestError) as refused:
        cells.reply(own, message)
    assert "entry member" in str(refused.value)


def test_an_unknown_message_is_no_question_of_the_entry_for_the_entry(cells: Cells, team) -> None:
    _, router, coder = team
    texts = []
    for member in (router, coder):
        with pytest.raises(DaemonRequestError) as refused:
            cells.reply(member, "no-such-message")
        assert refused.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
        texts.append(str(refused.value))

    assert "entry member" not in texts[0] and "only by the entry member" in texts[1]


def test_a_new_entry_takes_over_at_the_next_request(cells: Cells, team) -> None:
    agent, router, coder = team
    asker = cells.agent("asker")
    taken = cells.send(asker, agent, "taken by the old entry")
    old = cells.batch(router)
    unread = cells.send(asker, agent, "nobody read this")
    assert batch_ids(old) == [taken]

    cells.publish("team", "coder", "router", "coder")

    assert cells.listed(router) == []
    assert batch_ids(cells.batch(router, cursor=old["cursor"])) == []
    with pytest.raises(DaemonRequestError) as refused:
        cells.reply(router, taken)
    assert refused.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert "only by the entry member" in str(refused.value)
    assert cells.listed(coder) == [taken, unread]
    assert cells.reply(coder, taken)["acknowledged"] is True
    assert {row.sender for row in cells.rows(asker)} == {agent}


@pytest.fixture
def new_entry(cells: Cells, team) -> tuple[str, str, str, str]:
    """``coder`` had a batch of its own, then became the entry; its cursor is newer than the mail."""

    agent, router, coder = team
    asker = cells.agent("asker")
    taken = cells.send(asker, agent, "taken by the old entry")
    assert batch_ids(cells.batch(router)) == [taken]
    unread = cells.send(asker, agent, "nobody read this")
    own = cells.send(router, coder, "for the coder")
    given = cells.batch(coder)
    assert batch_ids(given) == [own]
    return coder, given["cursor"], taken, unread


def test_a_running_member_that_becomes_the_entry_is_shown_older_unread_mail(cells: Cells, new_entry) -> None:
    coder, cursor, taken, unread = new_entry
    cells.publish("team", "coder", "router", "coder")

    after = cells.batch(coder, afterCursor=cursor)

    assert batch_ids(after) == [unread]
    assert batch_ids(cells.batch(coder, afterCursor=after["cursor"])) == []
    assert {taken, unread} < set(batch_ids(cells.batch(coder)))


def test_older_mail_comes_again_when_the_answer_was_lost(cells: Cells, new_entry) -> None:
    """The reader never got the first answer, so it asks again with the cursor it still has."""

    coder, cursor, _, unread = new_entry
    cells.publish("team", "coder", "router", "coder")
    lost = cells.batch(coder, afterCursor=cursor)
    assert batch_ids(lost) == [unread]
    newer = cells.send(cells.agent("asker"), cells.agent("team"), "newer")

    again = cells.batch(coder, afterCursor=cursor)

    assert batch_ids(again) == [unread, newer]
    assert batch_ids(cells.batch(coder, afterCursor=again["cursor"])) == []


def test_mail_the_old_entry_took_after_the_new_ones_last_batch_is_shown_once(cells: Cells, new_entry) -> None:
    """The daemon keeps when a row was given, not to whom, so it counts as not confirmed."""

    coder, cursor, taken, unread = new_entry
    router = coder.replace("@coder", "@router")
    assert batch_ids(cells.batch(router)) == [taken, unread]
    cells.publish("team", "coder", "router", "coder")

    after = cells.batch(coder, afterCursor=cursor)

    assert batch_ids(after) == [unread]
    assert batch_ids(cells.batch(coder, afterCursor=after["cursor"])) == []


def test_mail_waits_through_a_restart(cells: Cells, team) -> None:
    agent, router, _ = team
    message = cells.send(cells.agent("asker"), agent)
    cells.reopen_inbox()
    published = dict(cells.snapshots)
    cells.snapshots.clear()
    assert cells.listed(router) == []

    cells.snapshots.update(published)

    assert batch_ids(cells.batch(router)) == [message]
    assert cells.reply(router, message)["acknowledged"] is True


def test_a_batch_that_was_given_is_not_given_again(cells: Cells, team) -> None:
    """Sending its cursor confirms a batch; no reply or ack is needed."""

    agent, router, _ = team
    asker = cells.agent("asker")
    first = cells.send(asker, agent, "first")
    given = cells.batch(router)
    assert batch_ids(given) == [first]
    second = cells.send(asker, agent, "second")

    after = cells.batch(router, afterCursor=given["cursor"])

    assert batch_ids(after) == [second]
    assert batch_ids(cells.batch(router, afterCursor=after["cursor"])) == []
    assert batch_ids(cells.batch(router, cursor=given["cursor"])) == [first]
    assert [row.message_id for row in cells.rows(agent)] == [first, second]


def _notice(cells: Cells, address: str, message_id: str) -> str:
    assert cells.app._inbox.receive_system_notice(InboxMessage(
        message_id=message_id, conversation_id="c-notice", sender=cells.agent("asker"), recipient=address,
        payload=b'{"message":"notice"}', intent="system", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=1,
    ))
    return message_id


def _batch_that_is_cleared(cells: Cells, address: str, cursor: str, notice_id: str) -> str:
    """Give a batch that holds one notice and ack it: the daemon deletes the row at once."""

    notice = _notice(cells, address, notice_id)
    given = cells.batch(address, afterCursor=cursor)
    assert batch_ids(given) == [notice]
    assert cells.app.handle("message.ack", cells.signed(address, messageId=notice))["ok"] is True
    assert batch_ids(cells.batch(address, cursor=given["cursor"])) == []
    return given["cursor"]


def test_an_answered_batch_does_not_bring_older_mail_again(cells: Cells, team) -> None:
    """An answered row stays in the inbox, so the daemon still knows when its batch was given."""

    agent, router, _ = team
    asker = cells.agent("asker")
    waiting = cells.send(asker, agent, "not answered yet")
    first = cells.batch(router)
    answered = cells.send(asker, agent, "answered at once")
    second = cells.batch(router, afterCursor=first["cursor"])
    assert batch_ids(second) == [answered]
    assert cells.reply(router, answered)["acknowledged"] is True

    assert batch_ids(cells.batch(router, afterCursor=second["cursor"])) == []
    assert cells.listed(router) == [waiting]


def test_a_cleared_batch_brings_unanswered_mail_again_once_and_not_at_every_poll(cells: Cells, team) -> None:
    agent, router, _ = team
    waiting = cells.send(cells.agent("asker"), agent, "not answered yet")
    first = cells.batch(router)
    assert batch_ids(first) == [waiting]
    cleared = _batch_that_is_cleared(cells, router, first["cursor"], "n-1")

    again = cells.batch(router, afterCursor=cleared)

    assert batch_ids(again) == [waiting]
    for _ in range(3):
        assert batch_ids(cells.batch(router, afterCursor=again["cursor"])) == []


def test_each_further_cleared_batch_brings_unanswered_mail_once_more(cells: Cells, team) -> None:
    """A known limit: once per batch without a kept row, until the mail is answered."""

    agent, router, _ = team
    waiting = cells.send(cells.agent("asker"), agent, "not answered yet")
    cursor = cells.batch(router)["cursor"]
    for notice_id in ("n-1", "n-2"):
        cleared = _batch_that_is_cleared(cells, router, cursor, notice_id)
        again = cells.batch(router, afterCursor=cleared)
        assert batch_ids(again) == [waiting]
        cursor = again["cursor"]
    assert cells.reply(router, waiting)["acknowledged"] is True

    cleared = _batch_that_is_cleared(cells, router, cursor, "n-3")

    assert batch_ids(cells.batch(router, afterCursor=cleared)) == []


def test_the_entry_changes_while_the_old_one_answers(cells: Cells, team, monkeypatch) -> None:
    agent, router, _ = team
    asker = cells.agent("asker")
    message = cells.send(asker, agent)
    pending = cells.app._inbox.pending_messages

    def found_then_replaced(key: str, **options):
        rows = pending(key, **options)
        if key == agent:
            cells.publish("team", "coder", "router", "coder")
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(cells.app._inbox, "pending_messages", found_then_replaced)
        with pytest.raises(DaemonRequestError) as refused:
            cells.reply(router, message)

    assert refused.value.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert cells.rows(asker) == []
    assert [row.message_id for row in cells.rows(agent)] == [message]


def test_a_user_with_two_addresses_reads_as_before(cells: Cells) -> None:
    """The user also reads two addresses; a newer cursor still skips older mail there."""

    inbox, sender = cells.app._inbox, cells.agent("asker")
    keys = ("user:op", "user:u.bound")

    def receive(message_id: str, recipient: str) -> None:
        assert inbox.receive(InboxMessage(
            message_id=message_id, conversation_id="c-user", sender=sender, recipient=recipient,
            payload=b'{"message":"hi"}', intent="request", lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
            idempotency_key=message_id, created_at_ms=1,
        )).accepted

    receive("m-first", keys[0])
    given = capture_batch(inbox, keys[0], keys=keys[:1]).response
    assert batch_ids(given) == ["m-first"]
    receive("m-older", keys[1])
    receive("m-second", keys[0])
    newer = capture_batch(inbox, keys[0], keys=keys[:1], after_token=given["cursor"]).response
    assert batch_ids(newer) == ["m-second"]
    receive("m-newer", keys[1])

    after = capture_batch(inbox, keys[0], keys=keys, after_token=newer["cursor"]).response

    assert batch_ids(after) == ["m-newer"]
