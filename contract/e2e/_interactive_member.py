"""Check launch identity and live carrier observations on the daemon's agent rows."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any


class InvalidMemberStatusError(AssertionError):
    """Daemon status payload does not match the member observation contract."""


class CarrierEvidenceUnavailableError(RuntimeError):
    """Online interactive member lacks carrier/Channel confirmation evidence."""


def _parse_name_uri(target: str) -> tuple[str, str, str] | None:
    if not target.startswith("agent:") or target.count(":") != 3:
        return None
    _scheme, owner, machine, short = target.split(":", 3)
    if not owner or not machine or not short or short.startswith("a."):
        return None
    return owner, machine, short


def _target_matches_agent(row: Mapping[str, Any], target: str) -> bool:
    if row.get("uri") == target:
        return True
    if row.get("actor") == target:
        return True
    parsed = _parse_name_uri(target)
    if parsed is None:
        return False
    owner, machine, short = parsed
    return (
        row.get("owner") == owner
        and row.get("machine") == machine
        and row.get("actor") == short
    )


def _connector_running(
    status: Mapping[str, Any], name: str | None, harness: str | None
) -> bool | None:
    connectors = status.get("connectors")
    if connectors is None:
        return None
    if not isinstance(connectors, list):
        raise InvalidMemberStatusError(f"ps connectors is invalid: {status}")
    if not name:
        return None
    matches = [
        item
        for item in connectors
        if isinstance(item, Mapping)
        and item.get("name") == name
        and (harness is None or item.get("runtime") == harness)
    ]
    if not matches:
        return None
    return any(item.get("running") is True for item in matches)


def observe_interactive_member(
    status: Mapping[str, Any],
    target: str,
    *,
    harness: str | None = None,
) -> dict[str, Any] | None:
    """Project real interactive member state from a daemon ``ps`` snapshot."""

    if not isinstance(status, Mapping):
        raise InvalidMemberStatusError(f"daemon status is not an object: {status!r}")
    agents = status.get("agents")
    if not isinstance(agents, list):
        raise InvalidMemberStatusError(f"ps agents is invalid: {status}")
    matches = [
        row
        for row in agents
        if isinstance(row, Mapping) and _target_matches_agent(row, target)
    ]
    if not matches:
        return None
    if len(matches) > 1:
        raise InvalidMemberStatusError(
            f"ambiguous agent rows matching {target!r}: {matches}"
        )
    row = matches[0]
    uri = row.get("uri")
    name = row.get("actor")
    actor = uri
    if not isinstance(actor, str) or not actor.startswith("agent:"):
        raise InvalidMemberStatusError(f"agent row omitted identity: {row}")
    agent_status = row.get("status")
    row_harness = row.get("harness")
    row_runtime = row.get("runtime")
    raw_session = row.get("sessionId")
    session_ref = raw_session if isinstance(raw_session, str) and raw_session else None
    connector_harness = harness or (row_harness if isinstance(row_harness, str) else None)
    connector_running = _connector_running(
        status,
        name if isinstance(name, str) else None,
        connector_harness,
    )
    online = agent_status == "online" and connector_running is not False
    harness_matches = harness is None or row_harness == harness
    interactive_active = (
        online
        and row_runtime == "interactive"
        and harness_matches
        and session_ref is not None
    )
    run_state = row.get("runState")
    coverage = run_state.get("coverage") if isinstance(run_state, Mapping) else None
    turn_boundaries = (
        coverage.get("turnBoundaries") if isinstance(coverage, Mapping) else None
    )
    carrier_evidence_available = isinstance(turn_boundaries, bool)
    observation_health = (
        run_state.get("observationHealth") if isinstance(run_state, Mapping) else None
    )
    state_value = run_state.get("state") if isinstance(run_state, Mapping) else None
    carrier_confirmed = (
        interactive_active
        and carrier_evidence_available
        and turn_boundaries is True
        and (
            (observation_health == "current" and state_value in {"idle", "in-turn", "blocked", "suspected-stuck"})
            or (observation_health == "partial" and run_state.get("reason") == "partial-turn-coverage")
        )
    )
    return {
        "actor": actor,
        "name": name if isinstance(name, str) else None,
        "status": agent_status,
        "online": online,
        "harness": row_harness,
        "runtime": row_runtime,
        "sessionRef": session_ref,
        "connectorRunning": connector_running,
        "interactiveActive": interactive_active,
        "carrierEvidenceAvailable": carrier_evidence_available,
        "carrierConfirmed": carrier_confirmed,
        "runState": dict(run_state) if isinstance(run_state, Mapping) else None,
    }


def require_confirmed_interactive_member(
    observation: Mapping[str, Any] | None,
    *,
    harness: str | None = None,
    previous_session_ref: str | None = None,
) -> dict[str, Any] | None:
    """Return *observation* once a fresh interactive member has confirmed its carrier.

    Raises :class:`CarrierEvidenceUnavailableError` when an online interactive
    member has a fresh launch session but the daemon status omits
    ``runState.coverage.turnBoundaries``, ensuring callers fail closed instead
    of accepting a weaker liveness-only pass.
    """

    if observation is None:
        return None
    if observation.get("interactiveActive") is not True:
        return None
    if harness is not None and observation.get("harness") != harness:
        return None
    session_ref = observation.get("sessionRef")
    if not isinstance(session_ref, str) or not session_ref:
        return None
    if previous_session_ref is not None and session_ref == previous_session_ref:
        return None
    if observation.get("carrierEvidenceAvailable") is not True:
        raise CarrierEvidenceUnavailableError(
            f"interactive member {observation.get('actor')} is online "
            f"(harness={observation.get('harness')}, sessionRef={session_ref}) "
            "without runState.coverage.turnBoundaries carrier confirmation evidence"
        )
    if observation.get("carrierConfirmed") is not True:
        return None
    return dict(observation)


def is_member_released(observation: Mapping[str, Any] | None) -> bool:
    """Return True once the interactive member is no longer live or bound."""

    if observation is None:
        return True
    if observation.get("connectorRunning") is True:
        return False
    return observation.get("status") == "offline"


def create_managed_sender(
    command: Callable[..., dict[str, Any]], name: str
) -> str:
    """Create a daemon-managed sender agent and return its canonical URI."""

    created = command("agent", "create", "--name", name, "--json")
    agent = created.get("agent") if isinstance(created, Mapping) else None
    uri = agent.get("uri") if isinstance(agent, Mapping) else None
    if (
        not isinstance(created, Mapping)
        or created.get("ok") is not True
        or not isinstance(uri, str)
        or not uri.startswith("agent:")
    ):
        raise AssertionError(f"daemon-managed sender {name!r} was not created: {created}")
    return uri


def member_diagnostic_snapshot(
    status: Mapping[str, Any], target: str, *, harness: str | None = None
) -> dict[str, Any]:
    """Bounded real member diagnostic view for failure notes."""

    try:
        observation = observe_interactive_member(status, target, harness=harness)
    except InvalidMemberStatusError as error:
        observation = {"invalid": str(error)}
    return {"memberObservation": observation}
