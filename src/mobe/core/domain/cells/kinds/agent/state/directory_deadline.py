"""One timer for ``agent.list`` rows that change with time alone (#1543, design §A.3).

``DirectoryDeadline`` is state of the Agent actor, which owns the heartbeat table:
``touched`` and ``receive`` run inside that actor's turn and never wait.  It watches
every fresh heartbeat plus what the off-turn directory reader reports per agent (turn
budget and permission wait, and process contact), and arms a single engine timer at the
earliest.  Heartbeats and contact are renewed far more often than they lapse, so a
renewal does not re-arm and is not reported: when the timer fires, the turn compares the
latest heartbeats and contact times in memory and only re-arms if they moved.  A new
deadline earlier than the armed one re-arms at once.  Only agents whose threshold really
passed are reported.

Without demand (no ``agents`` subscription) nothing is armed.  Each demand starts with a
``full`` reader report, which replaces every deadline and arms the timer.

``heartbeat_fresh`` is inclusive at the TTL, so the timer aims ``_MARGIN`` past it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mobe.core.runtime.ports import AgentDirectoryNotice, ignore_agent_directory_notice

_MARGIN = 0.005


@dataclass(frozen=True, slots=True)
class AgentRowDeadlinesCommand:
    """Per reread agent: milliseconds to its next threshold, and ``(source, ms left)`` of its contact.

    ``fresh`` holds the heartbeats that were fresh when the read began: one that expired
    while this report travelled is reported by the next, immediate, timer.  ``listed`` holds
    every agent there is, so a partial report also removes the deadlines of one that is gone."""

    rows: Mapping[str, tuple[int | None, tuple[str, int] | None]]
    listed: frozenset[str]
    fresh: frozenset[str] = frozenset()
    full: bool = False


@dataclass(frozen=True, slots=True)
class AgentRowDeadlineReached:
    token: int


class DirectoryDeadline:
    def __init__(self, liveness, clock) -> None:
        self._liveness, self._clock = liveness, clock
        self._notice: AgentDirectoryNotice = ignore_agent_directory_notice
        self._timers: Any = None
        self._handle: Any = None
        self._contact_left_ms: Callable[[str], int | None] = lambda _source: None
        self._rows: dict[str, float] = {}
        self._contacts: dict[str, tuple[str, float]] = {}
        self._fresh: set[str] = set()
        self._armed: tuple[float, str] | None = None
        self._demand = False
        self._token = 0

    def watch(self, timers, handle, notice: AgentDirectoryNotice,
              contact_left_ms: Callable[[str], int | None]) -> None:
        self._handle, self._notice, self._timers = handle, notice, timers
        self._contact_left_ms = contact_left_ms

    def demand(self, wanted: bool) -> None:
        """Called off-turn; a timer armed by a turn running right now fires once and does nothing."""
        self._demand = wanted
        if not wanted:
            self._cancel()

    def close(self) -> None:
        self.demand(False)
        self._timers = None

    def restarted(self) -> None:
        """The engine fences timers of an earlier generation; a full reread reports deadlines again."""
        self._armed = None
        self._token += 1
        self._notice()

    def touched(self, actor: str) -> None:
        if self._demand:
            self._fresh.add(actor)
            self._arm(self._clock() + self._liveness.ttl_seconds)

    def receive(self, command: object) -> bool:
        if isinstance(command, AgentRowDeadlinesCommand):
            if self._demand:
                self._replace(command)
            return True
        if not isinstance(command, AgentRowDeadlineReached):
            return False
        if command.token == self._token and self._demand:
            self._armed = None
            self._expire()
        return True

    def _replace(self, command: AgentRowDeadlinesCommand) -> None:
        if command.full:
            self._cancel()
            self._armed = None
            self._rows, self._contacts = {}, {}
        for table in (self._rows, self._contacts):
            for actor in table.keys() - command.listed:
                del table[actor]
        now = self._clock()
        for actor, (delay, contact) in command.rows.items():
            self._rows.pop(actor, None)
            self._contacts.pop(actor, None)
            if delay is not None:
                self._rows[actor] = now + delay / 1000
            if contact is not None:
                self._contacts[actor] = contact[0], now + contact[1] / 1000
        self._fresh.update(command.fresh, self._liveness.fresh_heartbeats())
        self._fresh = {actor for actor in self._fresh if self._liveness.has_heartbeat(actor)}
        self._arm_earliest()

    def _expire(self) -> None:
        now = self._clock()
        stale = {actor for actor in self._fresh if not self._liveness.heartbeat_fresh(actor)}
        self._fresh -= stale
        expired = {actor for actor in stale if self._liveness.has_heartbeat(actor)}
        due = {actor for actor, at in self._rows.items() if at <= now}
        for actor in due:
            del self._rows[actor]
        due |= self._lapsed_contacts(now)
        for actor in expired | due:
            self._notice(actor)
        self._arm_earliest()

    def _lapsed_contacts(self, now: float) -> set[str]:
        """Refresh every contact from memory once any is due, so all agents share the next wake."""
        if not any(at <= now for _source, at in self._contacts.values()):
            return set()
        lapsed = set()
        for actor, (source, _at) in tuple(self._contacts.items()):
            left = self._contact_left_ms(source)
            if left:
                self._contacts[actor] = source, now + left / 1000
            else:
                del self._contacts[actor]
                lapsed.add(actor)
        return lapsed

    def _arm_earliest(self) -> None:
        heartbeats = self._liveness.fresh_heartbeats()
        ttl = self._liveness.ttl_seconds
        deadlines = [*self._rows.values(), *(at for _source, at in self._contacts.values()),
                     *(seen + ttl for seen in heartbeats.values())]
        if self._fresh - heartbeats.keys():
            deadlines.append(self._clock())
        if deadlines:
            self._arm(min(deadlines))

    def _arm(self, at: float) -> None:
        timers = self._timers
        if timers is None or not self._demand or (self._armed is not None and self._armed[0] <= at):
            return
        self._cancel()
        self._token += 1
        delay = max(0.0, at - self._clock()) + _MARGIN
        self._armed = at, timers.send_after(self._handle, delay, AgentRowDeadlineReached(self._token))

    def _cancel(self) -> None:
        timers, armed = self._timers, self._armed
        if timers is not None and armed is not None:
            timers.cancel_after(armed[1])
