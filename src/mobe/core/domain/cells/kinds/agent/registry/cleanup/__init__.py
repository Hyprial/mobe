"""Registry facts for cell cleanup. Only a committed incarnation change creates one."""

from __future__ import annotations

import json
from dataclasses import dataclass
from sqlite3 import Row
from uuid import uuid4

from .._base import Agent, AgentError, agent_id_for_entity_token

_PREFIX = "agent-cell-cleanup:"
_REASONS = ("destroyed", "moved", "landing-rolled-back", "changed-id", "unknown")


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

    def cell_cleanups(self) -> tuple[CleanupRecord, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM lifecycle_resources WHERE resource_key GLOB ?",
                (_PREFIX + "*",),
            ).fetchall()
        return tuple(CleanupRecord.read(row) for row in rows)

    def cleanup_current(self, record: CleanupRecord) -> bool:
        """Check the exact record and absence together, including pre-index registrations."""
        if (
            not record.reason
            or record.machine != self.machine
            or record.owner != self.owner
        ):
            return False
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM lifecycle_resources WHERE resource_key=? AND NOT EXISTS "
                "(SELECT 1 FROM agents WHERE agent_id=? OR entity_token=?)",
                (_PREFIX + record.agent_id, record.agent_id, record.entity_token),
            ).fetchone()
        return row is not None and CleanupRecord.read(row) == record
