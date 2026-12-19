"""Direct-message queue history cutover over inbox, outbox and sender_copies.

Pins the one-time persisted per-source position floor recorded on first open
before new writes: pre-switch inbox, outbox and sender_copies rows do not leak
via queue fallback in conversations.list / conversations.history or into the
recorder interaction feed, while delivery/settlement and post-switch queue
visibility stay intact across restarts and after pruning pre-switch rows,
without deleting or converting existing rows.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.messaging.conversations import conversation_cell_id
from mobe.core.domain.messaging.conversations.keys import direct_key
from mobe.core.domain.messaging.delivery import SOURCE_INBOX, SOURCE_SENDER_COPY
from mobe.core.domain.messaging.inbox import (
    ConsumptionState,
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    DeliveryLifecycle,
    InboxMessage,
    InboxReadProjection,
    InboxService,
    MemoryDeliveryTransport,
)
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.support.actor_hosts import new_actor_host
from tests.support.golden.app import (
    ALPHA,
    BETA,
    OWNER,
    SESSIONS,
    build_golden_daemon,
    close_golden_daemon,
    release_determinism,
)

OWNER_PRINCIPAL = f"user:{OWNER}"
REMOTE_PEER = f"agent:{OWNER}:node-2:remote"
CONVERSATION = "conv-cutover"
SOURCE_OUTBOX = "outbox"


class _Events:
    def publish(self, event: object) -> None:
        pass


class _ControllableTransport(MemoryDeliveryTransport):
    def __init__(self) -> None:
        super().__init__()
        self.online_recipients: set[str] = set()
        self.fail_deliver: set[str] = set()
        self.delivered: list[str] = []

    def is_online(self, recipient: str) -> bool:
        return recipient in self.online_recipients

    def deliver(self, message: InboxMessage) -> bool:
        if message.recipient not in self.online_recipients or message.recipient in self.fail_deliver:
            return False
        self.delivered.append(message.message_id)
        return True


def _msg(
    message_id: str,
    *,
    sender: str = ALPHA,
    recipient: str = BETA,
    lifecycle: DeliveryLifecycle = DeliveryLifecycle.DURABLE_SERVICE,
    created_at_ms: int = 1_000,
    text: str | None = None,
    idempotency_key: str | None = None,
    reply_device: str | None = None,
) -> InboxMessage:
    payload = json.dumps(
        {"message": text or f"body {message_id}", "origin": {"kind": "agent"}},
        separators=(",", ":"),
    ).encode()
    return InboxMessage(
        message_id=message_id,
        conversation_id=CONVERSATION,
        sender=sender,
        recipient=recipient,
        payload=payload,
        intent="request",
        lifecycle=lifecycle,
        created_at_ms=created_at_ms,
        idempotency_key=idempotency_key or f"idem-{message_id}",
        reply_device=reply_device,
    )


def _open(database: Path, transport: MemoryDeliveryTransport | None = None) -> DeliveryCustodyFacade:
    return DeliveryCustodyFacade(
        DeliveryCustodyCoordinator(
            database, transport or MemoryDeliveryTransport(), _Events(), actor_host=new_actor_host()
        ),
        database,
    )


def _drop_cutover(database: Path) -> None:
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DROP TABLE IF EXISTS history_cutover")


def _read_floors(database: Path) -> dict[str, int]:
    with closing(sqlite3.connect(database)) as db:
        rows = db.execute("SELECT source, floor_position FROM history_cutover").fetchall()
    return {str(source): int(position) for source, position in rows}


def _row_ids(database: Path, table: str) -> set[str]:
    with closing(sqlite3.connect(database)) as db:
        return {str(row[0]) for row in db.execute(f"SELECT message_id FROM {table}").fetchall()}


def _hist_ids(facade: DeliveryCustodyFacade, participant: str) -> list[str]:
    return [m.message_id for m in facade.conversation_messages(participant, CONVERSATION)]


def _feed_ids(facade: DeliveryCustodyFacade, source: str, after: int = 0) -> list[str]:
    return [r.message.message_id for r in facade.interaction_rows_after(source, after).rows]


def test_conversation_history_preserves_agent_direct_route(tmp_path):
    database = tmp_path / "inbox.sqlite3"
    route = "agent-dm:" + "a" * 64
    facade = _open(database)
    message = _msg(
        "agent-direct-history",
        sender=REMOTE_PEER,
        recipient="user:u.ou_" + "a" * 32,
        idempotency_key="agent-key",
        reply_device=route,
    )
    try:
        assert facade.submit(message).accepted
        [stored] = facade.conversation_messages(REMOTE_PEER, CONVERSATION)
        assert stored.reply_device == route
        assert stored.agent_direct
    finally:
        facade.close()


def _session(actor: str, name: str) -> dict[str, str]:
    return {"from": actor, "sessionRef": SESSIONS[name]}


def _copy_inbox(source_db: Path, target_root: Path) -> Path:
    state = target_root / "home" / "state"
    state.mkdir(parents=True, exist_ok=True)
    target_db = state / "inbox.sqlite3"
    shutil.copy2(source_db, target_db)
    return target_db


def _list_convos(app: Any, actor: str, name: str) -> list[dict[str, Any]]:
    return METHOD_REGISTRY.invoke(app, "conversations.list", _session(actor, name))["conversations"]


def _history_entries(app: Any, actor: str, name: str, cell_id: str) -> list[dict[str, Any]]:
    return METHOD_REGISTRY.invoke(
        app,
        "conversations.history",
        {**_session(actor, name), "conversationId": cell_id, "limit": 50},
    )["entries"]


def test_pre_switch_rows_hidden_from_history_and_recorder_across_reopen(tmp_path: Path) -> None:
    database = tmp_path / "inbox.sqlite3"
    seed = _ControllableTransport()
    seed.online_recipients.add(REMOTE_PEER)
    with closing(InboxService(database, seed)) as old:
        assert old.receive(_msg("m-old-acked", created_at_ms=1_000), now_ms=1_000).accepted
        assert old.ack(BETA, "m-old-acked").acknowledged
        assert old.receive(_msg("m-old-pending", created_at_ms=2_000), now_ms=2_000).accepted
        assert old.submit(_msg("m-old-remote", recipient=REMOTE_PEER, created_at_ms=3_000), now_ms=3_000).accepted
        seed.online_recipients.discard(REMOTE_PEER)
        assert old.submit(_msg("m-old-outbox", recipient=REMOTE_PEER, created_at_ms=4_000), now_ms=4_000).queued

    _drop_cutover(database)
    expected = {SOURCE_INBOX: 2, SOURCE_OUTBOX: 1, SOURCE_SENDER_COPY: 2}

    transport = _ControllableTransport()
    facade = _open(database, transport)
    try:
        assert _read_floors(database) == expected and facade.history_cutover_floors() == expected
        assert _row_ids(database, "inbox") == {"m-old-acked", "m-old-pending"}
        assert _row_ids(database, "sender_copies") == {"m-old-remote", "m-old-outbox"}
        assert _row_ids(database, "outbox") == {"m-old-outbox"}
        assert facade.conversation_groups(ALPHA) == () and facade.conversation_groups(BETA) == ()
        assert _hist_ids(facade, ALPHA) == [] and _hist_ids(facade, BETA) == []
        assert InboxReadProjection(database).conversation_messages(ALPHA, CONVERSATION) == ()

        inbox_page = facade.interaction_rows_after(SOURCE_INBOX, 0)
        copy_page = facade.interaction_rows_after(SOURCE_SENDER_COPY, 0)
        assert inbox_page.rows == () and inbox_page.cursor == 2
        assert copy_page.rows == () and copy_page.cursor == 2
        assert all(facade.interaction_row_at(SOURCE_INBOX, pos) is None for pos in (1, 2))
        assert all(facade.interaction_row_at(SOURCE_SENDER_COPY, pos) is None for pos in (1, 2))

        assert facade.receive(_msg("m-new-inbox", created_at_ms=5_000), now_ms=5_000).accepted
        transport.online_recipients.add(REMOTE_PEER)
        assert facade.submit(_msg("m-new-remote", recipient=REMOTE_PEER, created_at_ms=6_000), now_ms=6_000).accepted
        transport.online_recipients.discard(REMOTE_PEER)
        assert facade.submit(_msg("m-new-outbox", recipient=REMOTE_PEER, created_at_ms=7_000), now_ms=7_000).queued

        assert _hist_ids(facade, ALPHA) == ["m-new-inbox", "m-new-remote", "m-new-outbox"]
        assert _hist_ids(facade, BETA) == ["m-new-inbox"]
        inbox_after = facade.interaction_rows_after(SOURCE_INBOX, 0)
        copy_after = facade.interaction_rows_after(SOURCE_SENDER_COPY, 0)
        assert [r.message.message_id for r in inbox_after.rows] == ["m-new-inbox"] and inbox_after.cursor == 3
        assert [r.message.message_id for r in copy_after.rows] == ["m-new-remote", "m-new-outbox"] and copy_after.cursor == 4
        assert facade.interaction_row_at(SOURCE_INBOX, 3) is not None
        assert facade.interaction_row_at(SOURCE_SENDER_COPY, 3) is not None
    finally:
        facade.close()

    reopened = _open(database)
    try:
        assert _read_floors(database) == expected and reopened.history_cutover_floors() == expected
        assert _hist_ids(reopened, ALPHA) == ["m-new-inbox", "m-new-remote", "m-new-outbox"]
        assert _hist_ids(reopened, BETA) == ["m-new-inbox"]
        assert _feed_ids(reopened, SOURCE_INBOX) == ["m-new-inbox"]
        assert _feed_ids(reopened, SOURCE_SENDER_COPY) == ["m-new-remote", "m-new-outbox"]
        assert reopened.interaction_row_at(SOURCE_INBOX, 2) is None
        assert reopened.interaction_row_at(SOURCE_SENDER_COPY, 2) is None
        assert reopened.interaction_row_at(SOURCE_INBOX, 3) is not None
    finally:
        reopened.close()


def test_pre_switch_rows_preserve_delivery_and_settlement(tmp_path: Path) -> None:
    database = tmp_path / "inbox.sqlite3"
    with closing(InboxService(database, _ControllableTransport())) as old:
        assert old.receive(_msg("m-old-pending", created_at_ms=1_000), now_ms=1_000).accepted
        assert old.submit(
            _msg("m-old-outbox", recipient=REMOTE_PEER, created_at_ms=2_000, idempotency_key=f"op-old:{REMOTE_PEER}:0"),
            now_ms=2_000,
        ).queued

    _drop_cutover(database)

    transport = _ControllableTransport()
    facade = _open(database, transport)
    try:
        assert facade.pending_count(BETA) == 1
        assert [m.message_id for m in facade.pending_messages(BETA, now_ms=2_500)] == ["m-old-pending"]
        assert [m.message_id for m in facade.dispatchable_messages(BETA, now_ms=2_500)] == ["m-old-pending"]
        assert facade.consumption_state("m-old-pending") is ConsumptionState.PENDING
        retained = facade.retained_body("m-old-pending")
        assert retained is not None and retained.message_id == "m-old-pending"
        correlated = facade.correlated_request(
            recipient=REMOTE_PEER, operation_key="op-old", request_message_id="m-old-outbox"
        )
        assert correlated is not None and correlated.sender == ALPHA
        looked_up = facade.lookup_send(
            sender=ALPHA, conversation_id=CONVERSATION, target=REMOTE_PEER, text="body m-old-outbox", idempotency_key="op-old"
        )
        assert looked_up["status"] == "accepted" and looked_up["messageId"] == "m-old-outbox"

        assert [m.message_id for m in facade.fetch_pending(BETA, now_ms=3_000)] == ["m-old-pending"]
        assert facade.ack(BETA, "m-old-pending").acknowledged
        assert facade.consumption_state("m-old-pending") is ConsumptionState.CONSUMED and facade.pending_count(BETA) == 0

        outbox_items = facade.outbox_items()
        assert [item.message.message_id for item in outbox_items] == ["m-old-outbox"]
        transport.online_recipients.add(REMOTE_PEER)
        results = facade.retry_due(now_ms=outbox_items[0].next_attempt_ms)
        assert any(r.message_id == "m-old-outbox" and r.accepted and not r.queued for r in results)
        assert transport.delivered == ["m-old-outbox"] and facade.outbox_count() == 0

        assert facade.conversation_groups(ALPHA) == () and facade.conversation_groups(BETA) == ()
        assert _hist_ids(facade, ALPHA) == [] and _hist_ids(facade, BETA) == []
        assert _feed_ids(facade, SOURCE_INBOX) == [] and _feed_ids(facade, SOURCE_SENDER_COPY) == []
    finally:
        facade.close()


def test_daemon_conversations_list_history_cutover_and_reply_across_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = direct_key(ALPHA, BETA)
    assert key is not None
    cell_id = conversation_cell_id(OWNER_PRINCIPAL, key.id, CONVERSATION)

    run_old = tmp_path / "run-old"
    run_old.mkdir()
    daemon = build_golden_daemon(run_old, monkeypatch)
    try:
        old_sent = daemon.app.handle(
            "message.send",
            {
                **_session(ALPHA, "alpha"),
                "to": [BETA],
                "summary": "before cutover",
                "message": "old direct message",
                "conversationId": CONVERSATION,
                "idempotencyKey": "cutover-old-1",
            },
        )
        old_id = str(old_sent["messageId"])
        old_db = daemon.app.state_dir / "inbox.sqlite3"
    finally:
        close_golden_daemon(daemon.app)
        release_determinism()

    run_cutover = tmp_path / "run-cutover"
    run_cutover.mkdir()
    cutover_db = _copy_inbox(old_db, run_cutover)
    _drop_cutover(cutover_db)

    reopened = build_golden_daemon(run_cutover, monkeypatch)
    try:
        assert _list_convos(reopened.app, ALPHA, "alpha") == []
        assert _list_convos(reopened.app, BETA, "beta") == []
        assert _history_entries(reopened.app, ALPHA, "alpha", cell_id) == []

        replied = reopened.app.handle(
            "message.reply",
            {**_session(BETA, "beta"), "messageId": old_id, "summary": "after", "message": "new reply"},
        )
        assert replied["replied"] is True and replied["acknowledged"] is True
        reply_id = str(replied["replyMessageId"])

        listed = _list_convos(reopened.app, ALPHA, "alpha")
        assert [row["conversationId"] for row in listed] == [cell_id] and listed[0]["messages"] == 1
        assert [e["messageId"] for e in _history_entries(reopened.app, ALPHA, "alpha", cell_id)] == [reply_id]
    finally:
        close_golden_daemon(reopened.app)
        release_determinism()

    run_restarted = tmp_path / "run-restarted"
    run_restarted.mkdir()
    _copy_inbox(cutover_db, run_restarted)
    restarted = build_golden_daemon(run_restarted, monkeypatch)
    try:
        listed = _list_convos(restarted.app, ALPHA, "alpha")
        assert [row["conversationId"] for row in listed] == [cell_id] and listed[0]["messages"] == 1
        assert [e["messageId"] for e in _history_entries(restarted.app, ALPHA, "alpha", cell_id)] == [reply_id]
    finally:
        close_golden_daemon(restarted.app)
        release_determinism()


def test_fresh_database_records_zero_floors_and_validates_feed_bounds(tmp_path: Path) -> None:
    database = tmp_path / "fresh.sqlite3"
    facade = _open(database)
    try:
        assert _read_floors(database) == {SOURCE_INBOX: 0, SOURCE_OUTBOX: 0, SOURCE_SENDER_COPY: 0}
        assert facade.receive(_msg("m-fresh", created_at_ms=1_000), now_ms=1_000).accepted
        assert _hist_ids(facade, BETA) == ["m-fresh"] and _feed_ids(facade, SOURCE_INBOX) == ["m-fresh"]
        with pytest.raises(ValueError, match="source"):
            facade.interaction_rows_after("bogus", 0)
        with pytest.raises(ValueError, match="after"):
            facade.interaction_rows_after(SOURCE_INBOX, -1)
        with pytest.raises(ValueError, match="after"):
            facade.interaction_rows_after(SOURCE_INBOX, True)
        with pytest.raises(ValueError, match="source"):
            facade.interaction_row_at("bogus", 1)
    finally:
        facade.close()


def test_pre_switch_expiry_prune_and_consumed_message_id_reuse(tmp_path: Path) -> None:
    database = tmp_path / "reuse.sqlite3"
    with closing(InboxService(database, MemoryDeliveryTransport())) as old:
        assert old.receive(_msg("m-reused", created_at_ms=1_000, idempotency_key="idem-old-1"), now_ms=1_000).accepted
        assert old.ack(BETA, "m-reused").acknowledged
        assert old.receive(_msg("m-expired", created_at_ms=2_000, idempotency_key="idem-old-2"), now_ms=2_000).accepted

    _drop_cutover(database)

    facade = _open(database)
    try:
        assert facade.history_cutover_floors() == {SOURCE_INBOX: 2, SOURCE_OUTBOX: 0, SOURCE_SENDER_COPY: 0}
        assert _hist_ids(facade, BETA) == [] and _feed_ids(facade, SOURCE_INBOX) == []

        pruned = facade.prune_inbox(now_ms=2_000 + InboxService.durable_ttl_ms + 1_000)
        assert [item.message_id for item in pruned] == ["m-expired"]

        after_dedup = 1_000 + InboxService.dedup_window_ms + 1_000
        assert facade.receive(
            _msg("m-reused", created_at_ms=after_dedup, idempotency_key="idem-new-1", text="post-switch"),
            now_ms=after_dedup,
        ).accepted
        messages = facade.conversation_messages(BETA, CONVERSATION)
        assert [m.message_id for m in messages] == ["m-reused"]
        assert json.loads(messages[0].payload)["message"] == "post-switch"
        feed = facade.interaction_rows_after(SOURCE_INBOX, 0)
        assert [r.message.message_id for r in feed.rows] == ["m-reused"] and feed.rows[0].position > 2
    finally:
        facade.close()


def test_new_rows_stay_visible_after_all_pre_switch_rows_pruned_or_removed(tmp_path: Path) -> None:
    database = tmp_path / "pruned.sqlite3"
    with closing(InboxService(database, _ControllableTransport())) as old:
        assert old.receive(_msg("m-old-in-1", created_at_ms=1_000), now_ms=1_000).accepted
        assert old.receive(_msg("m-old-in-2", created_at_ms=2_000), now_ms=2_000).accepted
        assert old.submit(_msg("m-old-out-1", recipient=REMOTE_PEER, created_at_ms=3_000), now_ms=3_000).queued
        assert old.submit(_msg("m-old-out-2", recipient=REMOTE_PEER, created_at_ms=4_000), now_ms=4_000).queued

    _drop_cutover(database)

    transport = _ControllableTransport()
    facade = _open(database, transport)
    try:
        assert facade.history_cutover_floors() == {SOURCE_INBOX: 2, SOURCE_OUTBOX: 2, SOURCE_SENDER_COPY: 2}
        pruned = facade.prune_inbox(now_ms=2_000 + InboxService.durable_ttl_ms + 1_000)
        assert {item.message_id for item in pruned} == {"m-old-in-1", "m-old-in-2"}
        transport.online_recipients.add(REMOTE_PEER)
        facade.retry_due(now_ms=max(item.next_attempt_ms for item in facade.outbox_items()))
        assert facade.outbox_count() == 0
    finally:
        facade.close()

    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DELETE FROM sender_copies")
        assert all(
            db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
            for table in ("inbox", "outbox", "sender_copies")
        )

    reopened_transport = _ControllableTransport()
    reopened = _open(database, reopened_transport)
    try:
        assert reopened.receive(_msg("m-post-in", created_at_ms=10_000), now_ms=10_000).accepted
        assert reopened.submit(_msg("m-post-out", recipient=REMOTE_PEER, created_at_ms=11_000), now_ms=11_000).queued
        reopened_transport.online_recipients.add(REMOTE_PEER)
        assert reopened.submit(_msg("m-post-rem", recipient=REMOTE_PEER, created_at_ms=12_000), now_ms=12_000).accepted

        with closing(sqlite3.connect(database)) as db:
            in_pos = db.execute("SELECT arrival_id FROM inbox WHERE message_id='m-post-in'").fetchone()[0]
            out_pos = db.execute("SELECT rowid FROM outbox WHERE message_id='m-post-out'").fetchone()[0]
            copy_pos = [int(r[0]) for r in db.execute("SELECT rowid FROM sender_copies").fetchall()]
        assert int(in_pos) > 2 and int(out_pos) > 2 and all(pos > 2 for pos in copy_pos)

        assert _hist_ids(reopened, ALPHA) == ["m-post-in", "m-post-out", "m-post-rem"]
        assert _feed_ids(reopened, SOURCE_INBOX) == ["m-post-in"]
        assert _feed_ids(reopened, SOURCE_SENDER_COPY) == ["m-post-out", "m-post-rem"]
    finally:
        reopened.close()


def test_pre_switch_online_only_outbox_row_never_surfaces(tmp_path: Path) -> None:
    database = tmp_path / "online-only.sqlite3"
    seed = _ControllableTransport()
    seed.online_recipients.add(REMOTE_PEER)
    seed.fail_deliver.add(REMOTE_PEER)
    with closing(InboxService(database, seed)) as old:
        assert old.submit(
            _msg("m-old-online", recipient=REMOTE_PEER, lifecycle=DeliveryLifecycle.ONLINE_ONLY, created_at_ms=1_000),
            now_ms=1_000,
        ).queued

    _drop_cutover(database)

    transport = _ControllableTransport()
    facade = _open(database, transport)
    try:
        assert facade.outbox_count() == 1 and _row_ids(database, "sender_copies") == set()
        assert facade.conversation_groups(ALPHA) == () and _hist_ids(facade, ALPHA) == []

        due = facade.outbox_items()[0].next_attempt_ms
        transport.online_recipients.add(REMOTE_PEER)
        facade.retry_due(now_ms=due)
        assert transport.delivered == ["m-old-online"] and facade.outbox_count() == 0

        transport.fail_deliver.add(REMOTE_PEER)
        assert facade.submit(
            _msg("m-new-online", recipient=REMOTE_PEER, lifecycle=DeliveryLifecycle.ONLINE_ONLY, created_at_ms=20_000),
            now_ms=20_000,
        ).queued
        assert _hist_ids(facade, ALPHA) == ["m-new-online"]
    finally:
        facade.close()
