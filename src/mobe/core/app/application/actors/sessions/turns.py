"""Legacy ``session.turn.refresh``: fenced, validated, then refused.

Decision record (S9 layer F, 2026-12-09):
- The interactive_sessions table is deleted, so no persisted interactive
  session can be current: the refresh keeps its member-ref fence and argument
  validation and then answers the published INVALID_ARGUMENT refusal it gave
  every caller without a row.  Members refresh through
  ``agent.member.turn.refresh``; layer B retires this method.
- The per-session turn ledgers and the run-fact projection of persisted
  sessions are deleted with the table.
"""

from __future__ import annotations

from typing import Any

from mobe.kernel import DaemonRequestError, ipc_errors

from mobe.core.edge.api.ipc.params import JsonObject, _required_string

__all__ = ["_SessionTurnsMixin"]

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


class _SessionTurnsMixin:
    """Application cluster mixin; the state owner is DaemonApplication."""

    def _ipc_session_turn_refresh(self, params: JsonObject) -> Any:
        """Fence and validate a legacy refresh, then refuse it.

        No interactive session row exists any more, so the refresh never has
        a current session to observe.
        """

        self._fence_interactive_session(self._mcp_actor(params), params)
        _required_string(params.get("sessionRef"), "sessionRef")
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
        self._validated_refresh_runs(params.get("openRuns"))
        self._validated_refresh_capabilities(params.get("capabilities"))
        raise DaemonRequestError(
            ipc_errors.INVALID_ARGUMENT,
            "turn reports require the actor's current interactive session",
        )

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
