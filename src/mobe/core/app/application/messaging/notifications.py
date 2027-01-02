"""Owner-home system notifications, independent of conversation read state.

Directory labels are optional. Failure to resolve a label must not change an
admission result. Bound them individually so both fit in the 500-character
notification, and preserve a usable page for older unbounded rows.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime
from hashlib import sha256
import json
import re
import sqlite3
from typing import Any
import unicodedata

from mobe.kernel import DaemonRequestError, ipc_errors, is_user_id_segment, parse_user_uri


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
        db.execute("CREATE TABLE IF NOT EXISTS join_text (event TEXT PRIMARY KEY, body TEXT NOT NULL)")
        yield db


_UNKNOWN_JOIN = "有新成员加入组织，请查看成员名册。"


def _shorten(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _label(value: object) -> str:
    if not isinstance(value, str) or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in value):
        return ""
    return value.strip()


def _join_text(org_name: str | None, org: str, member: str) -> str:
    name = _label(org_name)
    owner = _label(parse_user_uri(member))
    if is_user_id_segment(owner):
        owner = ""
    owner = _shorten(owner, 120)
    if not name or name == org:
        return f"{owner} 已加入组织，请查看成员名册。" if owner else _UNKNOWN_JOIN
    return f"{owner or '新成员'} 已加入组织「{_shorten(name, 120)}」。"


def member_joined(app: Any, *, org_name: str | None, org: str, member: str, added_at: str) -> None:
    try:
        event = sha256(f"{org}\0{member}\0{added_at}".encode()).hexdigest()
        at_ms = int(datetime.fromisoformat(added_at).timestamp() * 1000)
        body = _join_text(org_name, org, member)
        with _inbox(app) as db:
            inserted = db.execute(
                "INSERT INTO joins(event, org, at_ms) VALUES (?, ?, ?) ON CONFLICT(event) DO NOTHING",
                (event, org, at_ms),
            )
            if inserted.rowcount:
                db.execute("INSERT INTO join_text(event, body) VALUES (?, ?)", (event, body))
    except (sqlite3.Error, OSError, ValueError, DaemonRequestError):
        app._log("warn", "org", "notifications.member_joined_failed")


def _page(db: sqlite3.Connection, params: Mapping[str, Any]) -> dict[str, Any]:
    limit = params.get("limit", 20)
    cursor = params.get("cursor")
    unseen_only = params.get("unseenOnly", False)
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
        "SELECT seq, event, org, at_ms, seen, body FROM joins LEFT JOIN join_text USING (event) "
        "WHERE (? IS NULL OR seq < ?) AND (? = 1 OR seen = 0) ORDER BY seq DESC LIMIT ?",
        (before, before, int(not unseen_only), limit + 1),
    ).fetchall()
    return {
        "items": [
            {
                "id": event, "seq": seq, "kind": "org-member-joined",
                "text": _shorten(body or _UNKNOWN_JOIN, 500), "atMs": at_ms, "unseen": not seen,
                "target": {"kind": "org", "org": org, "tab": "members"},
            }
            for seq, event, org, at_ms, seen, body in rows[:limit]
        ],
        "nextCursor": f"notifications-after-{rows[limit - 1][0]}" if len(rows) > limit else None,
    }


class _NotificationsMixin:
    def dispatch_notification(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            with _inbox(self) as db:
                if method == "notifications.list":
                    return _page(db, params)
                if method == "notifications.seen":
                    if "eventId" in params:
                        db.execute("UPDATE joins SET seen = 1 WHERE seen = 0 AND event = ?", (params["eventId"],))
                    else:
                        through = min(params["throughSeq"], 2**63 - 1)
                        db.execute("UPDATE joins SET seen = 1 WHERE seen = 0 AND seq <= ?", (through,))
                return {"unseenCount": db.execute("SELECT count(*) FROM joins WHERE seen = 0").fetchone()[0]}
        except (sqlite3.Error, OSError) as error:
            raise ipc_errors.DaemonUnavailableError("notification storage unavailable") from error
