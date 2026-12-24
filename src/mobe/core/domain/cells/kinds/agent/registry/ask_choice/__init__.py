"""Whether one member of an Agent on this device may run without asking.

Decision record (hc-only step 2, #2463, t1rd 2026-12-24):
- The choice lives in its own table of the agent registry database, created by
  the first write.  A row exists only while "do not ask" is on.  An older
  version never reads the table, so its members ask, and the row survives it.
- A missing table, a missing, foreign or unreadable row and a database error all
  read as "ask".  A row belongs to one incarnation of the Agent.
- Only a request from this home's local socket may change the choice.  Agent
  tool interfaces, phones, organization peers and the daemon's own calls are
  refused.  An agent that runs the command in its own shell is admitted: on this
  computer it acts as the user (d-agent-acts-as-user, owner 2026-12-21).
- A cell document is never read here, so whoever may edit a cell cannot change
  the choice.
- Every change is logged inside its transaction, so a change that cannot be
  logged does not happen.  The log names the asking process and its parents by
  id, and the member terminal when the caller can tell.  A command line may hold
  secrets, so neither it nor any other text of the process is logged.
- No request method, command or launch uses this yet.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from mobe.kernel import ipc_errors, process_parent_pid

from .._base import AgentError

CHANGED_EVENT = "agent.member_ask_changed"
_NO_ASK = "no-ask"
_MAX_PARENTS = 8
_TABLE = (
    "CREATE TABLE IF NOT EXISTS agent_member_ask_choices ("
    "actor TEXT NOT NULL, entity_token TEXT NOT NULL, member TEXT NOT NULL, "
    "choice TEXT NOT NULL, set_at_ms INTEGER NOT NULL, "
    "PRIMARY KEY (actor, member), "
    "FOREIGN KEY (actor, entity_token) REFERENCES agents(actor, entity_token) ON DELETE CASCADE)"
)


def _asking_processes(pid: int | None) -> list[int]:
    chain: list[int] = []
    while type(pid) is int and pid > 1 and pid not in chain and len(chain) < _MAX_PARENTS:
        chain.append(pid)
        pid = process_parent_pid(pid)
    return chain


class MemberAskChoices:
    """The one reader and writer of the choice; *registry* is this device's agent registry."""

    def __init__(self, registry: Any, log: Callable[..., None]) -> None:
        self._registry = registry
        self._log = log

    def asks(self, actor: str, member: str) -> bool:
        """False only when a readable row turned the questions off for this member."""

        try:
            agent = self._registry.get(actor)
            if agent is None:
                return True
            with self._registry._lock:
                row = self._registry._db.execute(
                    "SELECT choice FROM agent_member_ask_choices "
                    "WHERE actor = ? AND entity_token = ? AND member = ?",
                    (agent.actor, agent.entity_token, member),
                ).fetchone()
        except (sqlite3.Error, AgentError, ValueError):
            return True
        return row is None or row[0] != _NO_ASK

    def set(
        self, actor: str, member: str, *, ask: bool, origin: str | None, peer_pid: int | None = None,
        terminal_of: Callable[[tuple[int, ...]], str | None] | None = None,
    ) -> bool:
        """Store the choice and return whether it changed.

        *origin* and *peer_pid* are what the socket recorded, never request
        parameters.  *terminal_of* maps the asking processes to the name of the
        member terminal they run in.
        """

        ipc_errors.require_local_operator(origin, "Only this computer can change whether a member asks.")
        if type(ask) is not bool or not isinstance(member, str) or not member:
            raise ValueError("a member name and a true or false choice are required")
        agent = self._registry.require(actor)
        processes = _asking_processes(peer_pid)
        terminal = terminal_of(tuple(processes)) if terminal_of is not None and processes else None
        db = self._registry._db
        with self._registry._lock, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_TABLE)
            before = self.asks(agent.actor, member)
            db.execute(
                "DELETE FROM agent_member_ask_choices WHERE actor = ? AND member = ?", (agent.actor, member)
            )
            if not ask:
                db.execute(
                    "INSERT INTO agent_member_ask_choices VALUES (?, ?, ?, ?, ?)",
                    (agent.actor, agent.entity_token, member, _NO_ASK, self._registry.now_ms()),
                )
            if before != ask:
                self._log("info", "agents", CHANGED_EVENT, agent=agent.actor, member=member,
                          ask=ask, askedByPids=processes, askedInTerminal=terminal)
        return before != ask


__all__ = ["CHANGED_EVENT", "MemberAskChoices"]
