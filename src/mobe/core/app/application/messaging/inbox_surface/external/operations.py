"""Idempotency references only. Delivery, history and reminders remain inbox-owned."""

from contextlib import closing, contextmanager
import sqlite3

from mobe.kernel import inspect_private_file

_FIELDS = ("status", "messageId", "replyMessageId", "conversationId")


class Operations:
    def __init__(self, state_dir, scope, caller):
        self.path = state_dir / "external-operations.sqlite3"
        self.scope = scope
        self.caller = caller

    @contextmanager
    def _open(self, *, write=False):
        if write:
            try:
                self.path.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass
        inspect_private_file(self.path)
        url = self.path.absolute().as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(sqlite3.connect(url, uri=True, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS operations(
                        scope TEXT NOT NULL, operation TEXT NOT NULL, caller TEXT NOT NULL,
                        action TEXT NOT NULL, digest TEXT NOT NULL, business_key TEXT,
                        status TEXT, messageId TEXT, replyMessageId TEXT, conversationId TEXT,
                        PRIMARY KEY(scope, operation)
                    ) WITHOUT ROWID""")
            yield db

    def _one(self, db, operation):
        return db.execute("SELECT * FROM operations WHERE scope=? AND operation=?",
                          (self.scope, operation)).fetchone()

    def record(self, operation):
        if not self.path.exists():
            return None
        with self._open() as db:
            row = self._one(db, operation)
            return row if row and row["caller"] == self.caller else None

    def begin(self, call, business_key):
        with self._open(write=True) as db:
            previous = self._one(db, call.operation)
            if previous:
                if (previous["caller"] != self.caller or previous["action"] != call.action
                        or previous["digest"] != call.digest):
                    raise PermissionError("Operation conflict")
                return False
            db.execute(
                "INSERT INTO operations (scope,operation,caller,action,digest,business_key) VALUES (?,?,?,?,?,?)",
                (self.scope, call.operation, self.caller, call.action, call.digest, business_key),
            )
            return True

    def finish(self, operation, answer):
        if answer.get("status") == "unknown":
            return
        with self._open(write=True) as db:
            db.execute(
                "UPDATE operations SET status=?, messageId=?, replyMessageId=?, conversationId=? "
                "WHERE scope=? AND operation=? AND caller=? AND status IS NULL",
                (*(answer.get(k) for k in _FIELDS), self.scope, operation, self.caller),
            )

    @staticmethod
    def answer(record):
        return {k: record[k] for k in _FIELDS if record[k]} if record else {}
