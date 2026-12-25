"""What ``AppMemberEffectPort`` does about a start that another intent overtook (``order.py``).

A stop: the overtaken start ends what it brought up and puts the row back; the stop's receipt comes after it and says
stopped only when nothing is left. A later start: the overtaken one touches nothing, and the later one first sees that
the old program is gone, before it writes the row, so it cannot adopt a program with the old settings. A user's
``agent stop`` removes the row without an intent; a start that finds its row gone ends its program like a stopped one.
"""

from collections.abc import Callable
from typing import Any

from mobe.core.app.composition.cells.member_rows.order import (
    MEMBER_STILL_RUNNING,
    MEMBER_STOP_UNCONFIRMED,
    MEMBER_SUPERSEDED,
)
from mobe.core.app.composition.cells.member_rows.saved import give_up_start, has_terminal, whats_left


class OvertakenStarts:
    def _note_launch(self, intent: Any, launch_spec: Any) -> None:
        self._terminal_member[(intent.agent_id, intent.fence.member)] = has_terminal(launch_spec)

    def _superseded(self, intent: Any) -> Any:
        return self._completion(
            intent, None, MEMBER_SUPERSEDED, f"a later change of {intent.fence.member} took over")

    def _stopped(
        self, intent: Any, completion: Any, left: bool
    ) -> Any:
        """The stop's receipt, after the start it overtook: it says stopped only when nothing is left."""

        key = (intent.agent_id, intent.fence.member)
        if not (left or self._order.unclean(key)):
            return completion
        agent_actor = self._agent_actor(intent.agent_id)
        detail = "the daemon is closing" if self._order.closed else self._left_of(
            intent, self._app._harnesses, agent_actor, self._stop_member(intent), wait=0.0)
        if detail is None:
            self._order.cleared(key)
            return completion
        return self._completion(
            intent, None, MEMBER_STOP_UNCONFIRMED,
            f"{intent.fence.member}: could not confirm the stop ({detail}). Run mobe agent stop {agent_actor}, "
            "then start it again.",
        )

    def _left_of(
        self, intent: Any, harnesses: Any, agent_actor: str, launch_member: str, *, wait: float | None = None
    ) -> str | None:
        terminal = self._terminal_member.get((intent.agent_id, intent.fence.member), True)
        try:
            return whats_left(
                self._app, intent, harnesses, agent_actor, None, launch_member, terminal=terminal, wait=wait)
        except Exception as error:  # noqa: BLE001 - an end that cannot be seen is not an end
            return f"{type(error).__name__}: {error}"[:300]

    def _clear_left(
        self, intent: Any, harnesses: Any, agent_actor: str, launch_member: str
    ) -> Any | None:
        """Before a start writes anything, see that what an overtaken start brought up is gone."""

        key = (intent.agent_id, intent.fence.member)
        if not self._order.unclean(key):
            return None
        self._remove_member(intent, harnesses, agent_actor)
        detail = self._left_of(intent, harnesses, agent_actor, launch_member)
        if detail is None:
            self._order.cleared(key)
            return None
        return self._completion(
            intent, None, MEMBER_STILL_RUNNING,
            f"{intent.fence.member} was not started: its last program may still run ({detail}). "
            f"Run mobe agent stop {agent_actor}, then start it again.",
        )

    def _overtaken(self) -> bool:
        turn = getattr(self._turn, "now", None)
        return turn is not None and (self._order.closed or self._order.newer(turn))

    def _let_go(
        self, intent: Any, harnesses: Any, agent_actor: str, launch_spec: Any,
        undo: Callable[[], None], *, started: bool, removed: bool = False,
    ) -> None:
        """A stop: end what this start brought up. A later start: leave it to that one. Closing: leave it."""

        turn = self._turn.now
        if removed or (not self._order.closed and self._order.stopped_since(turn)):
            if not give_up_start(
                    self._app, intent, harnesses, agent_actor, launch_spec, undo, overtaken=started,
                    wait=0.0 if self._order.closed else None):
                turn.left = True
        elif started and not self._order.closed:
            turn.left = True

    def _give_up(
        self, intent: Any, harnesses: Any, agent_actor: str, launch_spec: Any,
        undo: Callable[[], None],
    ) -> None:
        turn = getattr(self._turn, "now", None)
        overtaken = turn is not None and self._order.stopped_since(turn)
        clean = give_up_start(
            self._app, intent, harnesses, agent_actor, launch_spec, undo, overtaken=overtaken,
            wait=0.0 if self._order.closed else None)
        if not clean and turn is not None:
            turn.left = True
