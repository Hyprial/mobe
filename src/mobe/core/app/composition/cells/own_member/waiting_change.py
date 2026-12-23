"""Settings of a running own member that wait for a dependency (#2237, #2279).

A restart that needs a dependency which is not there yet is refused before it
stops anything: the worker goes on with the settings it has.  Nobody else asks
for that dependency then, so an entry made here carries its preparation on and
has the member rechecked once it is ready.  Reconcile plans that recheck with
the newest document: a later change is applied instead, and one that was
withdrawn is not applied at all.  What a failed apply leads to is decided there
too.

An entry ends when its member gets a new effect or has no harness any more.
After the recheck was asked for it only says what the member still waits for.
One whose preparation finally failed only keeps the reason: nothing is tried
again until somebody starts the Agent.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

_UNKNOWN_REASON = "未知原因"


class DependencyState(Enum):
    """What is known about the dependency of a launch spec."""

    READY = "ready"
    WAITING = "waiting"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class WaitingChange:
    """A refused restart whose member keeps running its earlier settings.

    ``failure`` is the short cause once the preparation has finally failed, and
    ``rechecked`` is set as soon as the member was rechecked.
    """

    actor: str
    member: str
    attempt_id: str
    spec: Any
    failure: str | None = None
    rechecked: bool = False


class WaitingChanges:
    """The waiting changes of ``AppMemberEffectPort``, one per harness."""

    def __init__(self, app: Any, recheck: Callable[[Any, str, str], None]) -> None:
        self._app = app
        self._recheck = recheck
        self._lock = threading.Lock()
        self._entries: dict[str, WaitingChange] = {}
        self._following = False

    def note(self, harnesses: Any, harness_id: str, change: WaitingChange) -> DependencyState:
        """Remember a refused restart when its dependency is what is missing."""

        state, failure = _dependency_state(harnesses, change.spec)
        if state in (DependencyState.WAITING, DependencyState.FAILED):
            with self._lock:
                self._entries[harness_id] = replace(change, failure=failure)
        return state

    def forget(self, actor: str, member: str) -> None:
        """A new effect decides anew about the settings of its member."""

        with self._lock:
            for harness_id, entry in tuple(self._entries.items()):
                if (entry.actor, entry.member) == (actor, member):
                    del self._entries[harness_id]

    def holds(self, attempt_id: str) -> bool:
        with self._lock:
            return any(entry.attempt_id == attempt_id for entry in self._entries.values())

    def of_member(self, actor: str, member: str) -> WaitingChange | None:
        with self._lock:
            return next(
                (
                    entry
                    for entry in self._entries.values()
                    if (entry.actor, entry.member) == (actor, member)
                ),
                None,
            )

    def begin_following(self) -> bool:
        """Whether there is something to follow and nobody follows it already."""

        with self._lock:
            if self._following or not self._entries:
                return False
            self._following = True
            return True

    def follow(self) -> None:
        """Carry every waiting preparation on, and recheck the members that can go on."""

        try:
            with self._lock:
                entries = tuple(self._entries.items())
            for harness_id, entry in entries:
                self._follow(harness_id, entry)
        finally:
            with self._lock:
                self._following = False

    def _follow(self, harness_id: str, entry: WaitingChange) -> None:
        harnesses = self._app._harnesses
        if harnesses.actor.read_harness(harness_id) is None:
            self._end(harness_id, entry)
            return
        if entry.failure is not None or entry.rechecked:
            return
        state, failure = _dependency_state(harnesses, entry.spec)
        if state is DependencyState.READY:
            self._go_on(harness_id, entry)
        elif state is not DependencyState.WAITING:
            self._change(harness_id, entry, replace(entry, failure=failure or _UNKNOWN_REASON))

    def _go_on(self, harness_id: str, entry: WaitingChange) -> None:
        """Recheck the member once its harness runs; one that comes up is awaited."""

        row = self._app._harnesses.actor.read_harness(harness_id)
        if row is not None and not row.running and (row.starting or row.state == "retrying"):
            return
        if row is None or not row.running:
            self._end(harness_id, entry)
        elif self._change(harness_id, entry, replace(entry, rechecked=True)):
            self._recheck(self._app, entry.actor, entry.member)

    def _change(self, harness_id: str, entry: WaitingChange, changed: WaitingChange) -> bool:
        with self._lock:
            if self._entries.get(harness_id) is not entry:
                return False
            self._entries[harness_id] = changed
            return True

    def _end(self, harness_id: str, entry: WaitingChange) -> None:
        with self._lock:
            if self._entries.get(harness_id) is entry:
                del self._entries[harness_id]


def _dependency_state(harnesses: Any, spec: Any) -> tuple[DependencyState, str | None]:
    """Carry the preparation of ``spec`` on, and why it failed when it did."""

    follow = getattr(harnesses, "follow_preparation", None)
    if not callable(follow):
        return DependencyState.UNKNOWN, None
    try:
        follow(spec)
    except Exception as error:  # noqa: BLE001 - the marks of the error say what it means
        if getattr(error, "start_deferred", False) is True:
            return DependencyState.WAITING, None
        if getattr(error, "permanent_start_failure", False) is True:
            return DependencyState.FAILED, getattr(error, "short_reason", _UNKNOWN_REASON)
        return DependencyState.UNKNOWN, None
    return DependencyState.READY, None


__all__ = ["DependencyState", "WaitingChange", "WaitingChanges"]
