"""Member session-ref fences and member ref supersession."""

from __future__ import annotations

from uuid import uuid4
from mobe.kernel import ipc_errors
from mobe.kernel import DaemonRequestError

from mobe.core.runtime.harness import running_interactive_members
from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _required_string,
)

_MEMBER_RELAUNCHED = "member-relaunched"


class _SessionRegistryMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _reject_retired_session_ref(self, actor: str, session_ref: str) -> None:
        if self.agents.is_session_ref_retired(actor, session_ref):
            agent = self.agents.get(actor)
            if agent is None:
                detail = f"agent {actor} was destroyed"
            elif self.agents.retired_session_ref_reason(actor, session_ref) == _MEMBER_RELAUNCHED:
                detail = f"a newer launch of agent {actor} replaced this session"
            else:
                detail = (
                    f"this session ref was retired (the agent that held it was "
                    f"destroyed, or it was retired for agent {actor} itself)"
                )
            raise DaemonRequestError(
                ipc_errors.SESSION_SUPERSEDED,
                f"{detail}; this session is permanently retired",
            )
        self._refuse_dead_session_address(actor)

    def _supersede_earlier_member_refs(
        self, actor: str, session_ref: str | None = None
    ) -> None:
        """Make ``session_ref`` the incarnation's only valid member ref.

        Each launch serves one ref (a fresh launch mints it, a resume reuses
        an older one).  It becomes the newest history entry, every other
        history ref is retired as ``member-relaunched`` (an older launch's
        carrier reads ``SESSION_SUPERSEDED`` and goes quiet instead of
        retrying on ``STALE_SESSION``), and a ``member-relaunched`` retirement
        of the current ref itself is released in the same step.  The newest
        entry observed again, not retired, is the same launch: nothing moves.
        ``session_ref`` defaults to the ref the harness projection serves.
        """

        session_ref = session_ref or self._worker_session_ref(actor)
        agent = self.agents.get(actor)
        if not session_ref or agent is None:
            return
        history = self.agents.session_ref_history(agent.uri, agent.entity_token)
        if (
            history
            and history[-1] == session_ref
            and self.agents.retired_session_ref_reason(actor, session_ref) != _MEMBER_RELAUNCHED
        ):
            return
        self.agents.record_session_ref(agent.uri, agent.entity_token, session_ref)
        self.agents.retire_session_refs(
            agent.uri, agent.entity_token, (), reason=_MEMBER_RELAUNCHED,
            destroy_attempt=f"member-relaunch:{uuid4().hex}", keep=session_ref,
        )

    def _fence_interactive_session(
        self, actor: str, params: JsonObject
    ) -> str:
        """Fence a carrier request by its member session ref.

        A retired ref (a destroyed agent's, or an earlier launch's after a
        member relaunch) answers ``SESSION_SUPERSEDED``; the ref the harness
        projection serves for ``actor`` passes; any other ref answers
        ``STALE_SESSION``.  A request without ``sessionRef`` is not fenced.
        """

        if "sessionRef" not in params:
            return actor
        session_ref = _required_string(params.get("sessionRef"), "sessionRef")
        self._reject_retired_session_ref(actor, session_ref)
        if self._worker_session_ref(actor) == session_ref:
            return actor
        raise DaemonRequestError(
            ipc_errors.STALE_SESSION,
            f"interactive session {session_ref} no longer owns actor {actor}",
        )

    def _fence_live_principal_session(
        self, actor: str, params: JsonObject
    ) -> str:
        """Authenticate a live message/PAC principal without renewing it.

        Managed workers and members expose their current session through the
        harness authority, so the session fence is the whole check; the
        principal must carry a ``sessionRef``.
        """

        _required_string(params.get("sessionRef"), "sessionRef")
        return self._fence_interactive_session(actor, params)

    def _interactive_member_actors(self) -> frozenset[str]:
        """Actors with a running interactive member launch row.

        The daemon's state port serves the rows from its projection without
        copying the whole desired state; a raw file store reads it once.
        """

        read = getattr(self.desired_state, "interactive_member_specs", None)
        rows = (
            read()
            if callable(read)
            else running_interactive_members(self.desired_state.load().harnesses)
        )
        return frozenset(self._canonical_harness_uri(row.name, row) for row in rows)

    def _interactive_actor_liveness(self, actor: str) -> bool | None:
        """Liveness verdict for an actor this daemon speaks for, or None.

        Delegates to the single AgentLiveness model, which folds in the
        harness supervisor's real subprocess state. None means "not this
        daemon's to judge" -- _LocalPresence then falls back to the raw zenoh
        token, the right answer for a genuinely remote peer whose own daemon
        owns that verdict.
        """

        return self._agent_liveness.verdict(actor)
