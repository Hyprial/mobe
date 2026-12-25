"""What a device knows for certain about its own account's membership in another account's groups.

Member side, one durable row per group:

* The row holds the newest fact: when the account joined, left or was removed, and the entry id of a removal. A fact
  older than the row is stale and refused, whether it comes in a snapshot or in a notice, so nothing moves backwards.
* The row also pins the group authority's account, organization scope and device. A frame from another account or scope
  never changes it, even for the same group id. A new authority device may create a group again under the same id. Its
  snapshot replaces the row; its notices are refused until then. Asking for the current roster may wait for the
  network, so the caller reads ``other_device``, then asks, and only then takes the lock for the write. A row that
  changed in between refuses the snapshot, so a delayed one from the earlier device cannot replace the row back.
* When the group made again does not hold this account, the row keeps its source and an empty fact, ``NO_FACT``.
* A device without a row cannot tell whose group it was. It acknowledges the notice and records nothing.
* A notice dated more than a minute ahead is refused, because it would block later facts.
* Reads take no write lock. Only a new fact opens a write transaction.

Authority side: ``Notices`` repeats a notice until the device confirms it. There is no final attempt, because a device
may return days later. The cost is bounded instead: each notice waits 20, 40 and then 60 seconds, and one sharing round
sends at most one repeat, so any number of unreachable devices delays the other members by one query at most.
"""

from contextlib import closing
from dataclasses import dataclass
import sqlite3
import time

from mobe.core.domain.messaging.interface import RecordUnavailable
from mobe.kernel import canonical_user_uri

from ..requests import EVENT_MEMBER_REMOVED
from . import seats

FUTURE_MS = 60_000
NO_FACT = (0, None)


def _source(route):
    return canonical_user_uri(route.peer["owner"]), seats.scope(route), route.peer["deviceId"]


def _row(app, cid):
    path = app.state_dir / "group-admission.sqlite3"
    if not path.exists():
        return None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=2)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='own_membership'").fetchone() is None:
                return None
            row = db.execute("SELECT authority,scope,device,stamp,entry FROM own_membership WHERE cid=?", (cid,)).fetchone()
    except sqlite3.Error as error:
        raise RecordUnavailable("group-membership-store") from error
    return None if row is None else (row[:3], row[3:])


def _write(app, cid, source, fact):
    try:
        with closing(sqlite3.connect(app.state_dir / "group-admission.sqlite3", timeout=2, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS own_membership (
                cid TEXT PRIMARY KEY, authority TEXT NOT NULL, scope TEXT NOT NULL, device TEXT NOT NULL,
                stamp INTEGER NOT NULL, entry TEXT
            )""")
            db.execute("INSERT OR REPLACE INTO own_membership VALUES (?,?,?,?,?,?)", (cid, *source, *fact))
            db.execute("COMMIT")
    except sqlite3.Error as error:
        raise RecordUnavailable("group-membership-store") from error


def _fact(app, read):
    owner = canonical_user_uri(app.owner)
    entry_id = dict(read.state.join_ids).get(owner) or dict(read.state.departures).get(owner)
    entry = next((row for row in read.entries if row.entry_id == entry_id), None)
    if entry is None:
        return NO_FACT
    return entry.created_at_ms, entry.entry_id if entry.system.event == EVENT_MEMBER_REMOVED else None


def other_device(app, route, cid):
    """The recorded row when it is pinned to a device other than the sender's."""
    known = None if getattr(app, "state_dir", None) is None else _row(app, cid)
    return known if known is not None and known[0][2] != route.peer["deviceId"] else None


def accept_snapshot(app, route, cid, read, replaces=None):
    """Whether this snapshot is as new as the recorded fact and from the same authority; records a newer fact.

    ``replaces`` is the ``other_device`` row read before the sender was checked against the current roster.
    """
    if getattr(app, "state_dir", None) is None:
        return True
    fact, known, source = _fact(app, read), _row(app, cid), _source(route)
    if known is not None:
        if known[0][:2] != source[:2]:
            return False
        if known[0][2] != source[2]:
            if known != replaces:
                return False
        elif fact != known[1] and fact[0] <= known[1][0]:
            return False
    if (known is None and fact != NO_FACT) or (known is not None and (source, fact) != known):
        _write(app, cid, source, fact)
    return True


def accept_removed(app, route, cid, data):
    """True for a new removal, None when there is nothing to record, False when the notice is refused."""
    if (getattr(app, "state_dir", None) is None or not isinstance(data, dict)
            or set(data) != {"entryId", "createdAtMs"}
            or not isinstance(data["entryId"], str) or not data["entryId"]
            or type(data["createdAtMs"]) is not int
            or not 0 <= data["createdAtMs"] <= time.time_ns() // 1_000_000 + FUTURE_MS
            or route.peer["deviceId"] != route.view["authorityDeviceId"]
            or not seats.owns(app, route, route.peer["owner"])):
        return False
    fact, known, source = (data["createdAtMs"], data["entryId"]), _row(app, cid), _source(route)
    if known is None:
        return None
    if known[0] != source:
        return False
    if fact == known[1]:
        return None
    if fact[0] <= known[1][0]:
        return False
    _write(app, cid, source, fact)
    return True


def is_removed(app, cid):
    known = None if getattr(app, "state_dir", None) is None else _row(app, cid)
    return known is not None and known[1][1] is not None


@dataclass
class _Notice:
    entry: str
    due: float
    delay: int = 20
    confirmed: bool = False


class Notices:
    def __init__(self):
        self.rows = {}
        self.turn = None

    def start_round(self):
        """Give the longest waiting repeat this round's only turn."""
        now = time.monotonic()
        due = [key for key, row in self.rows.items() if not row.confirmed and row.due <= now]
        self.turn = min(due, key=lambda key: self.rows[key].due, default=None)
        if self.turn is not None:
            row = self.rows[self.turn]
            row.due, row.delay = now + row.delay, min(row.delay * 2, 60)

    def wanted(self, key, entry, *, shared):
        """Whether to send now: at once for a group shared until this round, otherwise only on its turn."""
        row = self.rows.get(key)
        if row is None or row.entry != entry:
            now = time.monotonic()
            self.rows[key] = _Notice(entry, now + 20, 40) if shared else _Notice(entry, now)
            return shared
        return key == self.turn and not row.confirmed

    def confirmed(self, key):
        return key in self.rows and self.rows[key].confirmed

    def confirm(self, key):
        self.rows[key].confirmed = True

    def forget(self, key):
        self.rows.pop(key, None)

    def keep(self, active):
        self.rows = {key: row for key, row in self.rows.items() if key[1] in active}
