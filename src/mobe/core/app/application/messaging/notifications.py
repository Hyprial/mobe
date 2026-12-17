"""Owner-home system notifications, independent of conversation read state."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime
from hashlib import sha256
import json
import re
import sqlite3
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors


@contextmanager
def _inbox(app: Any) -> Iterator[sqlite3.Connection]:
    if not app.owner:
        raise ipc_errors.DaemonUnavailableError("no notification owner")
    account = (app.owner, getattr(app, "user_issuer", ""), getattr(app, "user_id", None))
    scope = sha256(json.dumps(account, separators=(",", ":")).encode()).hexdigest()
    path = app.state_dir / f"notifications-{scope}.sqlite3"
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS joins ("
            "seq INTEGER PRIMARY KEY, event TEXT NOT NULL UNIQUE, org TEXT NOT NULL, "
            "at_ms INTEGER NOT NULL, seen INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS unread ON joins(seq) WHERE seen = 0")
        yield db


def member_joined(app: Any, *, org: str, member: str, added_at: str) -> None:
    try:
        event = sha256(f"{org}\0{member}\0{added_at}".encode()).hexdigest()
        at_ms = int(datetime.fromisoformat(added_at).timestamp() * 1000)
        with _inbox(app) as db:
            db.execute(
                "INSERT INTO joins(event, org, at_ms) VALUES (?, ?, ?) ON CONFLICT(event) DO NOTHING",
                (event, org, at_ms),
            )
    except (sqlite3.Error, OSError, ValueError, DaemonRequestError):
        app._log("warn", "org", "notifications.member_joined_failed")


def _page(db: sqlite3.Connection, params: Mapping[str, Any]) -> dict[str, Any]:
    limit = params.get("limit", 20)
    cursor = params.get("cursor")
    before = None
    if cursor is not None:
        match = re.fullmatch(r"notifications-after-([1-9][0-9]{0,18})", cursor)
        if not match or int(match[1]) > 2**63 - 1:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "invalid notification cursor",
                {"field": "cursor", "reason": "invalid cursor"},
            )
        before = int(match[1])
    rows = db.execute(
        "SELECT seq, event, org, at_ms, seen FROM joins "
        "WHERE (? IS NULL OR seq < ?) ORDER BY seq DESC LIMIT ?",
        (before, before, limit + 1),
    ).fetchall()
    return {
        "items": [
            {
                "id": event, "seq": seq, "kind": "org-member-joined",
                "text": f"新成员已加入组织「{org}」。", "atMs": at_ms, "unseen": not seen,
                "target": {"kind": "org", "org": org, "tab": "members"},
            }
            for seq, event, org, at_ms, seen in rows[:limit]
        ],
        "nextCursor": f"notifications-after-{rows[limit - 1][0]}" if len(rows) > limit else None,
    }


class _NotificationsMixin:
    def _ipc_notifications(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            with _inbox(self) as db:
                if method == "notifications.list":
                    return _page(db, params)
                if method == "notifications.seen":
                    through = min(params["throughSeq"], 2**63 - 1)
                    db.execute("UPDATE joins SET seen = 1 WHERE seen = 0 AND seq <= ?", (through,))
                return {"unseenCount": db.execute("SELECT count(*) FROM joins WHERE seen = 0").fetchone()[0]}
        except (sqlite3.Error, OSError) as error:
            raise ipc_errors.DaemonUnavailableError("notification storage unavailable") from error
