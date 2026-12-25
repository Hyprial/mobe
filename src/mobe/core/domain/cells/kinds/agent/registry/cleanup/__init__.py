"""Registry facts for cell cleanup. Only a committed incarnation change creates one.

A record lives thirty days from the time stored in it, read with the clock of the
registry that wrote it. ``CleanupRecord.expired`` is the only definition of that; a
time that is missing, zero or ahead of the clock never expires.

``forget_cleanup`` is the one registry write the cell thread makes without an Agent
command. It decides everything in one write transaction: the stored record is the
given one, it is expired, and the Agent is not registered. It never waits, neither for
the registry lock nor for a write of another process, and a miss is an ordinary
answer: the next pass asks again. ``cleanup_current(wait=False)`` gives the cell
thread the same choice for the check it makes while it holds its own lock, and
``cell_cleanups(wait=False)`` gives it to a leave, which reads the list inside a time
limit.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED, OperationalError, Row
from uuid import uuid4

from .._base import Agent, AgentError, agent_id_for_entity_token

_PREFIX = "agent-cell-cleanup:"
_REASONS = ("destroyed", "moved", "landing-rolled-back", "changed-id", "unknown")
RETENTION_MS = 30 * 86_400_000
_BUSY = (SQLITE_BUSY, SQLITE_LOCKED)


@dataclass(frozen=True, slots=True)
class CleanupRecord:
    agent_id: str
    resource_token: str
    owner: str = ""
    machine: str = ""
    entity_token: str = ""
    reason: str = ""
    recorded_at_ms: int = 0

    @classmethod
    def read(cls, row: Row) -> CleanupRecord:
        aid = row["resource_key"][len(_PREFIX) :]
        token = row["resource_token"]
        try:
            data = json.loads(row["payload"])
            if (
                row["active"] == 1
                and token
                and data["agentId"] == aid
                and agent_id_for_entity_token(data["entityToken"]) == aid
                and data["reason"] in _REASONS
                and type(data["recordedAtMs"]) is int
                and isinstance(data["owner"], str)
                and isinstance(data["machine"], str)
            ):
                return cls(
                    aid,
                    token,
                    data["owner"],
                    data["machine"],
                    data["entityToken"],
                    data["reason"],
                    data["recordedAtMs"],
                )
        except (KeyError, TypeError, ValueError, AgentError):
            pass
        return cls(aid, token)

    def expired(self, now_ms: int) -> bool:
        """Whether the thirty days are over at *now_ms* on the registry clock."""
        return 0 < self.recorded_at_ms <= now_ms - RETENTION_MS


class CleanupRecords:
    def _record_cleanup_locked(self, agent: Agent, reason: str | None) -> None:
        aid = agent._agent_id_or_none()
        if aid is None:
            return
        payload = {
            "agentId": aid,
            "owner": agent.owner,
            "machine": agent.machine,
            "entityToken": agent.entity_token,
            "reason": reason if reason in _REASONS else "unknown",
            "recordedAtMs": self.now_ms(),
        }
        self._db.execute(
            "INSERT OR REPLACE INTO lifecycle_resources (resource_key, resource_token, active, payload) VALUES (?, ?, 1, ?)",
            (_PREFIX + aid, uuid4().hex, json.dumps(payload, sort_keys=True)),
        )

    def _forget_cleanup_locked(self, agent: Agent) -> None:
        aid = agent._agent_id_or_none()
        if aid is not None:
            self._db.execute(
                "DELETE FROM lifecycle_resources WHERE resource_key=?", (_PREFIX + aid,)
            )

    def cell_cleanups(self, *, wait: bool = True) -> tuple[CleanupRecord, ...] | None:
        """Every record, or None when ``wait=False`` meets a busy registry lock."""
        if wait:
            with self._lock:
                rows = self._cleanup_rows_locked()
        else:
            if not self._lock.acquire(blocking=False):
                return None
            try:
                rows = self._cleanup_rows_locked()
            finally:
                self._lock.release()
        return tuple(CleanupRecord.read(row) for row in rows)

    def _cleanup_rows_locked(self) -> list:
        return self._db.execute(
            "SELECT * FROM lifecycle_resources WHERE resource_key GLOB ?",
            (_PREFIX + "*",),
        ).fetchall()

    def cleanup_current(
        self, record: CleanupRecord, *, wait: bool = True
    ) -> bool | None:
        """Check the exact record and absence together, including pre-index registrations.

        With ``wait=False`` a registry lock that is not free answers None.
        """
        if (
            not record.reason
            or record.machine != self.machine
            or record.owner != self.owner
        ):
            return False
        if wait:
            with self._lock:
                return self._cleanup_current_locked(record)
        if not self._lock.acquire(blocking=False):
            return None
        try:
            return self._cleanup_current_locked(record)
        finally:
            self._lock.release()

    def _cleanup_current_locked(self, record: CleanupRecord) -> bool:
        row = self._db.execute(
            "SELECT * FROM lifecycle_resources WHERE resource_key=? AND NOT EXISTS "
            "(SELECT 1 FROM agents WHERE agent_id=? OR entity_token=?)",
            (_PREFIX + record.agent_id, record.agent_id, record.entity_token),
        ).fetchone()
        return row is not None and CleanupRecord.read(row) == record

    def forget_cleanup(self, record: CleanupRecord) -> bool:
        """Delete exactly this record once it is expired and its Agent is not registered.

        False also means that the registry was busy; nothing was decided then.
        """
        if (
            not record.reason
            or record.machine != self.machine
            or record.owner != self.owner
        ):
            return False
        key = _PREFIX + record.agent_id
        if not self._lock.acquire(blocking=False):
            return False
        try:
            with self._db:
                if not self._begin_unless_busy():
                    return False
                row = self._db.execute(
                    "SELECT * FROM lifecycle_resources WHERE resource_key=?", (key,)
                ).fetchone()
                if (
                    row is None
                    or CleanupRecord.read(row) != record
                    or not record.expired(self.now_ms())
                ):
                    return False
                deleted = self._db.execute(
                    "DELETE FROM lifecycle_resources WHERE resource_key=? AND resource_token=? "
                    "AND active=1 AND NOT EXISTS "
                    "(SELECT 1 FROM agents WHERE agent_id=? OR entity_token=?)",
                    (
                        key,
                        record.resource_token,
                        record.agent_id,
                        record.entity_token,
                    ),
                ).rowcount
        finally:
            self._lock.release()
        return deleted == 1

    def _begin_unless_busy(self) -> bool:
        """Start the write transaction now, or not at all while another connection writes."""
        waited = self._db.execute("PRAGMA busy_timeout").fetchone()[0]
        self._db.execute("PRAGMA busy_timeout=0")
        try:
            self._db.execute("BEGIN IMMEDIATE")
        except OperationalError as error:
            if error.sqlite_errorcode & 0xFF not in _BUSY:
                raise
            return False
        finally:
            self._db.execute(f"PRAGMA busy_timeout={int(waited)}")
        return True
