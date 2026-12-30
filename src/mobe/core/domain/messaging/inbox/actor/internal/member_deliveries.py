"""The inbox writer's at-most-one submission permit per authorized attempt."""

import json
import sqlite3

from mobe.core.domain.messaging.inbox.batch.cursor import CursorError, decode_cursor
from mobe.core.domain.messaging.inbox.contracts.ports import (
    ConfirmMemberDelivery,
    ExpireMemberRetries,
    HostAttempt,
    ReserveMemberDelivery,
    RetryMemberDelivery,
)


_LIVE_ROWS = """
    WITH wanted AS (SELECT value AS id FROM json_each(?))
    SELECT message_id, recipient, 'inbox', arrival_ordinal FROM inbox
     WHERE message_id IN (SELECT id FROM wanted) AND consumed = 0
       AND (expires_at_ms IS NULL OR expires_at_ms > ?)
       AND NOT EXISTS (SELECT 1 FROM harness_failure_settlements f
                        WHERE f.message_id = inbox.message_id AND f.terminal = 1)
    UNION ALL
    SELECT message_id, recipient, 'notice', arrival_ordinal FROM system_notices
     WHERE message_id IN (SELECT id FROM wanted)
"""


def _saved(db, seq):
    return [
        tuple(row)
        for row in db.execute(
            "SELECT message_id,recipient,source,ordinal FROM member_delivery_items WHERE delivery_seq=? ORDER BY position",
            (seq,),
        )
    ]


def _live(db, ids, now):
    rows = db.execute(_LIVE_ROWS, (json.dumps(ids), now)).fetchall()
    by_id = {row[0]: tuple(row) for row in rows}
    if len(rows) != len(by_id) or set(ids) != by_id.keys():
        return []
    return [by_id[key] for key in ids]


def _find(db, cmd):
    return db.execute(
        "SELECT * FROM member_deliveries WHERE actor=? AND member=? AND delivery_id=?",
        (cmd.actor, cmd.member, cmd.delivery_id),
    ).fetchone()


def _host(db, row):
    return db.execute(
        "SELECT target,binding,caller,operation,receipt FROM member_host_attempts "
        "WHERE delivery_seq=? AND attempt=?",
        (row["seq"], row["attempt"]),
    ).fetchone()


def _can_submit(db, cmd, row, live):
    prior = _host(db, row) if row else None
    host = cmd.host
    if host is None:
        return prior is None
    if len(live) != 1 or live[0][2] != "inbox" or cmd.batch_cursor is not None:
        return False
    if not all(0 < len(s) <= 256 for s in (host.target, host.binding, host.caller, host.operation)):
        return False
    if row and (not prior or tuple(prior[:2]) != (host.target, host.binding)):
        return False
    if db.execute("SELECT 1 FROM member_host_attempts WHERE operation=?", (host.operation,)).fetchone():
        return False
    return db.execute(
        "SELECT 1 FROM inbox WHERE message_id=? AND fetched_at_ms IS NULL",
        (cmd.delivery_id,),
    ).fetchone() is not None


def reserve(
    db: sqlite3.Connection, cmd: ReserveMemberDelivery, now: int, cursor_key: bytes
):
    ids = cmd.message_ids
    denied = {"reserved": False, "attempt": None}
    if (
        not all((cmd.actor, cmd.member, cmd.launch_id, cmd.delivery_id))
        or not ids
        or not all(ids)
        or ids[0] != cmd.delivery_id
        or len(set(ids)) != len(ids)
        or type(cmd.expected_attempt) is not int
        or cmd.expected_attempt < 0
    ):
        return denied
    snapshot = None
    if cmd.batch_cursor is not None:
        try:
            snapshot = decode_cursor(cmd.batch_cursor, cursor_key, actor=cmd.actor)
        except CursorError:
            return denied
        if tuple(i.message_id for i in snapshot.members) != ids:
            return denied
    elif len(ids) != 1:
        return denied
    with db:
        db.execute("BEGIN IMMEDIATE")
        live = _live(db, ids, now)
        if not live or any(
            recipient not in cmd.recipient_keys for _, recipient, _, _ in live
        ):
            return denied
        if snapshot and any(
            (item.source, item.ordinal) != row[2:]
            for item, row in zip(snapshot.members, live)
        ):
            return denied
        row = _find(db, cmd)
        if not _can_submit(db, cmd, row, live):
            return denied
        if row is None:
            if (
                cmd.expected_attempt
                or db.execute(
                    "SELECT 1 FROM member_delivery_items WHERE message_id IN (SELECT value FROM json_each(?)) LIMIT 1",
                    (json.dumps(ids),),
                ).fetchone()
            ):
                return denied
            seq = db.execute(
                "INSERT INTO member_deliveries(actor,member,launch_id,delivery_id,batch_cursor,state,attempt) "
                "VALUES (?,?,?,?,?,'unknown',1)",
                (
                    cmd.actor,
                    cmd.member,
                    cmd.launch_id,
                    cmd.delivery_id,
                    cmd.batch_cursor,
                ),
            ).lastrowid
            db.executemany(
                "INSERT INTO member_delivery_items(delivery_seq,position,message_id,recipient,source,ordinal) "
                "VALUES (?,?,?,?,?,?)",
                ((seq, n, *item) for n, item in enumerate(live)),
            )
        else:
            if (
                row["state"] != "retry_authorized"
                or row["attempt"] != cmd.expected_attempt
                or row["batch_cursor"] != cmd.batch_cursor
                or _saved(db, row["seq"]) != live
            ):
                return denied
            seq = row["seq"]
            db.execute(
                "UPDATE member_deliveries SET state='unknown', attempt=attempt+1, launch_id=? WHERE seq=?",
                (cmd.launch_id, row["seq"]),
            )
        if cmd.host is not None:
            host = cmd.host
            db.execute(
                "INSERT INTO member_host_attempts(delivery_seq,attempt,target,binding,caller,operation) "
                "VALUES (?,?,?,?,?,?)",
                (seq, cmd.expected_attempt + 1, host.target, host.binding, host.caller, host.operation),
            )
    return {"reserved": True, "attempt": cmd.expected_attempt + 1}


def retry(db: sqlite3.Connection, cmd: RetryMemberDelivery, now: int):
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = _find(db, cmd)
        if row is None:
            reason = "not_found"
        elif (
            type(cmd.expected_attempt) is not int
            or row["attempt"] != cmd.expected_attempt
        ):
            reason = "attempt_mismatch"
        elif row["state"] != "unknown":
            reason = "not_unknown"
        else:
            saved = _saved(db, row["seq"])
            if not saved or _live(db, [r[0] for r in saved], now) != saved:
                reason = "not_pending"
            else:
                db.execute(
                    "UPDATE member_deliveries SET state='retry_authorized' WHERE seq=?",
                    (row["seq"],),
                )
                reason = "authorized"
    return {"authorized": reason == "authorized", "reason": reason}


def expire_retries(db: sqlite3.Connection, cmd: ExpireMemberRetries) -> int:
    """Keep the last attempt and all its items for evidence or a fresh operator decision."""
    with db:
        return db.execute(
            "UPDATE member_deliveries SET state='unknown' WHERE actor=? AND member=? AND state='retry_authorized'",
            (cmd.actor, cmd.member),
        ).rowcount


def confirm(db: sqlite3.Connection, cmd: ConfirmMemberDelivery) -> tuple[bool, bool]:
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = _find(db, cmd)
        if (
            row is None
            or not cmd.turn_id
            or row["launch_id"] != cmd.launch_id
            or type(cmd.attempt) is not int
            or row["attempt"] != cmd.attempt
        ):
            return False, False
        host = _host(db, row)
        if host is not None:
            if cmd.host != HostAttempt(*host[:4]) or len(cmd.turn_id) > 256:
                return False, False
            if row["state"] == "confirmed":
                return host["receipt"] == cmd.turn_id, False
            db.execute(
                "UPDATE member_host_attempts SET receipt=? WHERE delivery_seq=? AND attempt=?",
                (cmd.turn_id, row["seq"], row["attempt"]),
            )
            db.execute("UPDATE member_deliveries SET state='confirmed' WHERE seq=?", (row["seq"],))
            return True, True
        if cmd.host is not None:
            return False, False
        if row["state"] != "unknown":
            return row["state"] == "confirmed" and row["turn_id"] == cmd.turn_id, False
        db.execute(
            "UPDATE member_deliveries SET state='confirmed', turn_id=? WHERE seq=?",
            (cmd.turn_id, row["seq"]),
        )
        return True, True
