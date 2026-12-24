"""The inbox entry behind a handoff: both writes or neither.

The first three groups replay the order of events of the second review.  Every
refusal is compared by a dump of the whole inbox file, so "nothing written" means
no row of any table.  The twin test holds the entry against the two normal calls
it replaces, and the last group pins those two calls by themselves.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.runtime.cell_results.handoff import handoff_message_id
from mobe.core.domain.cells.structure import StructureConnection
from mobe.core.domain.messaging.delivery.bodies import residue_payload
from mobe.core.domain.messaging.inbox import (
    InboxAuthorityUnavailable,
    InboxMessage,
    InboxService,
)
from mobe.core.domain.messaging.inbox.contracts.origin import OriginClaimant
from mobe.kernel import ipc_errors
from tests.daemon.inbox.authority.full_writer.support import _message, authority as authority
from tests.support.members import bring_member_online, member_refs

from ..support import (
    CODER,
    OWN_SESSION,
    REVIEWER,
    ROUTER,
    World,
    open_inbox,
    pending_ids,
    row,
    snapshot,
)
from ..test_real_rows import send_to_agent

NOW = 1_800_000_000_000
TABLES = (
    "inbox",
    "dedup",
    "delivery_status",
    "outbox",
    "sender_copies",
    "dlq",
    "harness_failure_settlements",
    "inbox_arrival_sequence",
)


def _dump(inbox: InboxService) -> tuple[str, ...]:
    return tuple(inbox._db.iterdump())


def _refused_without_a_write(world: World, *args: Any, **kwargs: Any) -> str:
    before = _dump(world.inbox)
    reason = world.refused(*args, **kwargs)
    assert _dump(world.inbox) == before
    return reason


def _before_the_write(
    world: World, monkeypatch: pytest.MonkeyPatch, happens: Callable[[], None]
) -> None:
    """Run ``happens`` once, after the caller was checked and before it writes."""

    real = world.inbox.hand_on
    waiting = [happens]

    def hand_on(source: InboxMessage, successor: InboxMessage) -> Any:
        if waiting:
            waiting.pop()()
        return real(source, successor)

    monkeypatch.setattr(world.inbox, "hand_on", hand_on)


def _drop_body(world: World, message_id: str) -> None:
    stored = world.inbox.harness_failure_original(message_id)
    assert stored is not None
    with world.inbox._db as db:
        db.execute(
            "UPDATE inbox SET payload = ? WHERE message_id = ?",
            (residue_payload(stored.payload), message_id),
        )


def test_nobody_finishes_a_handoff_after_the_next_body_was_dropped(world: World) -> None:
    own = world.agent_address
    world.cell = snapshot(members=("router", "team", "coder", "reviewer"))
    assert bring_member_online(world.app, "team", OWN_SESSION) == own
    message_id = send_to_agent(world)
    next_id = world.hand_off(ROUTER, message_id)["handoffId"]
    assert world.inbox.is_acknowledged(message_id)
    assert world.inbox.ack(CODER, next_id).acknowledged
    _drop_body(world, next_id)
    assert _refused_without_a_write(world, own, message_id) == "not_current_hop"
    world.cell = snapshot(entry="reviewer")
    for caller in (REVIEWER, ROUTER):
        assert _refused_without_a_write(world, caller, message_id) == "not_current_hop"


@pytest.mark.parametrize("trace", ["id", "key", "terminal-failure"])
def test_a_trace_of_a_vanished_foreign_row_keeps_the_work_with_its_holder(
    world: World, trace: str
) -> None:
    message_id = send_to_agent(world)
    next_id = handoff_message_id(message_id)
    now = InboxService._now_ms()
    foreign = replace(
        row(next_id if trace != "key" else "m-foreign", CODER),
        idempotency_key=f"cell-handoff:{message_id}" if trace == "key" else None,
        origin_node="node-far",
        expires_at_ms=now + 60_000,
    )
    assert world.inbox.receive(foreign).accepted
    if trace == "terminal-failure":
        world.inbox.settle_harness_failure(
            CODER, next_id, "FAILED", permanent=True, max_attempts=1, backoff_ms=(1,)
        )
        with world.inbox._db as db:
            db.execute("DELETE FROM dedup")
            db.execute("DELETE FROM delivery_status")
    with world.inbox._db as db:
        db.execute("DELETE FROM inbox WHERE message_id = ?", (foreign.message_id,))
    assert world.inbox.harness_failure_original(foreign.message_id) is None
    assert _refused_without_a_write(world, ROUTER, message_id) == "not_current_hop"
    assert pending_ids(world.inbox, world.agent_address) == [message_id]


def test_only_the_entry_that_wrote_gets_an_answer(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    message_id = send_to_agent(world)
    answers: list[dict[str, Any]] = []

    def new_entry_is_faster() -> None:
        world.cell = snapshot(
            entry="reviewer",
            connections=(StructureConnection("reviewer", frozenset({"code"}), "coder"),),
        )
        answers.append(world.hand_off(REVIEWER, message_id))

    _before_the_write(world, monkeypatch, new_entry_is_faster)
    assert world.refused(ROUTER, message_id) == "not_current_hop"
    assert [answer["duplicate"] for answer in answers] == [False]
    assert world.hand_off(REVIEWER, message_id)["duplicate"] is True
    assert pending_ids(world.inbox, CODER) == [handoff_message_id(message_id)]


def test_of_two_texts_at_once_the_written_one_succeeds(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[dict[str, Any]] = []
    _before_the_write(
        world, monkeypatch, lambda: answers.append(world.hand_off(ROUTER, "m-1", text="B"))
    )
    assert world.refused(ROUTER, "m-1", text="A") == "already_handed_off"
    assert [answer["duplicate"] for answer in answers] == [False]


def test_of_two_calls_at_once_exactly_one_writes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_ready = threading.Barrier(2, timeout=10)
    real = world.inbox.hand_on
    written: list[bool] = []
    answers: list[dict[str, Any]] = []

    def together(source: InboxMessage, successor: InboxMessage) -> Any:
        both_ready.wait()
        result = real(source, successor)
        written.append(result.accepted)
        return result

    monkeypatch.setattr(world.inbox, "hand_on", together)
    calls = [
        threading.Thread(target=lambda: answers.append(world.hand_off(ROUTER, "m-1")))
        for _ in range(2)
    ]
    for call in calls:
        call.start()
    for call in calls:
        call.join(timeout=20)
    assert sorted(written) == [False, True]
    assert sorted(answer["duplicate"] for answer in answers) == [False, True]
    assert pending_ids(world.inbox, CODER) == [handoff_message_id("m-1")]


@pytest.mark.parametrize("table", ["inbox", "dedup", "delivery_status"])
def test_an_error_between_the_writes_leaves_both_rows_as_before(
    world: World, table: str
) -> None:
    message_id = send_to_agent(world)
    with world.inbox._db as db:
        db.execute(
            f"CREATE TRIGGER stop_here BEFORE INSERT ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'stopped here'); END"
        )
    before = _dump(world.inbox)
    with pytest.raises(sqlite3.DatabaseError, match="stopped here"):
        world.hand_off(ROUTER, message_id)
    assert _dump(world.inbox) == before
    world.restart()
    assert pending_ids(world.inbox, world.agent_address) == [message_id]
    with world.inbox._db as db:
        db.execute("DROP TRIGGER stop_here")
    assert world.hand_off(ROUTER, message_id)["duplicate"] is False


def test_a_member_that_stops_before_the_write_causes_no_notice(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    message_id = send_to_agent(world)
    before = _dump(world.inbox)

    def stops() -> None:
        member_refs(world.app).refs.pop(("claude", "team", "coder"))

    _before_the_write(world, monkeypatch, stops)
    assert world.refused(ROUTER, message_id) == "next_member_unavailable"
    assert _dump(world.inbox) == before
    assert world.inbox.take_pending_link_notices() == ()


def test_the_row_must_still_be_what_the_caller_saw(world: World) -> None:
    source = world.inbox.harness_failure_original("m-1")
    assert source is not None
    before = _dump(world.inbox)
    for seen in (replace(source, summary="other"), replace(source, recipient=REVIEWER)):
        result = world.inbox.hand_on(seen, row("m-next", CODER))
        assert (result.accepted, result.code) == (False, ipc_errors.MESSAGE_ACK_UNAVAILABLE)
    assert _dump(world.inbox) == before


def test_an_expired_row_is_not_handed_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = world.inbox.harness_failure_original("m-1")
    assert source is not None
    later = InboxService._now_ms() + world.inbox.durable_ttl_ms + 1
    monkeypatch.setattr(world.inbox, "_now_ms", lambda: later)
    before = _dump(world.inbox)
    result = world.inbox.hand_on(source, row("m-next", CODER))
    assert (result.accepted, result.code) == (False, ipc_errors.MESSAGE_ACK_UNAVAILABLE)
    assert world.refused(ROUTER, "m-1") == "not_current_hop"
    assert _dump(world.inbox) == before


def test_a_finally_failed_row_is_not_handed_on(world: World) -> None:
    source = world.inbox.harness_failure_original("m-1")
    assert source is not None
    world.inbox.settle_harness_failure(
        ROUTER, "m-1", "FAILED", permanent=True, max_attempts=1, backoff_ms=(1,)
    )
    assert world.inbox.harness_failure_original("m-1") == source
    before = _dump(world.inbox)
    result = world.inbox.hand_on(source, row("m-next", CODER))
    assert (result.accepted, result.code) == (False, ipc_errors.MESSAGE_ACK_UNAVAILABLE)
    assert _dump(world.inbox) == before
    assert _refused_without_a_write(world, ROUTER, "m-1") == "not_current_hop"


def test_the_leaving_row_makes_room_for_the_next_one(world: World) -> None:
    world.inbox.max_inbox_items = 0
    assert _refused_without_a_write(world, ROUTER, "m-1") == "next_member_unavailable"
    world.inbox.max_inbox_items = 1
    assert world.hand_off(ROUTER, "m-1")["duplicate"] is False


def _twin(tmp_path: Path, name: str) -> tuple[InboxService, list[str], InboxMessage]:
    inbox = open_inbox(tmp_path / name)
    history: list[str] = []
    inbox._now_ms = lambda: NOW
    inbox._on_history_commit = lambda message: history.append(message.message_id)
    source = replace(row("m-source", ROUTER), created_at_ms=NOW)
    assert inbox.submit(source).queued
    assert inbox.receive(source).accepted
    assert inbox.outbox_count() == 1
    history.clear()
    stored = inbox.harness_failure_original("m-source")
    assert stored is not None
    return inbox, history, stored


def test_the_entry_leaves_the_same_file_as_the_two_normal_calls(tmp_path: Path) -> None:
    successor = replace(
        row("m-next", CODER), created_at_ms=NOW, idempotency_key="key", origin_node="node-1"
    )
    apart, apart_history, _ = _twin(tmp_path, "apart")
    settled = apart.ack(ROUTER, "m-source")
    received = apart.receive(successor)
    together, together_history, source = _twin(tmp_path, "together")
    result = together.hand_on(source, successor)
    try:
        assert settled.acknowledged and received.accepted
        assert result == received
        assert together_history == apart_history == ["m-next"]
        for table in TABLES:
            rows = [
                [tuple(item) for item in inbox._db.execute(f"SELECT * FROM {table}")]
                for inbox in (apart, together)
            ]
            assert rows[0] == rows[1], table
        assert together.outbox_count() == 0
    finally:
        apart.close()
        together.close()


def test_the_inbox_actor_publishes_one_change_and_releases_both_claims(
    authority: Any,
) -> None:
    facade, coordinator, _, _ = authority
    source = _message("m-1", intent="request")
    successor = replace(source, message_id="m-next", idempotency_key="key")
    assert facade.receive(source).accepted
    stored = facade.harness_failure_original("m-1")
    assert facade.claim_origin(
        source.recipient, ("m-1",), OriginClaimant.headless(source.recipient)
    )
    assert "m-1" in coordinator.read_origin_claims()
    version = facade.version

    refused = facade.hand_on(replace(stored, summary="other"), successor)
    assert (refused.accepted, facade.version) == (False, version)
    assert "m-1" in coordinator.read_origin_claims()

    assert facade.hand_on(stored, successor).accepted
    assert facade.version == version + 1
    assert coordinator.read_origin_claims() == {}
    pending = coordinator.read_pending(source.recipient)
    assert [item.message_id for item in pending] == ["m-next"]
    assert facade.hand_on(stored, successor).accepted is False


def test_a_storage_error_in_the_inbox_actor_leaves_both_rows_as_before(
    authority: Any, tmp_path: Path
) -> None:
    facade, _, _, _ = authority
    source = _message("m-1", intent="request")
    assert facade.receive(source).accepted
    stored = facade.harness_failure_original("m-1")
    observer = sqlite3.connect(tmp_path / "inbox.sqlite3")
    try:
        with observer:
            observer.execute(
                "CREATE TRIGGER stop_here BEFORE INSERT ON dedup "
                "BEGIN SELECT RAISE(ABORT, 'stopped here'); END"
            )
        before = tuple(observer.iterdump())
        with pytest.raises(InboxAuthorityUnavailable):
            facade.hand_on(stored, replace(source, message_id="m-next", idempotency_key="key"))
        assert tuple(observer.iterdump()) == before
    finally:
        observer.close()


def test_a_normal_receive_and_a_normal_settle_keep_their_effects(tmp_path: Path) -> None:
    inbox, history, _ = _twin(tmp_path, "normal")
    try:
        message = replace(row("m-new", CODER), created_at_ms=NOW, idempotency_key="key")
        inbox.max_inbox_items = 1
        full = inbox.receive(message)
        assert (full.accepted, full.acknowledged, full.code) == (False, False, "DELIVERY_REJECTED")
        inbox.max_inbox_items = 2
        got = inbox.receive(message)
        assert (got.accepted, got.acknowledged, got.wake, got.reply_owed) == (True,) * 4
        assert history == ["m-new"]
        again = inbox.receive(message)
        assert (again.accepted, again.acknowledged, again.duplicate) == (False, True, True)
        keys = {
            item[0]
            for item in inbox._db.execute("SELECT dedup_key FROM dedup WHERE message_id = 'm-new'")
        }
        assert keys == {"msgid:m-new", "idempotency:key"}

        assert (inbox.outbox_count(), inbox.ack(ROUTER, "m-source").code) == (1, None)
        assert (inbox.outbox_count(), pending_ids(inbox, ROUTER)) == (0, [])
        settled = inbox._db.execute(
            "SELECT consumed, acknowledged_at_ms, fetched_at_ms FROM inbox "
            "WHERE message_id = 'm-source'"
        ).fetchone()
        assert tuple(settled) == (1, NOW, NOW)
        repeat = inbox.ack(ROUTER, "m-source")
        assert (repeat.acknowledged, repeat.code) == (True, "MESSAGE_ALREADY_SETTLED")
        missing = inbox.ack(ROUTER, "m-none")
        assert (missing.acknowledged, missing.code) == (False, ipc_errors.MESSAGE_ACK_UNAVAILABLE)
    finally:
        inbox.close()
