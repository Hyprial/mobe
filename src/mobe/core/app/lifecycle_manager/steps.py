"""Lifecycle step planners and the operation/spec payload parsers."""

from __future__ import annotations

import json
from dataclasses import asdict
from mobe.kernel import WORKER_HARNESS, HarnessLaunchSpec
from mobe.identity import (
    AgentMutationCompleted,
    BindAgentCommand,
    CreateAgentCommand,
    DestroyAgentCommand,
    ReleaseAgentCommand,
)
from mobe.core.app.correlation.correlation  import (
    CorrelatedEvent,
)
from mobe.core.runtime.harness.runtime.ports  import (
    EnsureHarnessCommand,
    HarnessLaunchProjection,
    HarnessMutationCompleted,
    RemoveHarnessCommand,
)
from mobe.kernel  import (
    MutationProvenance,
)
from mobe.kernel import LifecycleMutationCompleted
from mobe.core.edge.adapters.transport.network.route_ports  import (
    DropRouteCommand,
    EnsureRouteCommand,
    RouteSpec,
)

from mobe.core.domain.cells.interface import (
    CELL_MEMBER_EFFECT_NAMES as CELL_MEMBER_EFFECT_NAMES,
    CELL_MEMBER_ENSURE as CELL_MEMBER_ENSURE,
    CELL_MEMBER_POLICY_APPLY as CELL_MEMBER_POLICY_APPLY,
    CELL_MEMBER_STOP as CELL_MEMBER_STOP,
)

from .vocabulary import (
    LifecycleKind,
    LifecycleOperation,
    LifecycleSpec,
    LifecycleStepFailed,
    _Step,
)

CELL_MEMBER_EFFECT_PREFIX = "cell-reconcile:"


class LegacyLifecycleOperationError(ValueError):
    """Raised when a persisted lifecycle operation cannot be decoded fail-closed."""


def is_cell_member_effect(effect_name: str) -> bool:
    """Whether *effect_name* is one of the I6 cell member reconcile effects."""

    return effect_name in CELL_MEMBER_EFFECT_NAMES


def is_cell_member_effect_operation(operation_id: str) -> bool:
    """Whether a journal row is a cell member reconcile effect, not a lifecycle saga."""

    return operation_id.startswith(CELL_MEMBER_EFFECT_PREFIX)


def cell_member_effect_operation_id(
    cell_id: str,
    epoch: str,
    revision: int,
    member: str,
    effect_name: str | None = None,
) -> str:
    """Stable fenced journal operation id for one cell member reconcile step."""

    base = f"{CELL_MEMBER_EFFECT_PREFIX}{cell_id}:{epoch}:{revision}:{member}"
    if effect_name is None:
        return base
    return f"{base}:{effect_name}"


def _create_steps(spec: LifecycleSpec, prefix: str = "") -> tuple[_Step, ...]:
    steps = [
        _Step(f"{prefix}agent.create", "agent", spec, "create", "destroy"),
        _Step(
            f"{prefix}route.persona.ensure",
            "route",
            spec,
            "ensure",
            "drop",
            f"persona:{spec.actor}",
        ),
        _Step(f"{prefix}agent.bind", "agent", spec, "bind", "release"),
        _Step(f"{prefix}harness.ensure", "harness", spec, "ensure", "remove"),
    ]
    steps.append(
        _Step(
            f"{prefix}route.managed.ensure",
            "route",
            spec,
            "ensure",
            "drop",
            f"managed:{spec.actor}",
        )
    )
    return tuple(steps)


def _remove_steps(
    spec: LifecycleSpec, prefix: str = "", cleanup_reason: str | None = None
) -> tuple[_Step, ...]:
    return tuple(
        _Step(
            f"{prefix}{step.name.split('.', 1)[1]}.{step.inverse}",
            step.domain,
            spec,
            step.inverse,
            step.forward,
            step.route_owner,
            cleanup_reason,
        )
        for step in reversed(_create_steps(spec))
    )


def _deactivate_steps(
    spec: LifecycleSpec, prefix: str = ""
) -> tuple[_Step, ...]:
    """Reverse runtime effects but retain the Agent identity and its pins."""

    steps = list(reversed(_create_steps(spec)))
    return tuple(
        _Step(
            f"{prefix}{step.name.split('.', 1)[1]}.{step.inverse}",
            step.domain,
            spec,
            step.inverse,
            step.forward,
            step.route_owner,
        )
        for step in steps
        if step.name
        not in {f"{prefix}agent.create", f"{prefix}route.persona.ensure"}
    )


def _resume_steps(spec: LifecycleSpec) -> tuple[_Step, ...]:
    """Forward mirror of deactivate: the entity and persona route survive."""
    return tuple(step for step in _create_steps(spec)
                 if step.name not in {"agent.create", "route.persona.ensure"})


def _plan(operation: LifecycleOperation) -> tuple[_Step, ...]:
    if operation.kind is LifecycleKind.CREATE:
        return _create_steps(operation.target)
    if operation.kind is LifecycleKind.RESUME:
        return _resume_steps(operation.target)
    if operation.kind is LifecycleKind.DEACTIVATE:
        steps = _deactivate_steps(operation.target)
        if not operation.target.deactivate_fences:
            return steps
        by_domain = {step.domain: step for step in steps}
        fences = operation.target.deactivate_fences
        if fences[0][0] != "harness":
            raise ValueError("fenced deactivation must start with harness removal")
        return tuple(by_domain[domain] for domain, _ in fences)
    if operation.kind is LifecycleKind.REMOVE:
        return _remove_steps(operation.target, cleanup_reason=operation.cleanup_reason)
    if operation.source is None:
        raise ValueError("transfer requires a source spec")
    return (
        *_remove_steps(operation.source, "source.", operation.cleanup_reason),
        *_create_steps(operation.target, "target."),
    )


def _command(
    step: _Step,
    direction: str,
    *,
    correlation: str,
    attempt_token: str,
    generation: int,
    version: int,
) -> object:
    operation = step.forward if direction == "forward" else step.inverse
    spec = step.spec
    if step.domain == "agent":
        if operation == "create":
            return CreateAgentCommand(
                correlation, spec.agent_name, reuse_existing=True,
                launch_harness=spec.harness.harness,
            )
        if operation == "destroy":
            return DestroyAgentCommand(
                correlation, spec.agent_name,
                cleanup_reason=step.cleanup_reason if direction == "forward" else "landing-rolled-back",
            )
        if operation == "bind":
            runtime = "headless" if spec.harness.headless else "interactive"
            return BindAgentCommand(
                correlation,
                spec.actor,
                spec.harness.harness,
                runtime,
                spec.harness.session_ref,
            )
        return ReleaseAgentCommand(correlation, spec.actor)
    if step.domain == "harness":
        if operation == "ensure":
            return EnsureHarnessCommand(correlation, spec.harness, spec.retained_stopped, spec.defer_handover)
        rollback = direction == "compensation" and step.name == "harness.ensure" and spec.harness.harness == "external"
        return RemoveHarnessCommand(
            correlation,
            spec.harness.harness,
            spec.harness.name,
            interruption_reason=spec.interruption_reason,
            member=spec.harness.member,
            keep_intent=spec.keep_intent,
            restore_stopped=spec.connector_stop() if rollback else spec.retained_stopped,
            expected_launch_attempt=spec.expected_launch_attempt,
            retire_observed_harness=spec.retire_observed_harness,
        )
    if operation == "ensure":
        return EnsureRouteCommand(
            correlation,
            attempt_token,
            generation,
            version,
            spec.route,
            step.route_owner,
        )
    return DropRouteCommand(
        correlation,
        attempt_token,
        generation,
        version,
        spec.route.route_id,
        step.route_owner,
    )


def _completion_provenance(domain: str, event: CorrelatedEvent) -> MutationProvenance:
    expected: dict[str, type[object]] = {
        "agent": AgentMutationCompleted,
        "harness": HarnessMutationCompleted,
    }
    if domain == "route":
        # Route failures were handled above; successful route events are the
        # remaining half of the closed union.
        if not hasattr(event, "attempt_token"):
            raise LifecycleStepFailed("route returned an invalid completion")
        provenance = getattr(event, "provenance", None)
        if not isinstance(provenance, MutationProvenance):
            raise LifecycleStepFailed("route completion lacks provenance receipt")
        if bool(getattr(event, "changed", False)) != provenance.changed:
            raise LifecycleStepFailed("route completion/provenance changed mismatch")
        return provenance
    if not isinstance(event, LifecycleMutationCompleted):
        raise LifecycleStepFailed(
            f"{domain} completion lacks atomic provenance receipt"
        )
    if event.domain != domain or not isinstance(event.payload, expected[domain]):
        raise LifecycleStepFailed(
            f"{domain} returned unexpected completion {type(event).__name__}"
        )
    payload_changed = getattr(event.payload, "changed", None)
    if (
        isinstance(payload_changed, bool)
        and payload_changed != event.provenance.changed
    ):
        raise LifecycleStepFailed(f"{domain} completion/provenance changed mismatch")
    return event.provenance


def _spec_payload(spec: LifecycleSpec) -> dict[str, object]:
    harness = spec.harness.to_payload()
    return {
        "agentName": spec.agent_name,
        "actor": spec.actor,
        "harness": harness,
        "route": asdict(spec.route),
        "session": None,
        **({"expectedEntityToken": spec.expected_entity_token}
           if spec.expected_entity_token is not None else {}),
        **(
            {"interruptionReason": spec.interruption_reason}
            if spec.interruption_reason is not None
            else {}
        ),
        **({"keepIntent": True} if spec.keep_intent else {}),
        **({"retainedStopped": spec.retained_stopped.to_json()} if spec.retained_stopped is not None else {}),
        **({"deactivateFences": spec.deactivate_fences} if spec.deactivate_fences else {}),
        **({"retireObservedHarness": True} if spec.retire_observed_harness else {}),
        **({"deferHandover": True} if spec.defer_handover else {}),
        **({"expectedLaunchAttempt": spec.expected_launch_attempt} if spec.expected_launch_attempt is not None else {}),
    }


def _operation_json(operation: LifecycleOperation) -> str:
    return json.dumps(
        {
            "operationId": operation.operation_id,
            "kind": operation.kind.value,
            "target": _spec_payload(operation.target),
            **({"cleanupReason": operation.cleanup_reason} if operation.cleanup_reason else {}),
            **({"observedEntityToken": operation.observed_entity_token}
               if operation.observed_entity_token is not None else {}),
            "source": None
            if operation.source is None
            else _spec_payload(operation.source),
        },
        sort_keys=True,
        separators=(",", ":"),
    )


def _operation_from_json(payload: str) -> LifecycleOperation:
    try:
        raw = json.loads(payload)
        return LifecycleOperation(
            str(raw["operationId"]),
            LifecycleKind(str(raw["kind"])),
            _spec_from_payload(raw["target"]),
            None if raw["source"] is None else _spec_from_payload(raw["source"]),
            observed_entity_token=_optional_str(raw.get("observedEntityToken")),
            cleanup_reason=_optional_str(raw.get("cleanupReason")),
        )
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError) as error:
        raise LegacyLifecycleOperationError(
            f"unsupported legacy lifecycle operation: {error}"
        ) from error


def _spec_from_payload(raw: dict[str, object]) -> LifecycleSpec:
    """Parse a journal spec; a non-null ``session`` spec is a retired legacy shape.

    Journal rows keep the ``session`` key (always written as null) so older
    readers still parse new rows. A row that still names an interactive
    session spec is refused as legacy and failed closed, never rebound to the
    harness session reference (S9 layer F, 2026-12-09).  A row that names a
    run without a terminal is refused the same way, so it starts nothing.
    """
    harness = raw["harness"]
    route = raw["route"]
    if raw["session"] is not None:
        raise ValueError("unsupported session spec; interactive session rows have been retired")
    if not isinstance(harness, dict) or not isinstance(route, dict):
        raise ValueError("invalid lifecycle journal payload")
    if harness.get("executionRuntime") is not None:
        raise ValueError("unsupported executionRuntime; smolvm runtime has been retired")
    if harness.get("headless") is True and harness["provider"] != WORKER_HARNESS:
        raise ValueError("unsupported run without a terminal; it has been retired")
    return LifecycleSpec(
        agent_name=str(raw["agentName"]),
        actor=str(raw["actor"]),
        harness=HarnessLaunchProjection(
            harness=str(harness["provider"]),
            name=str(harness["name"]),
            args=tuple(str(item) for item in harness.get("args", [])),
            ownership=str(harness.get("ownership", "managed")),
            nickname=_optional_str(harness.get("nickname")),
            cwd=_optional_str(harness.get("cwd")),
            endpoint=_optional_str(harness.get("endpoint")),
            session_ref=_optional_str(harness.get("sessionRef")),
            command=tuple(str(item) for item in harness.get("command", [])),
            turn_timeout_seconds=_optional_float(harness.get("turnTimeoutSeconds")),
            idle_timeout_seconds=_optional_float(harness.get("idleTimeoutSeconds")),
            pinned_owner=_optional_str(harness.get("pinnedOwner")),
            model_provider=_optional_str(harness.get("modelProvider")),
            model=_optional_str(harness.get("model")),
            member=_optional_str(harness.get("member")),
            model_binding=harness.get("modelBinding"),
            connector_version=_optional_str(harness.get("connectorVersion")),
        ),
        route=RouteSpec(
            str(route["route_id"]),
            str(route["liveliness_key"]),
            str(route["inbox_key"]),
            bool(route.get("advertise", True)),
        ),
        interruption_reason=_optional_str(raw.get("interruptionReason")),
        expected_entity_token=raw.get("expectedEntityToken"),
        keep_intent=raw.get("keepIntent") is True,
        retained_stopped=(
            HarnessLaunchSpec.from_json(raw["retainedStopped"], "lifecycle.retainedStopped")
            if "retainedStopped" in raw else None
        ),
        deactivate_fences=tuple((name, token) for name, token in raw.get("deactivateFences", ())),
        retire_observed_harness=raw.get("retireObservedHarness") is True,
        defer_handover=raw.get("deferHandover") is True,
        expected_launch_attempt=_optional_str(raw.get("expectedLaunchAttempt")),
    )


def _optional_str(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_float(value: object) -> float | None:
    return None if value is None else float(value)
