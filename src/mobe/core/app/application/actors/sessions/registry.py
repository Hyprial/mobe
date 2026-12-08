"""Interactive session fences, member ref supersession, channel leases and status projection of the persisted session rows."""

from __future__ import annotations

from __future__ import annotations
import hashlib
import hmac
import time
from typing import Any, TYPE_CHECKING
from uuid import uuid4
from mobe import __version__
from mobe.identity import (
    RUNTIME_INTERACTIVE,
)
from mobe.kernel import ipc_errors
from mobe.kernel import DaemonRequestError
from mobe.kernel import (
    CHANNEL_LIVENESS_TTL_SECONDS,
    channel_generation,
)
from mobe.core.runtime.agent.desired_state  import (
    InteractiveSession,
)
from mobe.core.runtime.harness.session_actor  import owner_only_relocation
if TYPE_CHECKING:
    pass

from mobe.core.edge.api.ipc.params import (
    JsonObject,
    _required_string,
)

_MEMBER_RELAUNCHED = "member-relaunched"


def _channel_lease_token(value: object) -> str:
    if not isinstance(value, str) or not (32 <= len(value) <= 256):
        raise DaemonRequestError(
            ipc_errors.INVALID_CHANNEL_LEASE,
            "channelLeaseToken must be an opaque 32-256 character token",
        )
    return value

def _verify_channel_lease(session: InteractiveSession, token: object) -> None:
    expected = session.channel_lease_digest
    if expected is None:
        raise DaemonRequestError(
            ipc_errors.CHANNEL_LIVENESS_UNAVAILABLE,
            "channel registration has no operational liveness lease",
        )
    supplied = hashlib.sha256(_channel_lease_token(token).encode()).hexdigest()
    if not hmac.compare_digest(supplied, expected):
        raise DaemonRequestError(
            ipc_errors.INVALID_CHANNEL_LEASE,
            "channel liveness lease did not match the registered session",
        )

def _interactive_session_status(
    session: Any,
    *,
    current_epoch: str | None,
    online: bool,
    last_observed: tuple[str, str, float] | None = None,
    now: float | None = None,
) -> JsonObject:
    """Separate durable registration, generation, observation, and liveness."""

    serialize = getattr(session, "to_json", None)
    status = serialize() if callable(serialize) else session.to_payload()
    status["online"] = online
    # The one-way lease verifier is daemon recovery state, not operator
    # telemetry. The digest is a same-OS-user misuse check, not a cryptographic
    # authentication boundary or an anti-replay promise.
    status.pop("channelLeaseDigest", None)
    if session.source == "claude-channel":
        observed_age: float | None = None
        if (
            last_observed is not None
            and current_epoch is not None
            and last_observed[:2] == (session.session_ref, current_epoch)
        ):
            observed_age = max(
                0.0,
                (time.monotonic() if now is None else now) - last_observed[2],
            )
        recently_observed = (
            observed_age is not None
            and observed_age <= CHANNEL_LIVENESS_TTL_SECONDS
        )
        lease_capable = bool(
            getattr(session, "channel_lease_backed", False)
            or getattr(session, "channel_lease_digest", None) is not None
        )
        status["channelRegistered"] = True
        status["channelCurrentThisGeneration"] = current_epoch is not None
        status["channelCurrentEpoch"] = current_epoch
        status["channelRecentlyObserved"] = recently_observed
        status["channelAlive"] = bool(
            lease_capable and current_epoch is not None and recently_observed
        )
        if status["channelAlive"]:
            status["channelLiveness"] = "alive"
        elif lease_capable:
            status["channelLiveness"] = "stale"
        else:
            status["channelLiveness"] = "unverified"
        if observed_age is not None:
            status["channelLastObservedAgeMs"] = int(observed_age * 1000)
    if session.source == "claude-channel" or session.runtime == "claude_interactive":
        status["channelGeneration"] = channel_generation(
            build_version=session.channel_build_version,
            protocol_version=session.channel_protocol_version,
        )
        # A channel that registered with an older build still speaks a schema
        # compiled into that stdio process.  Protocol 2 alone cannot tell old
        # from current (summary predates the protocol bump), so compare the
        # build token the process was launched from.
        if session.channel_build_version is not None:
            status["channelBuildStale"] = (
                session.channel_build_version != __version__
            )
    return status

def _session_harness(session: InteractiveSession) -> str:
    """Which harness an interactive session is running on.

    An InteractiveSession never stored a harness (it did not need to when
    nothing compared connectors across harnesses); its ``runtime`` is spelled
    ``<harness>_interactive`` and its ``source`` ``<harness>-channel``, so the
    harness is recoverable without changing that record's schema.
    """

    runtime = (session.runtime or "").strip()
    if runtime:
        candidate = runtime.split("_", 1)[0]
        if candidate:
            return candidate
    source = (session.source or "").strip()
    if source:
        candidate = source.split("-", 1)[0]
        if candidate:
            return candidate
    return "claude"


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
        """Reject an MCP child after a newer TUI owns the actor registration.

        Returns the canonical actor the request must continue under. An
        owner-segment-only relocation -- the owner migration rewrote this same
        session's stored address -- is NOT a supersede: the surviving carrier
        keeps serving under the migrated (canonical) spelling, so its fetches,
        replies, and acks key on the rows the migration left behind (#352).
        """

        if "sessionRef" not in params:
            return actor
        session_ref = _required_string(params.get("sessionRef"), "sessionRef")
        self._reject_retired_session_ref(actor, session_ref)
        current = next(
            (
                item
                for item in self._agent_session_domains.session.read_sessions()
                if item.actor == actor
            ),
            None,
        )
        if current is None or current.session_ref != session_ref:
            # A daemon-managed worker owns no interactive session; accept its
            # pre-registered worker session so its own harness_send/read pass.
            if self._worker_session_ref(actor) == session_ref:
                return actor
            if current is not None:
                # A *different* interactive session now owns this actor: a newer
                # register superseded this one (last-writer-wins, keyed by actor).
                # This is a terminal ownership verdict -- the losing stdio Channel
                # child must go quiet, never re-register. A distinct code lets it
                # tell this apart from "no session registered" below, which stays
                # a transient re-register signal so a daemon restart still self
                # heals. Keep in sync with mobe.mcp.api.SESSION_SUPERSEDED_CODE.
                raise DaemonRequestError(
                    ipc_errors.SESSION_SUPERSEDED,
                    # Never name the current owner's session_ref: it is the
                    # credential that authenticates that actor's sends.
                    f"actor {actor} is now owned by another interactive session",
                )
            relocated = next(
                (
                    item
                    for item in self._agent_session_domains.session.read_sessions()
                    if item.session_ref == session_ref
                ),
                None,
            )
            if relocated is not None:
                if not owner_only_relocation(actor, relocated.actor):
                    raise DaemonRequestError(
                        ipc_errors.SESSION_SUPERSEDED,
                        f"interactive session {session_ref} moved from actor {actor} "
                        f"to {relocated.actor}",
                    )
                # Same session, owner migration only: continue under the
                # canonical spelling the state now carries.
                return relocated.actor
            raise DaemonRequestError(
                ipc_errors.STALE_SESSION,
                f"interactive session {session_ref} no longer owns actor {actor}",
            )
        return actor

    def _fence_live_principal_session(
        self, actor: str, params: JsonObject
    ) -> str:
        """Authenticate a live message/PAC principal without renewing it.

        Managed workers expose their current session through the harness
        authority. Interactive carriers must still own the persisted session
        *and* have a live Agent binding; a registration row alone survives a
        released or dead carrier and is not an authentication credential.
        """

        session_ref = _required_string(params.get("sessionRef"), "sessionRef")
        canonical = self._fence_interactive_session(actor, params)
        if self._worker_session_ref(canonical) == session_ref:
            return canonical
        binding = self._agent_liveness.binding(canonical)
        if (
            binding is None
            or binding.runtime != RUNTIME_INTERACTIVE
            or binding.session_id != session_ref
            or self._agent_liveness.verdict(canonical) is not True
        ):
            raise DaemonRequestError(
                ipc_errors.STALE_SESSION,
                f"interactive session {session_ref} is not live for actor {canonical}",
            )
        return canonical

    def _interactive_actor_liveness(self, actor: str) -> bool | None:
        """Liveness verdict for an actor this daemon speaks for, or None.

        A7 convergence: this used to be one of three unrelated judgements and
        answered only for interactive-session actors. It now delegates to the
        single AgentLiveness model, which folds in the harness supervisor's
        real subprocess state as well. None still means "not this daemon's to
        judge" -- _LocalPresence then falls back to the raw zenoh token, which
        is the right answer for a genuinely remote peer whose own daemon owns
        that verdict.
        """

        return self._agent_liveness.verdict(actor)

    def _interactive_session_status_projection(
        self, session: Any, now: float
    ) -> JsonObject:
        runtime = self._agent_session_domains.session.read_runtime(session.actor)
        last_observed = None
        if (
            runtime is not None
            and runtime.current_epoch is not None
            and runtime.last_heartbeat_ms is not None
        ):
            last_observed = (
                session.session_ref,
                runtime.current_epoch,
                runtime.last_heartbeat_ms / 1000,
            )
        return _interactive_session_status(
            session,
            current_epoch=None if runtime is None else runtime.current_epoch,
            online=(self._presence.actor_online(session.actor) if self._presence else False),
            last_observed=last_observed,
            now=now,
        )

    def _registered_interactive_actors(self) -> frozenset[str]:
        """Actors with a persisted interactive session, for the liveness model."""

        return frozenset(
            session.actor
            for session in self._agent_session_domains.session.read_sessions()
        )

    def _channel_current_epoch(
        self, actor: str, session_ref: str
    ) -> str | None:
        runtime = self._agent_session_domains.session.read_runtime(actor)
        if runtime is None or runtime.session_ref != session_ref:
            return None
        return runtime.current_epoch
