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
- A row holds the harness it was given for.  Another harness under the same
  member name reads as "ask", even before ``members_changed`` deletes the row.
- ``members_changed`` only ever makes a member ask again, so it takes no origin.
  Its caller must pass a readable cell: an absent cell is not an empty one.
- No request method, command or launch uses this yet.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from mobe.kernel import ipc_errors, process_parent_pid

from .._base import AgentError

CHANGED_EVENT = "agent.member_ask_changed"
REQUESTED, MEMBER_LEFT, HARNESS_CHANGED = "requested", "member-left", "harness-changed"
_NO_ASK = "no-ask"
_MAX_PARENTS = 8
_TABLE = (
    "CREATE TABLE IF NOT EXISTS agent_member_ask_choices ("
    "actor TEXT NOT NULL, entity_token TEXT NOT NULL, member TEXT NOT NULL, "
    "harness TEXT NOT NULL, choice TEXT NOT NULL, set_at_ms INTEGER NOT NULL, "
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

    def asks(self, actor: str, member: str, harness: str) -> bool:
        """False only when a readable row turned the questions off for this member."""

        try:
            agent = self._registry.get(actor)
            if agent is None:
                return True
            with self._registry._lock:
                row = self._registry._db.execute(
                    "SELECT choice FROM agent_member_ask_choices "
                    "WHERE actor = ? AND entity_token = ? AND member = ? AND harness = ?",
                    (agent.actor, agent.entity_token, member, harness),
                ).fetchone()
        except (sqlite3.Error, AgentError, ValueError):
            return True
        return row is None or row[0] != _NO_ASK

    def set(
        self, actor: str, member: str, harness: str, *, ask: bool, origin: str | None, peer_pid: int | None = None,
        terminal_of: Callable[[tuple[int, ...]], str | None] | None = None,
    ) -> bool:
        """Store the choice and return whether it changed.

        *origin* and *peer_pid* are what the socket recorded, never request
        parameters.  *terminal_of* maps the asking processes to the name of the
        member terminal they run in.
        """

        ipc_errors.require_local_operator(origin, "Only this computer can change whether a member asks.")
        if type(ask) is not bool or not all(isinstance(item, str) and item for item in (member, harness)):
            raise ValueError("a member name, its harness and a true or false choice are required")
        agent = self._registry.require(actor)
        processes = _asking_processes(peer_pid)
        terminal = terminal_of(tuple(processes)) if terminal_of is not None and processes else None
        db = self._registry._db
        with self._registry._lock, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_TABLE)
            before = self.asks(agent.actor, member, harness)
            removed = db.execute(
                "DELETE FROM agent_member_ask_choices WHERE actor = ? AND member = ?", (agent.actor, member)
            ).rowcount
            changed = bool(removed) if ask else before
            if not ask:
                db.execute(
                    "INSERT INTO agent_member_ask_choices VALUES (?, ?, ?, ?, ?, ?)",
                    (agent.actor, agent.entity_token, member, harness, _NO_ASK, self._registry.now_ms()),
                )
            if changed:
                self._log("info", "agents", CHANGED_EVENT, agent=agent.actor, member=member,
                          ask=ask, cause=REQUESTED, askedByPids=processes, askedInTerminal=terminal)
        return changed

    def members_changed(self, actor: str, members: Mapping[str, str | None]) -> tuple[str, ...]:
        """Delete the choice of every member that left or changed harness; return their names.

        *members* holds every harness member now in the Agent's cell and its
        harness, None while that is unknown, which leaves its row alone.
        """

        agent = self._registry.require(actor)
        db = self._registry._db
        with self._registry._lock:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = "
                          "'agent_member_ask_choices'").fetchone() is None:
                return ()
            stale = [
                (member, HARNESS_CHANGED if member in members else MEMBER_LEFT)
                for member, harness in db.execute(
                    "SELECT member, harness FROM agent_member_ask_choices WHERE actor = ? ORDER BY member",
                    (agent.actor,),
                ).fetchall()
                if member not in members or members[member] not in (None, harness)
            ]
            if not stale:
                return ()
            with db:
                db.execute("BEGIN IMMEDIATE")
                for member, cause in stale:
                    db.execute("DELETE FROM agent_member_ask_choices WHERE actor = ? AND member = ?",
                               (agent.actor, member))
                    self._log("info", "agents", CHANGED_EVENT, agent=agent.actor, member=member,
                              ask=True, cause=cause, askedByPids=[], askedInTerminal=None)
        return tuple(member for member, _ in stale)


__all__ = ["CHANGED_EVENT", "HARNESS_CHANGED", "MEMBER_LEFT", "MemberAskChoices", "REQUESTED"]
