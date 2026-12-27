"""Public model operations select an owned incarnation before reading credentials.

Saving a Jev binding verifies the selected model with one gateway request. Runtime
authorization is rechecked by the common launch authority on every launch.
"""

from mobe.error import codes
from mobe.identity import AgentError, SecretResolutionError, resolve_agent_secrets
from mobe.kernel import DaemonRequestError, user_service_manager
from mobe.core.app.application.actors.cell_admin.service import _resolve_agent
from mobe.core.runtime.agent.desired_state.bindings.models import Configuration, ModelBindingError, text
from mobe.core.runtime.agent.model_routes.connection import select_secret
from mobe.core.edge.adapters.harness.pi.bindings.errors import PiModelBindingError
from mobe.core.edge.adapters.provider.provider_key_management.launch import launch_resolver
from ..admission import intent_digest, require_terminal_support
from .cell import refuse
from .coordinator import Coordinator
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


def launchable(harness, mode):
    return harness in ("pi", "claude", "codex") or (harness, mode) == ("jev", "headless")


def gateway_binding(app, params, *, supports):
    """Open the S1 runtime for an owned incarnation using daemon-provided capabilities."""
    from mobe.core.runtime.agent.interface import LogicalConfiguration
    from mobe.core.runtime.agent.interface import Coordinator as RuntimeCoordinator, GatewayModels
    from .cell import CellIntent

    agent, member = target(app, params)
    gateway = GatewayModels(app.model_provider, supports)
    coordinator = RuntimeCoordinator(
        app, agent.agent_id, member, store=app.desired_state.model_binding_store,
        cell=CellIntent(app, agent, member), authorize=gateway.authorize,
        configuration_type=LogicalConfiguration,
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


def authorize(app, agent, config):
    try:
        secrets = resolve_agent_secrets(
            registry=app._agent_registry, mobe_home=app.mobe_home,
            agent_name=agent.actor,
            owner_secrets=launch_resolver(app, registry=app._agent_registry),
        )
        select_secret(config, secrets)
    except PiModelBindingError as error:
        refuse(error.code, error.data["reason"], error.data["phase"])
    except SecretResolutionError as error:
        reason = "revoked" if error.category in {"revoked", "grant-revoked"} else "unreadable"
        refuse(codes.MODEL_AUTH_UNAVAILABLE, reason, "authorize")


def configuration(raw, member):
    data = dict(raw)
    data["configRevision"] = integer(data["configRevision"])
    data["intentDigest"] = intent_digest(member, data["harness"], data["model"])
    config = Configuration.from_json(data)
    if config.auth_kind != "connection" or config.harness != "pi":
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "runtime-option", "admission")
    if config.mode != "headless":
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "mode", "admission")
    return config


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
    from mobe.core.runtime.agent.interface import LogicalConfiguration

    if method == "configure":
        require_terminal_support(params.get("configuration", {}).get("mode"))
    try:
        agent, member = target(app, params)
        coordinator = Coordinator(app, agent, member, authorize=lambda c: authorize(app, agent, c))
        operation_id = params.get("operationId")
        if operation_id is not None:
            text(operation_id)
        selection = params.get("configuration", {})
        logical = method == "configure" and "authKind" not in selection
        if method in ("status", "cancel"):
            state = coordinator.read_status()
            logical = (state.binding is not None and isinstance(state.binding.configuration, LogicalConfiguration)
                       or any(isinstance(op.candidate, LogicalConfiguration) for op in state.operations))
        if logical:
            coordinator, _ = gateway_binding(app, params, supports=launchable)
        if method == "status":
            return report(coordinator, operation_id)
        expected = integer(params["expectedBindingRevision"])
        if method == "cancel":
            result = coordinator.cancel(operation_id, expected)
        elif logical:
            result = coordinator.configure_selection(
                operation_id, expected, integer(params["expectedCellRevision"]), selection,
                operation_limit=operation_limit(app.mobe_home),
            )
        else:
            config = configuration(params["configuration"], member)
            result = coordinator.configure(
                operation_id, expected, integer(params["expectedCellRevision"]), config,
                operation_limit=operation_limit(app.mobe_home),
            )
        return report(coordinator, result=result)
    except ModelBindingError as error:
        refuse(error.code, error.reason, error.phase)
    except AgentError:
        raise DaemonRequestError(codes.INVALID_ARGUMENT, "Invalid local agent reference.") from None
