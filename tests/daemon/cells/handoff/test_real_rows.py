"""Handoffs of rows as the daemon really stores them, and the ways a call can go wrong.

``message.send`` and the group delivery store a row at the agent's own address, not
at a member's.  A terminal entry member with its own name cannot read such a row
yet; these tests prove only that it can hand one on.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace
from typing import Any

import pytest

from mobe.core.app.application.messaging.inbox_surface.groups.delivery import _row
from mobe.core.app.runtime.cell_results.handoff import handoff_message_id
from mobe.core.domain.cells.structure import StructureConnection
from mobe.core.domain.messaging.conversations.groups import GroupEntry
from mobe.core.domain.messaging.delivery.bodies import residue_payload
from mobe.kernel import ipc_errors
from tests.support.members import bring_member_online, member_refs

from .support import CODER, OWN_SESSION, REVIEWER, ROUTER, World, pending_ids, row, snapshot


def _send(world: World) -> str:
    answer = world.app.handle(
        "message.send",
        {"from": "asker", "to": [world.agent_address], "summary": "work", "message": "work"},
    )
    message_id = answer["deliveries"][0]["messageId"]
    assert pending_ids(world.inbox, world.agent_address) == [message_id]
    return message_id


def _drop_body(world: World, message_id: str) -> None:
    stored = world.inbox.harness_failure_original(message_id)
    assert stored is not None
    with world.inbox._db as db:
        db.execute(
            "UPDATE inbox SET payload = ? WHERE message_id = ?",
            (residue_payload(stored.payload), message_id),
        )


def _fail_ack(world: World, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(
        world.app,
        "acknowledge_message",
        lambda *_args: {"ok": False, "code": ipc_errors.MESSAGE_ACK_UNAVAILABLE},
    )


def test_the_entry_hands_on_a_message_sent_to_the_agent(world: World) -> None:
    message_id = _send(world)
    answer = world.hand_off(ROUTER, message_id)
    assert (answer["to"], answer["duplicate"]) == (CODER, False)
    assert world.inbox.is_acknowledged(message_id)
    assert pending_ids(world.inbox, world.agent_address) == []
    assert pending_ids(world.inbox, CODER) == [answer["handoffId"]]
    assert world.hand_off(ROUTER, message_id) == {**answer, "duplicate": True}


def test_another_member_cannot_hand_on_the_agents_message(world: World) -> None:
    message_id = _send(world)
    assert world.refused(CODER, message_id, "review") == "not_current_hop"
    assert pending_ids(world.inbox, world.agent_address) == [message_id]
    world.hand_off(ROUTER, message_id)
    assert world.refused(REVIEWER, message_id) == "not_current_hop"


def test_a_row_handed_to_the_agents_own_member_is_not_the_entrys(world: World) -> None:
    own = world.agent_address
    world.cell = snapshot(
        members=("router", "team", "reviewer"),
        connections=(
            StructureConnection("router", frozenset({"code"}), "team"),
            StructureConnection("team", frozenset({"review"}), "reviewer"),
        ),
    )
    assert bring_member_online(world.app, "team", OWN_SESSION) == own
    first = world.hand_off(ROUTER, "m-1")
    assert first["to"] == own
    held = world.app._cell_delivery.interactive_admission(own)
    assert held is not None
    assert held.member == "team"
    assert world.refused(ROUTER, first["handoffId"]) == "not_current_hop"
    assert world.hand_off(own, first["handoffId"], "review")["to"] == REVIEWER


def test_an_entry_named_like_the_agent_hands_on_the_agents_message(world: World) -> None:
    own = world.agent_address
    world.cell = snapshot(
        entry="team",
        members=("team", "coder"),
        connections=(StructureConnection("team", frozenset({"code"}), "coder"),),
    )
    assert bring_member_online(world.app, "team", OWN_SESSION) == own
    assert world.hand_off(own, _send(world))["to"] == CODER


def test_a_handed_group_row_still_names_its_group_message(world: World) -> None:
    now = time.time_ns() // 1_000_000
    entry = GroupEntry(
        entry_id="entry-1",
        conversation_id="g.groupexampleaaaaaaaaaaaaaa",
        message_class="interaction",
        sender="user:op",
        created_at_ms=now,
        recorded_at_ms=now,
        writer="node-1",
        summary="work",
        body=b"work",
        mentions=("a.member",),
    )
    source = _row(entry, "a.member", "user:op", world.agent_address)
    assert world.app._local_delivery.deliver(source)
    answer = world.hand_off(ROUTER, source.message_id)
    handed = world.inbox.harness_failure_original(answer["handoffId"])
    assert handed is not None
    body = json.loads(handed.payload)
    assert (body["groupMessageId"], body["mentions"]) == ("entry-1", ["a.member"])
    assert handed.conversation_id == entry.conversation_id
    assert body["message"] == "please build"


def test_a_dormant_member_is_refused_without_telling_the_sender(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    member_refs(world.app).refs.pop(("claude", "team", "coder"))
    assert CODER in world.app._interactive_member_actors()
    assert world.refused(ROUTER, "m-1") == "next_member_unavailable"
    assert world.inbox.take_pending_link_notices() == ()
    assert world.inbox.harness_failure_original(handoff_message_id("m-1")) is None
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]

    control = world.inbox.receive(row("m-control", CODER))
    assert control.code == ipc_errors.TARGET_UNRESOLVED
    assert len(world.inbox.take_pending_link_notices()) == 1


def test_a_reworded_repeat_after_a_stop_closes_the_source(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        _fail_ack(world, patch)
        assert world.refused(ROUTER, "m-1") == "source_not_settled"
    world.restart()
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]
    assert world.refused(ROUTER, "m-1", text="please build it") == "already_handed_off"
    assert pending_ids(world.inbox, ROUTER) == []
    assert pending_ids(world.inbox, CODER) == [handoff_message_id("m-1")]


def test_a_repeat_closes_the_source_after_the_next_body_was_dropped(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    message_id = _send(world)
    with monkeypatch.context() as patch:
        _fail_ack(world, patch)
        assert world.refused(ROUTER, message_id) == "source_not_settled"
    next_id = handoff_message_id(message_id)
    assert world.inbox.ack(CODER, next_id).acknowledged
    _drop_body(world, next_id)
    assert world.refused(REVIEWER, message_id) == "not_current_hop"
    assert pending_ids(world.inbox, world.agent_address) == [message_id]
    assert world.refused(ROUTER, message_id) == "already_handed_off"
    assert pending_ids(world.inbox, world.agent_address) == []


def test_a_foreign_row_under_the_next_id_does_not_close_the_source(world: World) -> None:
    foreign = replace(
        row(handoff_message_id("m-1"), CODER),
        idempotency_key="cell-handoff:m-1",
        origin_node="node-far",
    )
    assert world.inbox.receive(foreign).accepted
    assert world.refused(ROUTER, "m-1") == "not_current_hop"
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]


def test_a_repeat_answers_after_the_source_row_is_gone(world: World) -> None:
    first = world.hand_off(ROUTER, "m-1")
    with world.inbox._db as db:
        db.execute("DELETE FROM inbox WHERE message_id = ?", ("m-1",))
    assert world.hand_off(ROUTER, "m-1") == {**first, "duplicate": True}
    assert world.refused(REVIEWER, "m-1") == "not_current_hop"


def test_of_two_calls_at_once_one_is_the_duplicate(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_ready = threading.Barrier(2, timeout=10)
    deliver = world.app._local_delivery.deliver
    answers: list[dict[str, Any]] = []

    def together(message: Any) -> bool:
        both_ready.wait()
        return deliver(message)

    monkeypatch.setattr(world.app._local_delivery, "deliver", together)
    calls = [
        threading.Thread(target=lambda: answers.append(world.hand_off(ROUTER, "m-1")))
        for _ in range(2)
    ]
    for call in calls:
        call.start()
    for call in calls:
        call.join(timeout=20)
    assert sorted(answer["duplicate"] for answer in answers) == [False, True]
    assert pending_ids(world.inbox, CODER) == [handoff_message_id("m-1")]


@pytest.mark.parametrize("field", ["message_id", "label", "text"])
def test_text_that_is_not_utf8_is_an_invalid_request(world: World, field: str) -> None:
    values = {"message_id": "m-1", "label": "code", "text": "please build"}
    values[field] = "x\ud800"
    assert world.refused(ROUTER, **values) == "invalid_request"
    assert pending_ids(world.inbox, ROUTER) == ["m-1"]


def test_an_adapter_is_not_a_next_member(world: World) -> None:
    world.cell = snapshot(
        members=("router", "lark"),
        adapters=("lark",),
        connections=(StructureConnection("router", frozenset({"code"}), "lark"),),
    )
    assert world.refused(ROUTER, "m-1") == "no_next_member"


def test_a_member_name_that_makes_no_address_is_unavailable(world: World) -> None:
    other = "agent:op:node-1:other"
    world.cell = snapshot(
        members=("router", other),
        connections=(StructureConnection("router", frozenset({"code"}), other),),
    )
    assert world.refused(ROUTER, "m-1") == "next_member_unavailable"
