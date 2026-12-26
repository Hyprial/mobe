"""The local account's departure, in the database that owns its admission facts."""

from contextlib import closing, contextmanager
import sqlite3
import time
from uuid import uuid4

from mobe.kernel import canonical_user_uri

from . import operation_id

ACTIVE = ("member", "rejoined")
PENDING = ("waiting", "verifying", "retry", "retrying")
FINAL = ("left", "removed")


class Unavailable(RuntimeError):
    """The local admission database could not be read or updated."""


def now_ms():
    return time.time_ns() // 1_000_000


def account(app):
    return canonical_user_uri(app.owner)


@contextmanager
def connection(app, *, write=False):
    home = getattr(app, "state_dir", None)
    path = home / "group-admission.sqlite3" if home else None
    if not write and (path is None or not path.exists()):
        yield None
        return
    if path is None:
        raise Unavailable("group-membership-store")
    try:
        url = path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=rw")
        with closing(sqlite3.connect(url, uri=True, isolation_level=None, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS own_membership (
                    cid TEXT PRIMARY KEY, authority TEXT NOT NULL, scope TEXT NOT NULL, device TEXT NOT NULL,
                    stamp INTEGER NOT NULL, entry TEXT
                )""")
                db.execute("""CREATE TABLE IF NOT EXISTS group_departure (
                    cid TEXT PRIMARY KEY, account TEXT NOT NULL, uid TEXT NOT NULL, authority TEXT NOT NULL, scope TEXT NOT NULL,
                    device TEXT NOT NULL, org TEXT NOT NULL, seat TEXT NOT NULL, root_id TEXT NOT NULL,
                    join_id TEXT NOT NULL, joined INTEGER NOT NULL, operation TEXT NOT NULL, version TEXT NOT NULL,
                    phase TEXT NOT NULL, restoring INTEGER NOT NULL, started INTEGER NOT NULL,
                    due INTEGER NOT NULL, delay INTEGER NOT NULL
                )""")
            yield db
            if write:
                db.execute("COMMIT")
    except (OSError, sqlite3.Error) as error:
        raise Unavailable("group-membership-store") from error


def has(db, name):
    return db is not None and bool(db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone())


def fact(db, cid):
    if not has(db, "own_membership"):
        return None
    row = db.execute("SELECT authority,scope,device,stamp,entry FROM own_membership WHERE cid=?", (cid,)).fetchone()
    return None if row is None else (row[:3], row[3:])


def record(db, cid, source, new_fact):
    db.execute("INSERT OR REPLACE INTO own_membership VALUES (?,?,?,?,?,?)", (cid, *source, *new_fact))


def get(db, cid):
    if not has(db, "group_departure"):
        return None
    return db.execute("SELECT * FROM group_departure WHERE cid=?", (cid,)).fetchone()


def source_of(row):
    return row["authority"], row["scope"], row["device"]


def same(row, target):
    return row is not None and all(row[k] == target[k] for k in ("account", "uid", "cid", "version", "operation"))


def request(row):
    return dict(rootId=row["root_id"], joinId=row["join_id"], operationId=row["operation"],
                scope=row["scope"], seat=row["seat"])


def save_join(db, cid, owner, uid, source, org, seat, root, join, joined, *, rejoined):
    authority, scope, writer = source
    operation = operation_id(cid, owner, root, join, scope, seat, writer)
    db.execute("""INSERT OR REPLACE INTO group_departure
        (cid,account,uid,authority,scope,device,org,seat,root_id,join_id,joined,operation,
         version,phase,restoring,started,due,delay) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,0,20)""",
        (cid, owner, uid, authority, scope, writer, org, seat, root, join, joined, operation,
         str(uuid4()), "rejoined" if rejoined else "member"))


def finish(db, row, phase):
    db.execute("UPDATE group_departure SET phase=?,restoring=0,started=0,due=0 WHERE cid=?", (phase, row["cid"]))


def blocked(app, cid, join):
    """A view may arrive after confirmation. Only the verified reader stays fenced."""
    if not getattr(app, "state_dir", None):
        return False
    with connection(app) as db:
        row = get(db, cid)
        if row is None:
            return True
        return (row["account"] != account(app) or row["join_id"] != join
                or row["phase"] not in ACTIVE or bool(row["restoring"]))


def change(app, params, *, cancel):
    """Cancellation also fences a confirmation that has not reached this daemon yet."""
    cid = params["conversationId"]
    uid = app.trusted_owner_uid()
    with connection(app, write=True) as db:
        row = get(db, cid)
        if (row is None or row["account"] != account(app) or row["uid"] != uid or row["join_id"] != params["joinId"]
                or row["version"] != params["version"]):
            raise ValueError("stale confirmation")
        phase = row["phase"]
        retry = params.get("operationId")
        if cancel:
            if phase not in (*ACTIVE, "waiting") or retry is not None:
                raise ValueError("cannot cancel a sent request")
            db.execute("""UPDATE group_departure SET version=?, phase='member', restoring=?,
                          started=0, due=0, delay=20 WHERE cid=?""",
                       (str(uuid4()), int(phase == "waiting" or row["restoring"]), cid))
        elif retry is not None:
            if retry != row["operation"] or phase in ACTIVE:
                raise ValueError("invalid retry")
            if phase == "retry":
                db.execute("UPDATE group_departure SET phase='retrying', due=0, delay=20 WHERE cid=?", (cid,))
        elif phase in ACTIVE:
            if fact(db, cid) != (source_of(row), (row["joined"], None)):
                raise ValueError("unverified admission")
            db.execute("""UPDATE group_departure SET phase='waiting', restoring=0, started=?, due=0, delay=20
                          WHERE cid=?""", (now_ms(), cid))
        return get(db, cid)


def page(app, *, cid=None, after="", limit=50):
    """Older databases remember a join time but cannot prove the identity of that join."""
    uid = app.trusted_owner_uid()
    with connection(app) as db:
        if not has(db, "own_membership"):
            return [], None
        keys = db.execute("""SELECT cid,stamp,entry FROM own_membership
            WHERE cid>? AND (? IS NULL OR cid=?) ORDER BY cid LIMIT ?""", (after, cid, cid, limit + 1)).fetchall()
        rows = []
        for key in keys[:limit]:
            row = get(db, key["cid"])
            if row is None:
                if key["stamp"] and key["entry"] is None:
                    rows.append({"cid": key["cid"], "phase": "unverified", "account": account(app)})
            elif row["account"] == account(app) and row["uid"] == uid:
                rows.append(row)
        return rows, keys[limit - 1]["cid"] if len(keys) > limit else None


def recover(app):
    """Make interrupted operations eligible for a check at startup, at most one per round."""
    if not getattr(app, "owner", None) or not getattr(app, "state_dir", None):
        return False
    with connection(app) as db:
        if not has(db, "group_departure"):
            return True
        uid = app.trusted_owner_uid()
        if not uid:
            return False
        pending = "account=? AND uid=? AND phase IN ('waiting','verifying','retry','retrying') AND due>0"
        args = account(app), uid
        if not db.execute("SELECT 1 FROM group_departure WHERE " + pending + " LIMIT 1", args).fetchone():
            return True
    with connection(app, write=True) as db:
        db.execute("UPDATE group_departure SET due=0 WHERE " + pending, args)
    return True


def next_due(app, manual=None):
    if not getattr(app, "owner", None) or not getattr(app, "state_dir", None):
        return None
    with connection(app) as db:
        if not has(db, "group_departure"):
            return None
        uid = app.trusted_owner_uid()
        if not uid:
            return None
        if manual:
            row = get(db, manual)
            return row if (row and row["account"] == account(app) and row["uid"] == uid
                           and row["phase"] in PENDING) else None
        return db.execute("""SELECT * FROM group_departure WHERE account=? AND uid=?
            AND phase IN ('waiting','verifying','retry','retrying') AND due<=?
            ORDER BY due, cid LIMIT 1""", (account(app), uid, now_ms())).fetchone()


def schedule(app, target, *, sending=False, retry=False):
    """Compare the whole attempt, including cancellation's version, before sending."""
    if target["uid"] != app.trusted_owner_uid():
        return False
    with connection(app, write=True) as db:
        row = get(db, target["cid"])
        if (not same(row, target) or row["account"] != account(app) or row["phase"] != target["phase"]
                or row["phase"] not in PENDING or fact(db, row["cid"]) != (source_of(row), (row["joined"], None))):
            return False
        if sending and row["phase"] not in ("waiting", "retrying"):
            return False
        phase = "verifying" if sending else "retry" if retry else row["phase"]
        wait = 20 if sending else row["delay"]
        db.execute("UPDATE group_departure SET phase=?, due=?, delay=? WHERE cid=?",
                   (phase, now_ms() + wait * 1000, min(60, wait + 20), row["cid"]))
        return True
