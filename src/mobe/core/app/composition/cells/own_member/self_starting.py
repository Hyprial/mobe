"""Members that failed only because their harness waits for a dependency (#2237).

Such a harness starts by itself later, and nobody issues another effect for its
member then.  The failure itself names the wait: by the time anybody reads the
harness, it may already run.  The entry is therefore made before the failure is
stored, and the effect looks at the harness once more after delivering it.

An entry is good for that one wait.  The harness row names the wait it is in or
came up from, so an entry ends without a recheck as soon as its harness is
stopped, removed, started anew or finally failed, and a new effect for the
member replaces it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from mobe.core.app.composition.cells.member_rows import _model_vendor
from mobe.core.app.composition.cells.own_member.waiting_change import WaitingChange, WaitingChanges
from mobe.kernel import ipc_errors

_LAUNCH_SETTINGS = ("harness", "headless", "model", "model_binding", "cwd", "args")


@dataclass(frozen=True, slots=True)
class SelfStarting:
    """The failed effect whose member's harness starts by itself."""

    actor: str
    member: str
    attempt_id: str
    deferred_start: str


class MemberEffect(Protocol):
    """What the bookkeeping needs of a member effect intent."""

    @property
    def agent_id(self) -> str: ...

    @property
    def attempt_id(self) -> str: ...

    @property
    def fence(self) -> Any: ...


class SelfStartingMembers:
    """Bookkeeping of ``AppMemberEffectPort`` (mixed into it)."""

    _waiting_changes: WaitingChanges

    def _start_failure(
        self, intent: MemberEffect, harness_id: str, error: BaseException
    ) -> tuple[str, str]:
        """The code and text of a failed launch, noting one that only waits."""

        self._note_deferred_start(intent, harness_id, getattr(error, "deferred_start", None))
        return _error_code(error), str(error)[:300]

    def waiting_change(self, actor: str, member: str) -> WaitingChange | None:
        """The change of a member that is not applied because it needs a dependency."""

        return self._waiting_changes.of_member(actor, member)

    def follow_waiting_changes(self) -> None:
        """Look after the changes that wait for a dependency, on an effect thread."""

        with self._lock:
            if self._closed or not self._waiting_changes.begin_following():
                return
            self._executor.submit(self._waiting_changes.follow)

    def _note_deferred_start(
        self, intent: MemberEffect, harness_id: str, deferred_start: str | None
    ) -> None:
        if deferred_start is not None:
            with self._lock:
                self._deferred_attempts[intent.attempt_id] = (harness_id, deferred_start)

    def _start_was_deferred(self, intent: MemberEffect) -> bool:
        with self._lock:
            return intent.attempt_id in self._deferred_attempts

    def _forget_self_starting(self, intent: MemberEffect) -> None:
        """A new effect decides anew: an earlier failure of its member is over."""

        actor = self._agent_actor(intent.agent_id)
        self._waiting_changes.forget(actor, intent.fence.member)
        with self._lock:
            for harness_id, entry in tuple(self._self_starting.items()):
                if (entry.actor, entry.member) == (actor, intent.fence.member):
                    del self._self_starting[harness_id]

    def _note_self_starting(self, intent: MemberEffect, *, succeeded: bool) -> bool:
        """Remember a member whose effect failed with a deferred start.

        Waiting has not spent the member's one drift restart, so that is given
        back.
        """

        actor = self._agent_actor(intent.agent_id)
        with self._lock:
            deferred = self._deferred_attempts.pop(intent.attempt_id, None)
            if succeeded or deferred is None:
                return False
            harness_id, deferred_start = deferred
            self._self_starting[harness_id] = SelfStarting(
                actor, intent.fence.member, intent.attempt_id, deferred_start
            )
            self._drift_exhausted.pop((intent.agent_id, intent.fence.member), None)
            return True

    def _left_to_waiting_start(
        self, intent: MemberEffect, harnesses: Any, harness_id: str, wanted: Any
    ) -> Any | None:
        """The completion of a member whose harness already waits and starts by itself.

        A start issued here would take its place with a budget of its own; a
        restored harness has the one attempt of its restore.  The policy is
        looked up at the launch.  Only other launch settings need a new start.
        """

        row = harnesses.actor.read_harness(harness_id)
        if row is None or getattr(row, "deferred_start", None) is None or not _still_waits(row):
            return None
        waiting = harnesses.actor.projection.read_launch_spec(harness_id)
        if _model_vendor(waiting) != _model_vendor(wanted) or any(
            getattr(waiting, name, None) != getattr(wanted, name, None)
            for name in _LAUNCH_SETTINGS
        ):
            return None
        self._note_deferred_start(intent, harness_id, row.deferred_start)
        return self._completion(
            intent, None, ipc_errors.HARNESS_START_FAILED, str(row.error or "")[:300]
        )

    def settle_self_starting(self, *, attempt_id: str | None = None) -> list[tuple[str, str]]:
        """End the entries whose wait is over; the agents and members that now run.

        With *attempt_id* only the entry of that effect is looked at.
        """

        with self._lock:
            entries = [
                (harness_id, entry)
                for harness_id, entry in self._self_starting.items()
                if attempt_id in (None, entry.attempt_id)
            ]
        started = []
        for harness_id, entry in entries:
            row = self._app._harnesses.actor.read_harness(harness_id)
            same = row is not None and row.deferred_start == entry.deferred_start
            running = same and row.running
            if same and _still_waits(row):
                continue
            with self._lock:
                if self._self_starting.get(harness_id) is not entry:
                    continue
                del self._self_starting[harness_id]
            if running:
                started.append((entry.actor, entry.member))
        return started


def _still_waits(row: Any) -> bool:
    return not row.running and (row.starting or row.state == "retrying")


def harnesses_marked_for_download(app: Any) -> frozenset[str]:
    """Harnesses whose row is ``failed`` only until their waiting start succeeds."""

    read = getattr(getattr(getattr(app, "_harnesses", None), "actor", None), "read_harnesses", None)
    if not callable(read):
        return frozenset()
    return frozenset(row.harness_id for row in read() if row.download_marked)


def _error_code(error: BaseException) -> str:
    code = getattr(error, "code", None)
    return code if isinstance(code, str) and code else type(error).__name__


__all__ = ["SelfStarting", "SelfStartingMembers", "harnesses_marked_for_download"]
