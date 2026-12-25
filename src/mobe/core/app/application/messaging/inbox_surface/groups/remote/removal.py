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
* A member's admission and any pending departure share this transaction. Repeating a snapshot for the same
  admission cannot cancel a departure or reopen the reader. Unchanged snapshots normally take no write lock.

Authority side: ``Notices`` repeats a notice until the device confirms it. There is no final attempt, because a device
may return days later. The cost is bounded instead: each notice waits 20, 40 and then 60 seconds, and one sharing round
sends at most one repeat, so any number of unreachable devices delays the other members by one query at most.
"""

from dataclasses import dataclass
import time

from mobe.core.domain.messaging.interface import EVENT_CREATED, fold_group
from mobe.kernel import canonical_user_uri

from ..requests import EVENT_MEMBER_LEFT, EVENT_MEMBER_REMOVED
from . import seats
from .leave import operation_id, store, valid_result

FUTURE_MS = 60_000
NO_FACT = (0, None)
ACCESS_RESTORED = object()


def _source(route):
    return canonical_user_uri(route.peer["owner"]), seats.scope(route), route.peer["deviceId"]


def _row(app, cid):
    with store.connection(app) as db:
        return store.fact(db, cid)


def _snapshot_fact(app, db, cid, source, route, read, fact, old):
    owner = store.account(app)
    current = dict(read.state.join_ids).get(owner)
    if current is not None:
        root = read.entries[0].entry_id
        seat = seats.binding(route)
        if old is not None:
            if old["account"] != owner or old["uid"] != route.local["uid"]:
                return False
            original = (old["join_id"] == current and old["root_id"] == root
                        and store.source_of(old) == source and old["seat"] == seat)
            if original:
                if old["restoring"]:
                    db.execute("UPDATE group_departure SET restoring=0 WHERE cid=?", (cid,))
                    return ACCESS_RESTORED
                return True
            if old["phase"] in (*store.PENDING, "superseded", "unverified"):
                if current == old["join_id"] or fact[0] <= old["joined"]:
                    store.finish(db, old, "unverified")
                    return True
        store.save_join(db, cid, owner, route.local["uid"], source, route.org, seat, root, current, fact[0],
                        rejoined=old is not None and old["join_id"] != current)
    elif old is not None:
        departed = dict(read.state.departures).get(owner)
        entry = next((row for row in read.entries if row.entry_id == departed), None)
        if (entry is not None and store.source_of(old) == source and old["root_id"] == read.entries[0].entry_id
                and old["seat"] == seats.binding(route) and fact[0] > old["joined"]):
            latest = fold_group(row for row in read.entries if row.system and row.order < entry.order)
            phase = "removed" if entry.system.event == EVENT_MEMBER_REMOVED else "left"
            store.finish(db, old, phase if dict(latest.join_ids).get(owner) == old["join_id"] else "superseded")
        elif old["phase"] in store.PENDING:
            store.finish(db, old, "unverified")
        else:
            db.execute("DELETE FROM group_departure WHERE cid=?", (cid,))
    return True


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
    """Record a trusted current snapshot. A restored reader needs a notice even for unchanged content.

    Returns False for rejection, ACCESS_RESTORED for the first accepted snapshot after cancellation and
    True for other accepted snapshots.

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
    if known is None and fact == NO_FACT:
        return True
    if known == (source, fact):
        with store.connection(app) as db:
            prior = store.get(db, cid)
            if prior is None and not dict(read.state.join_ids).get(store.account(app)):
                return True
            if prior is not None and not prior["restoring"]:
                if prior["account"] != store.account(app) or prior["uid"] != route.local["uid"]:
                    return False
                current = dict(read.state.join_ids).get(store.account(app))
                return current is None or (
                    prior["join_id"] == current and prior["root_id"] == read.entries[0].entry_id
                    and prior["seat"] == seats.binding(route)
                )
    with store.connection(app, write=True) as db:
        if store.fact(db, cid) != known:
            return False
        old = store.get(db, cid)
        result = _snapshot_fact(app, db, cid, source, route, read, fact, old)
        if result:
            store.record(db, cid, source, fact)
        return result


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
    with store.connection(app, write=True) as db:
        if store.fact(db, cid) != known:
            return False
        row = store.get(db, cid)
        if row is not None:
            if store.source_of(row) != source or row["seat"] != seats.binding(route):
                return False
            store.finish(db, row, "removed")
        store.record(db, cid, source, fact)
        return True


def departure_notice(read, route):
    """Send no membership data except evidence for the destination's own prior admission."""
    if not seats.authority_matches(read, route) or not read.entries:
        return None
    owner = canonical_user_uri(route.peer["owner"])
    end_id = dict(read.state.departures).get(owner)
    entry = next((row for row in read.entries if row.entry_id == end_id), None)
    if not entry or not entry.system or entry.system.event != EVENT_MEMBER_LEFT:
        return None
    prior = fold_group(row for row in read.entries if row.system and row.order < entry.order)
    join = dict(prior.join_ids).get(owner)
    start = next((row for row in read.entries if row.entry_id == join), None)
    scope, seat = seats.scope(route), seats.binding(route)
    root = read.entries[0]
    if (not root.system or root.system.event != EVENT_CREATED or not start or not start.system
            or entry.writer != read.root_writer or start.system.scope != scope or start.system.seat != seat):
        return None
    operation = operation_id(entry.conversation_id, owner, root.entry_id, join, scope, seat, read.root_writer)
    return dict(rootId=root.entry_id, joinId=join, operationId=operation, status="left",
                entryId=entry.entry_id, createdAtMs=entry.created_at_ms)


def accept_departure(app, route, cid, result, *, target=None):
    """Store only a newer result for the same account, source and admission. A notice never creates a row."""
    phase = result.get("status") if isinstance(result, dict) else None
    if (phase not in (("left",) if target is None else (*store.FINAL, "superseded"))
            or not getattr(app, "state_dir", None)
            or route.peer["deviceId"] != route.view["authorityDeviceId"]
            or not seats.owns(app, route, route.peer["owner"])):
        return False
    source = _source(route)
    with store.connection(app) as db:
        row, known = store.get(db, cid), store.fact(db, cid)
        if row is None or known is None:
            return None
        if (row["account"] != store.account(app) or row["uid"] != route.local["uid"]
                or source != known[0] or store.source_of(row) != source
                or row["seat"] != seats.binding(route) or not valid_result(store.request(row), result)
                or (target is not None and not store.same(row, target))):
            return False
        if phase in store.FINAL:
            fact = (result["createdAtMs"], result["entryId"] if phase == "removed" else None)
            if fact == known[1] and row["phase"] == phase:
                return None
            if fact[0] <= known[1][0] or fact[0] > store.now_ms() + FUTURE_MS:
                return False
    with store.connection(app, write=True) as db:
        if store.fact(db, cid) != known or not store.same(store.get(db, cid), row):
            return False
        if phase in store.FINAL:
            store.record(db, cid, source, fact)
        store.finish(db, row, phase)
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
