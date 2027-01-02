"""Local operator decisions. A stop with no receipt never authorizes the destination."""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
import json
from secrets import token_hex
import sqlite3
from threading import Lock

from mobe.core.runtime.harness import external_protocol as protocol
from mobe.kernel import inspect_private_file

from .consent import Intent, Subject


class DispatchBusy(PermissionError):
    """A member cannot enter stopping and grant a new attempt at the same time."""


_dispatch_lock = Lock()
_dispatching: dict[tuple[str, str], set[object]] = {}
_attempts: set[tuple[str, str, str, int]] = set()


@contextmanager
def attempt_window(actor, member, delivery_id, attempt):
    """Exclude reauthorization of the same attempt through its receipt without delaying a pause."""
    key = actor, member, delivery_id, attempt
    with _dispatch_lock:
        if key in _attempts:
            raise DispatchBusy("Member attempt in progress")
        _attempts.add(key)
    try:
        yield
    finally:
        with _dispatch_lock:
            _attempts.remove(key)


@contextmanager
def dispatch_window(actor, member, *, pause=False):
    """Only a pause is exclusive. End the write window before waiting for a receipt."""
    key = actor, member
    token = None if pause else object()
    with _dispatch_lock:
        active = _dispatching.setdefault(key, set())
        if active and (pause or None in active):
            raise DispatchBusy("Member dispatch in progress")
        active.add(token)
    try:
        yield
    finally:
        with _dispatch_lock:
            active.remove(token)
            if not active:
                del _dispatching[key]


@dataclass(frozen=True, slots=True)
class Choice:
    intent: Intent
    version: str
    phase: str
    retire: bool = False


def _unpack(subject, record):
    if record is None:
        return None
    raw = record["proposed"]
    proposed = None
    version = record["version"]
    if raw:
        value = json.loads(raw)
        route = protocol.HostRoute(**value["route"])
        proposed = subject.assignment(route, version, bytes.fromhex(value["key"]))
    return Choice(Intent(subject, record["operation"], record["previous"], record["source"],
                         proposed, record["target"], record["native"]), version, record["phase"], bool(record["retire"]))


class Selections:
    def __init__(self, state: Path):
        self.path = state / "external-selections.sqlite3"

    @contextmanager
    def _db(self, *, write=False):
        if write:
            try:
                self.path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass
        inspect_private_file(self.path)
        url = self.path.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(sqlite3.connect(url, uri=True, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS selections(
                        id INTEGER PRIMARY KEY, slot TEXT NOT NULL, operation TEXT NOT NULL,
                        source TEXT NOT NULL, previous TEXT, target TEXT NOT NULL,
                        proposed TEXT, version TEXT NOT NULL UNIQUE, phase TEXT NOT NULL,
                        member_key TEXT NOT NULL, retire INTEGER NOT NULL,
                        started INTEGER NOT NULL DEFAULT 0, native TEXT, launch TEXT,
                        UNIQUE(slot, operation)
                    )""")
                if "launch" not in {r[1] for r in db.execute("PRAGMA table_info(selections)")}:
                    db.execute("ALTER TABLE selections ADD COLUMN launch TEXT")
            yield db

    def _read(self, db, subject, operation=None, *, require_started=False):
        row = db.execute(
            "SELECT * FROM selections WHERE slot=? AND (? IS NULL OR operation=?) ORDER BY id DESC LIMIT 1",
            (subject.slot, operation, operation),
        ).fetchone()
        if require_started and row and not row["started"]:
            return None
        return _unpack(subject, row)

    def get(self, subject: Subject) -> Choice | None:
        return self.lookup(subject, None)

    def lookup(self, subject, operation):
        if not self.path.exists():
            return None
        with self._db() as db:
            return self._read(db, subject, operation)

    def authorized(self, subject, version, *, require_started=False):
        if not self.path.exists():
            return None
        with self._db() as db:
            latest = self._read(db, subject, require_started=require_started)
        if latest and latest.phase == "external" and latest.version == version:
            return latest.intent.proposed
        return None

    def started(self, choice):
        with self._db() as db:
            row = db.execute(
                "SELECT started FROM selections WHERE version=?",
                (choice.version,),
            ).fetchone()
            return bool(row and row["started"])

    def pending_launch(self, choice):
        with self._db() as db:
            row = db.execute("SELECT * FROM selections WHERE version=?", (choice.version,)).fetchone()
            if not row or row["started"] or _unpack(choice.intent.subject, row) != choice:
                raise PermissionError("No pending launch")
            return row["launch"] if "launch" in row.keys() else None

    def mark_launch(self, choice, *, started, launch=None):
        """Track completion of this launch, including a new explicit start of an approved version."""
        with self._db(write=True) as db:
            if self._read(db, choice.intent.subject) != choice or choice.phase not in {"external", "native"}:
                raise PermissionError("Superseded connection")
            if not started:
                db.execute("UPDATE selections SET started=0, launch=? WHERE version=?", (launch, choice.version))
            elif not db.execute("UPDATE selections SET started=1 WHERE version=? AND launch IS ?",
                                (choice.version, launch)).rowcount:
                raise PermissionError("Superseded launch")

    def reject_launch(self, subject, version):
        """Reject only the current choice while its launch is incomplete."""
        with self._db(write=True) as db:
            db.execute("""
                UPDATE selections SET phase='needs-recovery'
                WHERE id=(SELECT max(id) FROM selections WHERE slot=?)
                AND version=? AND phase='external' AND started=0
            """, (subject.slot, version))

    def phase_for(self, agent):
        if agent is None or not self.path.exists():
            return None
        member_key = protocol.fingerprint(agent.uri, str(agent.entity_token))
        with self._db() as db:
            row = db.execute(
                "SELECT phase FROM selections WHERE member_key=? ORDER BY id DESC LIMIT 1",
                (member_key,),
            ).fetchone()
            return row["phase"] if row else None

    def reserved(self, agent):
        return self.phase_for(agent) not in {None, "native", "revoked"}

    def begin(self, intent: Intent, *, retire=False) -> Choice:
        subject, op, proposed = intent.subject, intent.operation, intent.proposed
        protocol.Call.parse("open", op, {})
        raw = None
        if proposed is None:
            if intent.target not in {"native", "revoked"}:
                raise PermissionError("No destination")
            version = token_hex(16)
        else:
            version = proposed.version
            if (intent.target != "external" or version == intent.previous or
                    proposed != subject.assignment(proposed.route, version, proposed.public_key)):
                raise PermissionError("Invalid target")
            raw = protocol.wire_bytes({"route": asdict(proposed.route), "key": proposed.public_key.hex()}).decode()
        with dispatch_window(subject.agent, subject.member, pause=True), self._db(write=True) as db:
            prior = self._read(db, subject, op)
            if prior:
                if prior.intent != intent or prior.retire != retire:
                    raise PermissionError("Operation conflict")
                return prior
            current = self._read(db, subject)
            if ((current.version if current else None) != intent.previous
                    or (current and current.phase == "stopping")
                    or (not proposed and (not current or current.phase not in {"external", "needs-recovery"}))):
                raise PermissionError("Stale selection")
            db.execute("""
                INSERT INTO selections(slot,operation,source,previous,target,proposed,version,phase,member_key,retire,native)
                VALUES(?,?,?,?,?,?,?,'stopping',?,?,?)
            """, (subject.slot, op, intent.source, intent.previous, intent.target, raw, version,
                  protocol.fingerprint(subject.agent, subject.entity), int(retire), intent.native))
            return Choice(intent, version, "stopping", retire)

    def withdraw(self, subject, operation, version, *, target="revoked", source="release", retire=False, native=None):
        return self.begin(Intent(subject, operation, version, source, None, target, native), retire=retire)

    def _finish(self, choice, phase):
        with self._db(write=True) as db:
            current = self._read(db, choice.intent.subject)
            if current != choice or current.phase != "stopping":
                raise PermissionError("Stop receipt is not current")
            db.execute("UPDATE selections SET phase=? WHERE version=?", (phase, choice.version))
            return Choice(choice.intent, choice.version, phase, choice.retire)

    def require_reapproval(self, choice: Choice):
        self._finish(choice, "needs-recovery")

    def commit(self, choice: Choice) -> Choice:
        return self._finish(choice, choice.intent.target)
