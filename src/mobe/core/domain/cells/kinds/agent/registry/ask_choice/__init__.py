"""Whether one member of an Agent on this device may run without asking.

Decision record (hc-only step 2, #2463, t1rd 2026-12-24):
- The choice lives in its own table of the agent registry database, created by
  the first write.  A row exists only while "do not ask" is on.  An older
  version never reads the table, so its members ask, and the row survives it.
- A missing table, a missing, foreign or unreadable row and a database error all
  read as "ask".  The registry's name lookup answers "no such agent" for a database
  error too, so that answer is checked before the reason says "not chosen".  A row belongs to one incarnation of the Agent.
- Only a request from this home's local socket may change the choice.  Agent
  tool interfaces, phones, organization peers and the daemon's own calls are
  refused.  An agent that runs the command in its own shell is admitted: on this
  computer it acts as the user (d-agent-acts-as-user, owner 2026-12-21).
- A cell document is never read here, so whoever may edit a cell cannot change
  the choice.  To keep them from widening it either, the row holds the answer of
  ``member_tools`` that the user confirmed.  While the current answer is wider,
  the member asks: all tools instead of a list, a listed rule that was not
  confirmed, or a confirmed deny rule that is gone.  Rules are compared as text.
  The row stays, so the choice holds again once the answer is back within it.
- The user agreed to this folder and these permissions, so the row holds both.
  Another folder or a wider start option makes the member ask, and ``Asking``
  names the option.  ``launch_scope.py`` holds the list of options and the rules.
  A row without these fields was written before they existed and reads as "ask".
- Known limit: the model is not part of it.  Another model asks no new question.
- An answer that cannot be confirmed (an unreadable document, or rules the
  harness cannot apply) makes the member ask as well.
- ``Asking`` says why.  Its truth value is the answer, so a caller that forgets
  ``.asks`` is not misled.
- Every change is logged inside its transaction, so a change that cannot be
  logged does not happen.  The log names the asking process and its parents by
  id, and the member terminal when the caller can tell.  A command line may hold
  secrets, so neither it nor any other text of the process is logged.  The
  confirmed rules, the folder and the start options appear as digests, and the
  options that carry permission by name, never with a value.
- A row holds the harness it was given for.  Another harness under the same
  member name reads as "ask", even before ``members_changed`` deletes the row.
- ``members_changed`` only ever makes a member ask again, so it takes no origin.
  Its caller must pass a readable cell: an absent cell is not an empty one.
- ``agent_reset`` deletes every choice of an Agent.  A reset keeps the Agent's row
  and token, so nothing else would delete them.
- No request method, command or launch uses this yet.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from mobe.kernel import ipc_errors, process_parent_pid

from .._base import AgentError
from .launch_scope import MemberLaunch, launch_permissions, wider_permission

CHANGED_EVENT = "agent.member_ask_changed"
REQUESTED, MEMBER_LEFT, HARNESS_CHANGED, AGENT_RESET = "requested", "member-left", "harness-changed", "agent-reset"
NOT_CHOSEN, OTHER_HARNESS, UNREADABLE_CHOICE = "not-chosen", "other-harness", "unreadable-choice"
UNCONFIRMABLE, ALL_TOOLS_NOW, TOOLS_ADDED, DENY_REMOVED = (
    "unconfirmable-tools", "all-tools-now", "tools-added", "deny-removed")
FOLDER_CHANGED, OPTION_WIDER, UNCONFIRMABLE_LAUNCH = "folder-changed", "start-option-wider", "unconfirmable-launch"
_NO_ASK = "no-ask"
_ANY, _LISTED = "no-ask-any", "no-ask-listed"
_CONFIRMABLE_REASONS = ("no-list", "shipped-list", "changed-list")
_MAX_PARENTS = 8
_TABLE = (
    "CREATE TABLE IF NOT EXISTS agent_member_ask_choices ("
    "actor TEXT NOT NULL, entity_token TEXT NOT NULL, member TEXT NOT NULL, "
    "harness TEXT NOT NULL, choice TEXT NOT NULL, confirmed TEXT NOT NULL, set_at_ms INTEGER NOT NULL, "
    "PRIMARY KEY (actor, member), "
    "FOREIGN KEY (actor, entity_token) REFERENCES agents(actor, entity_token) ON DELETE CASCADE)"
)


class Tools(Protocol):
    """The answer of ``member_tools`` for one member."""

    permissions: str
    allow: tuple[str, ...]
    deny: tuple[str, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class Asking:
    """Whether a member asks, and why; *reason* is None when it does not.

    *option* names the start option that became wider, for ``OPTION_WIDER`` only.
    """

    reason: str | None
    option: str | None = None

    @property
    def asks(self) -> bool:
        return self.reason is not None

    def __bool__(self) -> bool:
        return self.asks


def _confirmable(tools: Tools) -> bool:
    return tools.permissions in (_ANY, _LISTED) and tools.reason in _CONFIRMABLE_REASONS


def _encoded(tools: Tools) -> dict[str, object]:
    rules = {"allow": tools.allow, "deny": tools.deny}
    if any(isinstance(value, str) or not all(isinstance(rule, str) for rule in value) for value in rules.values()):
        raise ValueError("confirmed tool rules must be lists of text")
    return {"permissions": tools.permissions, **{key: sorted(set(value)) for key, value in rules.items()}}


def _digest(value: Mapping[str, object]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _decoded(value: object) -> tuple[str, frozenset[str], frozenset[str]]:
    if not isinstance(value, dict) or value.get("permissions") not in (_ANY, _LISTED):
        raise ValueError("unreadable confirmed tools")
    rules = [value.get("allow"), value.get("deny")]
    if not all(isinstance(item, list) and all(isinstance(rule, str) for rule in item) for item in rules):
        raise ValueError("unreadable confirmed tools")
    return value["permissions"], frozenset(rules[0]), frozenset(rules[1])


def _launch_asks(harness: str, stored: Mapping[str, object], launch: Mapping[str, object]) -> Asking:
    """Whether *launch* leaves the folder or the permissions the user agreed to."""

    if not isinstance(stored.get("folder"), str):
        raise ValueError("no agreed folder")
    option = wider_permission(harness, stored.get("options"), launch["options"])
    if stored["folder"] != launch["folder"]:
        return Asking(FOLDER_CHANGED)
    return Asking(OPTION_WIDER, option) if option else Asking(None)


def _wider(stored: object, now: Tools) -> str | None:
    """Why *now* allows more than the *stored* confirmation, or None."""

    permissions, allow, deny = _decoded(stored)
    if permissions == _LISTED and now.permissions == _ANY:
        return ALL_TOOLS_NOW
    if permissions == _LISTED and not allow.issuperset(now.allow):
        return TOOLS_ADDED
    return None if deny.issubset(now.deny) else DENY_REMOVED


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

    def _has_table(self) -> bool:
        return self._registry._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'agent_member_ask_choices'"
        ).fetchone() is not None

    def asks(self, actor: str, member: str, harness: str, now: Tools, launch: MemberLaunch) -> Asking:
        """Does not ask only while a readable choice covers *now* and *launch*.

        *now* is the current answer of ``member_tools``; *launch* holds the folder
        and the start options this very launch uses.
        """

        try:
            agent = self._registry.get(actor)
            if agent is None:
                self._registry._read_addressed(actor)
                return Asking(NOT_CHOSEN)
            with self._registry._lock:
                row = self._registry._db.execute(
                    "SELECT harness, choice, confirmed FROM agent_member_ask_choices "
                    "WHERE actor = ? AND entity_token = ? AND member = ?",
                    (agent.actor, agent.entity_token, member),
                ).fetchone() if self._has_table() else None
            if row is None:
                return Asking(NOT_CHOSEN)
            if row[0] != harness:
                return Asking(OTHER_HARNESS)
            if row[1] != _NO_ASK:
                return Asking(UNREADABLE_CHOICE)
            stored = json.loads(row[2]) if isinstance(row[2], str) else None
            reason = _wider(stored, now) if _confirmable(now) else UNCONFIRMABLE
            if reason is not None:
                return Asking(reason)
            try:
                current = launch_permissions(harness, launch)
            except ValueError:
                return Asking(UNCONFIRMABLE_LAUNCH)
            return _launch_asks(harness, stored, current)
        except (sqlite3.Error, AgentError, ValueError):
            return Asking(UNREADABLE_CHOICE)

    def set(
        self, actor: str, member: str, harness: str, *, ask: bool, origin: str | None,
        confirmed: Tools | None = None, launch: MemberLaunch | None = None, peer_pid: int | None = None,
        terminal_of: Callable[[tuple[int, ...]], str | None] | None = None,
    ) -> bool:
        """Store the choice and return whether it changed.

        *origin* and *peer_pid* are what the socket recorded, never request
        parameters.  Turning the questions off needs what the user agreed to:
        *confirmed*, the answer of ``member_tools``, and *launch*, the folder and
        the start options.  *terminal_of* maps the asking processes to the name of
        the member terminal they run in.
        """

        ipc_errors.require_local_operator(origin, "Only this computer can change whether a member asks.")
        if type(ask) is not bool or not all(isinstance(item, str) and item for item in (member, harness)):
            raise ValueError("a member name, its harness and a true or false choice are required")
        if not ask and (confirmed is None or not _confirmable(confirmed)):
            raise ValueError("turning the questions off needs tools that the user can confirm")
        if not ask and launch is None:
            raise ValueError("turning the questions off needs the folder and the start options the user agreed to")
        tools = None if ask else _encoded(confirmed)
        place = None if ask else launch_permissions(harness, launch)
        agreed = None if ask else json.dumps({**tools, **place}, sort_keys=True)
        agent = self._registry.require(actor)
        processes = _asking_processes(peer_pid)
        terminal = terminal_of(tuple(processes)) if terminal_of is not None and processes else None
        db = self._registry._db
        with self._registry._lock, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_TABLE)
            wanted = (agent.entity_token, harness, _NO_ASK, agreed)
            before = None if ask else db.execute(
                "SELECT entity_token, harness, choice, confirmed FROM agent_member_ask_choices "
                "WHERE actor = ? AND member = ?", (agent.actor, member),
            ).fetchone()
            removed = db.execute(
                "DELETE FROM agent_member_ask_choices WHERE actor = ? AND member = ?", (agent.actor, member)
            ).rowcount
            changed = bool(removed) if ask else before is None or tuple(before) != wanted
            if not ask:
                db.execute(
                    "INSERT INTO agent_member_ask_choices VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (agent.actor, agent.entity_token, member, harness, _NO_ASK, agreed, self._registry.now_ms()),
                )
            if changed:
                self._log("info", "agents", CHANGED_EVENT, agent=agent.actor, member=member,
                          ask=ask, tools=None if ask else confirmed.permissions,
                          toolsDigest=None if ask else _digest(tools), launchDigest=None if ask else _digest(place),
                          permissionOptions=[] if ask else sorted(place["options"]), cause=REQUESTED,
                          askedByPids=processes, askedInTerminal=terminal)
        return changed

    def members_changed(self, actor: str, members: Mapping[str, str | None]) -> tuple[str, ...]:
        """Delete the choice of every member that left or changed harness; return their names.

        *members* holds every harness member now in the Agent's cell and its
        harness, None while that is unknown, which leaves its row alone.
        """

        def cause(member: str, harness: str) -> str | None:
            if member not in members:
                return MEMBER_LEFT
            return None if members[member] in (None, harness) else HARNESS_CHANGED

        return self._delete(actor, cause)

    def agent_reset(self, actor: str) -> tuple[str, ...]:
        """Delete every choice of an Agent that is reset; return the names of its members."""

        return self._delete(actor, lambda member, harness: AGENT_RESET)

    def _delete(self, actor: str, cause_of: Callable[[str, str], str | None]) -> tuple[str, ...]:
        """Delete and log every choice of *actor* that *cause_of* gives a cause for, all or none."""

        agent = self._registry.require(actor)
        db = self._registry._db
        with self._registry._lock:
            if not self._has_table():
                return ()
            rows = db.execute(
                "SELECT member, harness FROM agent_member_ask_choices WHERE actor = ? ORDER BY member",
                (agent.actor,),
            ).fetchall()
            stale = [(member, cause) for member, harness in rows if (cause := cause_of(member, harness)) is not None]
            if not stale:
                return ()
            with db:
                db.execute("BEGIN IMMEDIATE")
                for member, cause in stale:
                    db.execute("DELETE FROM agent_member_ask_choices WHERE actor = ? AND member = ?",
                               (agent.actor, member))
                    self._log("info", "agents", CHANGED_EVENT, agent=agent.actor, member=member,
                              ask=True, tools=None, toolsDigest=None, launchDigest=None, permissionOptions=[],
                              cause=cause, askedByPids=[], askedInTerminal=None)
        return tuple(member for member, _ in stale)


__all__ = [
    "AGENT_RESET", "ALL_TOOLS_NOW", "Asking", "CHANGED_EVENT", "DENY_REMOVED", "FOLDER_CHANGED", "HARNESS_CHANGED",
    "MEMBER_LEFT", "MemberAskChoices", "MemberLaunch", "NOT_CHOSEN", "OPTION_WIDER", "OTHER_HARNESS", "REQUESTED",
    "TOOLS_ADDED", "UNCONFIRMABLE", "UNCONFIRMABLE_LAUNCH", "UNREADABLE_CHOICE",
]
