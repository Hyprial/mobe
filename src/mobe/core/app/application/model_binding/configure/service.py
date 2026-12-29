"""Public model operations select an owned incarnation.

Saving a Jev binding verifies the selected model with one gateway request. Runtime
authorization is rechecked by the common launch authority on every launch.
"""

from mobe.error import codes
from mobe.identity import AgentError
from mobe.kernel import DaemonRequestError, user_service_manager
from mobe.core.app.application.actors.cell_admin.service import _resolve_agent
from mobe.core.runtime.agent.desired_state.bindings.models import ModelBindingError, text
from ..admission import intent_digest
from .cell import refuse
from .choice import end_before_saving
from .settings import operation_limit


def integer(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        refuse(codes.MODEL_CONFIGURATION_INVALID, "invalid-connection", "validate")
    return value


def target(app, params):
    agent = _resolve_agent(app, params["name"])
    if agent.owner != app.owner:
        raise DaemonRequestError(codes.TARGET_NOT_AUTHORIZED,
                                 "Model configuration requires an owned local agent.")
    member = params.get("member", agent.uri)
    if member == agent.actor:
        member = agent.uri
    return agent, text(member)


def launchable(harness):
    return harness in ("pi", "claude", "codex", "jev")


def gateway_binding(app, params, *, supports):
    """Open the S1 runtime for an owned incarnation using daemon-provided capabilities."""
    from mobe.core.runtime.agent.interface import Coordinator, GatewayModels
    from .cell import CellIntent

    agent, member = target(app, params)
    gateway = GatewayModels(app.model_provider, supports)
    coordinator = Coordinator(
        app, agent.agent_id, member, store=app.desired_state.model_binding_store,
        cell=CellIntent(app, agent, member), authorize=gateway.authorize,
    )
    return coordinator, gateway


def require_models(app):
    """Refuse a start only the user can fix in Magpie.

    A stopped Magpie is left to the launch, which starts it, except where the
    system has no user service manager (Windows) and mobe cannot start it.
    """
    from mobe.core.runtime.agent.interface import GatewayModels

    supports = launchable
    gateway = GatewayModels(app.model_provider, supports)
    try:
        gateway.require_models("admission")
    except DaemonRequestError as error:
        if error.data["problem"] != "not-running" or user_service_manager() is None:
            raise



def operation_json(operation):
    if operation is None:
        return None
    plan = operation.coordination
    return {
        "operationId": operation.operation_id, "phase": operation.phase,
        "requestDigest": operation.request_digest,
        "expectedBindingRevision": operation.expected_revision,
        "resultBindingRevision": operation.result_revision,
        "coordinationPhase": plan.phase if plan else None,
        "expectedCellRevision": plan.expected_revision if plan else None,
        "observedCellRevision": plan.observed_revision if plan else None,
    }


def report(coordinator, operation_id=None, result=None):
    state = coordinator.status()
    binding = state.binding
    if result is None:
        if operation_id is not None:
            result = next((row for row in state.operations if row.operation_id == operation_id), None)
        else:
            result = state.pending or next((row for row in state.operations
                if binding is not None and row.operation_id == binding.operation_id), None)
    observation = {"cellId": coordinator.cell.cell_id, "revision": None, "intentMatches": None}
    try:
        cell, intent = coordinator.cell.read()
        observation["revision"] = cell.revision
        if binding is not None:
            config = binding.configuration
            observation["intentMatches"] = (
                intent == {"kind": config.harness, "model": config.model}
                and config.intent_digest == intent_digest(coordinator.member, config.harness, config.model)
            )
    except DaemonRequestError:
        pass
    return {
        "ok": True, "agentId": coordinator.agent_id, "member": coordinator.member,
        "binding": None if binding is None else {
            "bindingRef": binding.binding_ref, "bindingRevision": binding.binding_revision,
            "configuration": binding.configuration.to_json(),
        },
        "operation": operation_json(result), "cell": observation,
        "cleanupPending": state.cleanup is not None, "runtime": "not-verified",
    }


def handle(app, method, params):
    from mobe.core.app.composition.cells.reconcile import nudge_member_reconcile
    from mobe.core.app.terminals.members import announce_unread

    try:
        coordinator, _ = gateway_binding(app, params, supports=launchable)
        operation_id = params.get("operationId")
        if operation_id is not None:
            text(operation_id)
        if method == "status":
            return report(coordinator, operation_id)
        expected = integer(params["expectedBindingRevision"])
        if method == "cancel":
            result = coordinator.cancel(operation_id, expected)
        else:
            waited = end_before_saving(app, coordinator.cell.agent, coordinator)
            result = coordinator.configure_selection(
                operation_id, expected, integer(params["expectedCellRevision"]), params["configuration"],
                operation_limit=operation_limit(app.mobe_home),
            )
            if waited:
                announce_unread(app, waited)
        nudge_member_reconcile(app, coordinator.cell.agent.actor)
        return report(coordinator, result=result)
    except ModelBindingError as error:
        refuse(error.code, error.reason, error.phase)
    except AgentError:
        raise DaemonRequestError(codes.INVALID_ARGUMENT, "Invalid local agent reference.") from None
