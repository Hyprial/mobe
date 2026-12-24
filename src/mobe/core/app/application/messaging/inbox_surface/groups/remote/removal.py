"""Durable member-side join and removal facts for authenticated group projections."""

import sqlite3

from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.kernel import canonical_user_uri

from . import seats
from .authority import _store
from ..requests import EVENT_MEMBER_REMOVED


def _failed(error):
    raise RecordUnavailable("group-removal-store") from error


def accept_snapshot(app, route, cid, read):
    if getattr(app, "state_dir", None) is None:
        return True
    owner = canonical_user_uri(app.owner)
    member = read.state.member(owner)
    authority = canonical_user_uri(route.peer["owner"])
    scope = seats.scope(route)
    try:
        with _store(app) as db:
            row = db.execute("SELECT * FROM group_views WHERE cid=?", (cid,)).fetchone()
            if member is None:
                if row is None or (row["authority"], row["scope"]) != (authority, scope):
                    return True
                entry_id = dict(read.state.departures).get(owner)
                entry = next((item for item in read.entries if item.entry_id == entry_id
                              and item.system and item.system.event == EVENT_MEMBER_REMOVED), None)
                if entry is None or entry.created_at_ms <= row["joined"]:
                    return True
                if (row["entry"], row["removed_at"]) == (entry.entry_id, entry.created_at_ms):
                    return True
                db.execute("UPDATE group_views SET entry=?, removed_at=? WHERE cid=?",
                           (entry.entry_id, entry.created_at_ms, cid))
                return True
            if row and row["removed_at"] is not None and member.joined_at_ms <= row["removed_at"]:
                return False
            values = authority, scope, member.joined_at_ms
            if row and (row["authority"], row["scope"], row["joined"]) == values and row["removed_at"] is None:
                return True
            db.execute("""INSERT INTO group_views (cid,authority,scope,joined,entry,removed_at)
                VALUES (?,?,?,?,NULL,NULL) ON CONFLICT(cid) DO UPDATE SET
                authority=excluded.authority, scope=excluded.scope, joined=excluded.joined,
                entry=NULL, removed_at=NULL""", (cid, *values))
        return True
    except sqlite3.Error as error:
        _failed(error)


def accept_removed(app, route, cid, data):
    if getattr(app, "state_dir", None) is None:
        return False
    if (not isinstance(data, dict) or set(data) != {"entryId", "createdAtMs"}
            or not isinstance(data["entryId"], str) or not data["entryId"]
            or type(data["createdAtMs"]) is not int or data["createdAtMs"] < 0
            or route.peer["deviceId"] != route.view["authorityDeviceId"]
            or not seats.owns(app, route, route.peer["owner"])):
        return False
    authority, scope = canonical_user_uri(route.peer["owner"]), seats.scope(route)
    try:
        with _store(app) as db:
            row = db.execute("SELECT * FROM group_views WHERE cid=?", (cid,)).fetchone()
            if row is None or (row["authority"], row["scope"]) != (authority, scope):
                return False
            if (row["entry"], row["removed_at"]) == (data["entryId"], data["createdAtMs"]):
                return None
            if data["createdAtMs"] <= row["joined"]:
                return False
            db.execute("UPDATE group_views SET entry=?, removed_at=? WHERE cid=?",
                       (data["entryId"], data["createdAtMs"], cid))
        return True
    except sqlite3.Error as error:
        _failed(error)


def is_removed(app, cid):
    if getattr(app, "state_dir", None) is None:
        return False
    try:
        with _store(app) as db:
            row = db.execute("SELECT removed_at FROM group_views WHERE cid=?", (cid,)).fetchone()
        return row is not None and row["removed_at"] is not None
    except sqlite3.Error as error:
        _failed(error)
