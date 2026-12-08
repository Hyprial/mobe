"""Interactive carrier current-run refresh (WP5-A §4).

The legacy boundary reports ``session.turn.started`` and
``session.turn.ended`` were removed with the legacy interactive mode (S9):
members report turn boundaries through ``agent.member.turn.*``.  What stays
here is the current-run refresh a persisted interactive session can still
send (``session.turn.refresh``), fenced by the actor/session pair and the
channel lease, and the projection of those sessions' run facts.  Refreshes
validate producer sequence and the confirmed daemon epoch.  Observation
history belongs to a separate daemon-epoch store; resetting receipts cannot
erase it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from mobe.core.domain.cells.observability.model import RunFacts
from mobe.core.domain.cells.observability.projection import RunLedger
from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors

from mobe.core.app.application.actors.sessions.coverage import (
    whole_session_scope,
)
from mobe.core.edge.api.ipc.params import JsonObject, _required_string

__all__ = ["CarrierTurnLedger", "_SessionTurnsMixin"]

#: Explicit wire version of the current-run refresh payload.
_TURN_REFRESH_SCHEMA_VERSION = 1
#: Simultaneous open runs one refresh may report; over that is malformed.
_TURN_REFRESH_MAX_RUNS = 64
_TURN_RUN_PHASES = frozenset({"prepared", "executing"})
_TURN_CAPABILITIES = (
    "wholeSessionTurns",
    "preparation",
    "permissionWait",
    "producerActivity",
)
#: Bound on a producer-reported elapsed time (7 days) against overflow/typos.
_TURN_REFRESH_MAX_ELAPSED_MS = 7 * 24 * 60 * 60 * 1000


@dataclass
class CarrierTurnLedger:
    """Per-session turn state with a borrowed reference to the observation owner.

    ``turn_coverage`` is the producer's declared observation scope.  The
    declaration rode on the removed ``session.refresh``, so it stays None and
    the legacy source rule applies.
    """

    observation: RunLedger
    turn_coverage: str | None = None


class _SessionTurnsMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _require_current_interactive_session(
        self, actor: str, session_ref: str
    ) -> Any:
        session = next(
            (
                item
                for item in self._agent_session_domains.session.read_sessions()
                if item.actor == actor and item.session_ref == session_ref
            ),
            None,
        )
        if session is None:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "turn reports require the actor's current interactive session",
            )
        return session

    def _ipc_session_turn_refresh(self, params: JsonObject) -> Any:
        """Replace stale turn observation with the carrier's current run set.

        Observation only: no turn event is published, no inbox row is read,
        settled, acked or replied to, and no lease is renewed. It is fenced by
        the same actor/session pair as the boundary reports, plus the channel
        lease when the registration has one.
        """

        actor = self._fence_interactive_session(self._mcp_actor(params), params)
        session_ref = _required_string(params.get("sessionRef"), "sessionRef")
        version = params.get("schemaVersion")
        if isinstance(version, bool) or version != _TURN_REFRESH_SCHEMA_VERSION:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"schemaVersion must be {_TURN_REFRESH_SCHEMA_VERSION}",
            )
        producer_epoch = _required_string(params.get("producerEpoch"), "producerEpoch")
        if len(producer_epoch) > 128:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "producerEpoch must be at most 128 characters",
            )
        seq = params.get("seq")
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "seq must be a non-negative integer",
            )
        runs = self._validated_refresh_runs(params.get("openRuns"))
        capabilities = self._validated_refresh_capabilities(params.get("capabilities"))
        session = self._require_current_interactive_session(actor, session_ref)
        if getattr(session, "channel_lease_backed", False):
            from mobe.core.app.application.actors.sessions.registry import (
                _verify_channel_lease,
            )

            persisted = next(
                (
                    item
                    for item in self.desired_state.load().interactive_sessions
                    if item.actor == actor and item.session_ref == session_ref
                ),
                None,
            )
            if persisted is None or persisted.channel_lease_digest is None:
                raise DaemonRequestError(
                    ipc_errors.CHANNEL_LIVENESS_UNAVAILABLE,
                    "channel registration has no operational liveness lease",
                )
            _verify_channel_lease(persisted, params.get("channelLeaseToken"))
        at_ms = self._clock_ms()
        runtime = self._agent_session_domains.session.read_runtime(actor)
        gap_revision = runtime.observation_gap_revision if runtime else None
        if (params.get("daemonEpoch") != self.epoch
                or runtime is None or runtime.current_epoch != self.epoch):
            applied, resync_cleared, rejection_reason = False, False, "stale_daemon_epoch"
        else:
            applied, resync_cleared, rejection_reason = self._record_carrier_turn_refresh(
                actor,
                session_ref,
                producer_epoch=producer_epoch,
                seq=seq,
                runs=runs,
                capabilities=capabilities,
                at_ms=at_ms,
            )
        gap_cleared = bool(
            applied
            and self._agent_session_domains.session.acknowledge_observation_gap(
                actor, session_ref, gap_revision=gap_revision
            )
        )
        return {
            "ok": True,
            "schemaVersion": _TURN_REFRESH_SCHEMA_VERSION,
            "refreshedAtMs": at_ms,
            "applied": applied,
            "resyncCleared": resync_cleared,
            "observationGapCleared": gap_cleared,
            "rejectionReason": rejection_reason,
        }

    def _validated_refresh_runs(self, value: object) -> list[tuple[str, str, int | None]]:
        if not isinstance(value, list) or len(value) > _TURN_REFRESH_MAX_RUNS:
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                f"openRuns must be an array of at most {_TURN_REFRESH_MAX_RUNS} runs",
            )
        runs = []
        for row in value:
            if not isinstance(row, dict):
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT, "openRuns entries must be objects"
                )
            report_id = row.get("reportId")
            if (
                not isinstance(report_id, str)
                or not report_id
                or len(report_id) > 128
            ):
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "openRuns reportId must be 1-128 characters",
                )
            phase = row.get("phase")
            if phase not in _TURN_RUN_PHASES:
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "openRuns phase must be prepared or executing",
                )
            elapsed_ms = row.get("elapsedMs")
            if elapsed_ms is not None and (
                isinstance(elapsed_ms, bool)
                or not isinstance(elapsed_ms, int)
                or not 0 <= elapsed_ms <= _TURN_REFRESH_MAX_ELAPSED_MS
            ):
                raise DaemonRequestError(
                    ipc_errors.INVALID_ARGUMENT,
                    "openRuns elapsedMs must be a bounded non-negative integer",
                )
            runs.append((report_id, phase, elapsed_ms))
        return runs

    def _validated_refresh_capabilities(self, value: object) -> dict[str, bool]:
        if not isinstance(value, dict) or set(value) != set(_TURN_CAPABILITIES):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT,
                "capabilities must declare exactly " + ", ".join(_TURN_CAPABILITIES),
            )
        if any(not isinstance(flag, bool) for flag in value.values()):
            raise DaemonRequestError(
                ipc_errors.INVALID_ARGUMENT, "capabilities values must be booleans"
            )
        return {key: bool(value[key]) for key in _TURN_CAPABILITIES}

    def _carrier_turn_ledger(
        self, actor: str, session_ref: str
    ) -> CarrierTurnLedger:
        key = (actor, session_ref)
        observation = self._carrier_run_ledgers.setdefault(actor, RunLedger())
        ledger = self._carrier_turn_ledgers.get(key)
        if ledger is None:
            ledger = CarrierTurnLedger(observation=observation)
            self._carrier_turn_ledgers[key] = ledger
        return ledger

    def _cell_binding_fence(self, actor, session_ref):
        domains = getattr(self, "_agent_session_domains", None)
        if domains is None:
            return None
        agent = domains.agent.read_agent(actor)
        binding = domains.agent.read_binding(actor)
        if (agent is None or binding is None or binding.runtime != "interactive"
                or binding.session_id != session_ref):
            return None
        return (actor, agent.entity_token, binding.revision, session_ref)

    def _advance_carrier_observation(self, observation, actor, fence):
        """Advance the captured identity-owned mount under the receipt lock."""

        if observation.epoch != fence:
            observation.advance_mount(fence)
            self._log(
                "info", "daemon", "observation.mount.advanced",
                actor=actor, bindingRevision=fence[2], daemonEpoch=self.epoch,
            )

    def _record_carrier_turn_refresh(
        self,
        actor: str,
        session_ref: str,
        *,
        producer_epoch: str,
        seq: int,
        runs: list[tuple[str, str, int | None]],
        capabilities: dict[str, bool],
        at_ms: int,
    ) -> tuple[bool, bool, str | None]:
        """Return admission, resync and rejection under the turn ledger lock.

        Only a newer admitted statement can acknowledge a contact gap.
        A valid mount alone does not make a duplicate sequence current.
        """

        with self._interactive_turn_stats_lock:
            fence = self._cell_binding_fence(actor, session_ref)
            if fence is None:
                return False, False, "mount_unavailable"
            ledger = self._carrier_turn_ledger(actor, session_ref)
            self._advance_carrier_observation(ledger.observation, actor, fence)
            applied, resync_cleared = ledger.observation.refresh(
                fence,
                producer_epoch=producer_epoch,
                seq=seq,
                runs=runs,
                capabilities=capabilities,
                at_ms=at_ms,
                monotonic_ms=time.monotonic_ns() // 1_000_000,
            )
            return applied, resync_cleared, ledger.observation.refresh_rejection_reason

    def _cell_interactive_facts(self, *, sessions=None):
        domains = self._agent_session_domains
        rows = {}
        sessions = domains.session.read_sessions() if sessions is None else sessions
        with self._interactive_turn_stats_lock:
            for session in sessions:
                fence = self._cell_binding_fence(session.actor, session.session_ref)
                if fence is None:
                    continue
                observation = self._carrier_run_ledgers.get(session.actor)
                facts = observation.snapshot(fence) if observation else RunFacts(source_epoch=str(fence))
                runtime = domains.session.read_runtime(session.actor)
                process = domains.session.process_observations.read(session)
                capabilities = (
                    observation.capabilities
                    if observation and observation.epoch == fence else None
                ) or {}
                ledger = self._carrier_turn_ledgers.get(
                    (session.actor, session.session_ref)
                )
                declared = ledger.turn_coverage if ledger is not None else None
                if capabilities:
                    whole = capabilities.get("wholeSessionTurns") is True
                else:
                    whole = whole_session_scope(declared, source=session.source)
                current = bool(runtime and runtime.alive and runtime.current_epoch is not None)
                rows[fence] = replace(
                    facts,
                    contact_current=current,
                    known=facts.known and not bool(runtime and runtime.observation_gap),
                    resync_required=facts.resync_required or bool(runtime and runtime.observation_gap),
                    scope="whole-session" if whole else "carrier-deliveries",
                    permission_supported=capabilities.get("permissionWait") is True,
                    activity_supported=capabilities.get("producerActivity") is True,
                    process_exit_supported=process.supported,
                    exit_verified=process.exit_verified,
                )
        return rows

    def _clock_ms(self) -> int:
        hooks = self._daemon_hooks
        if hooks is not None:
            return int(hooks.clock_ms())
        return int(time.time() * 1000)
