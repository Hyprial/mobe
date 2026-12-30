"""Exact logical selections and revision-fenced launch preparation."""

from hashlib import sha256

from mobe.error import codes
from mobe.core.runtime.agent.desired_state.bindings.models import (
    LogicalConfiguration,
    canonical,
    record,
    text,
)
from mobe.core.runtime.ports import ChatCompletion
from mobe.core.runtime.ports import ModelProviderError, ModelProviderPort

from .coordinator import cell_fence, refuse


def intent_digest(member, harness, model):
    return sha256(
        canonical({"member": member, "harness": harness, "model": model}).encode()
    ).hexdigest()


def logical_configuration(member, selection):
    raw = record(selection, ("model", "harness"))
    model, harness = text(raw["model"]), text(raw["harness"])
    return LogicalConfiguration.from_json(
        {
            **raw,
            "schemaVersion": 2,
            "intentDigest": intent_digest(text(member), harness, model),
        }
    )


def inspect_directory(list_models, selections):
    problem = None
    try:
        models = frozenset(list_models())
        if not models:
            problem = "no-models"
    except (ModelProviderError, OSError) as error:
        models, problem = None, getattr(error, "problem", "unknown")
    members = []
    for agent_id, member, model in selections:
        if model is None:
            reason = "unbound"
        elif models is None:
            reason = "catalog-unavailable"
        elif model in models:
            reason = "available"
        else:
            reason = "model-not-found"
        members.append({"agentId": agent_id, "member": member, "reason": reason})
    return {"catalog": "unavailable" if models is None else "available", "members": members,
            **({"problem": problem} if problem else {})}


class GatewayModels:
    def __init__(self, gateway: ModelProviderPort, supports):
        self.gateway = gateway
        self.supports = supports

    def check_harness(self, config):
        if config.harness == "agy":
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "runtime-option", "admission", message=(
                   "agy runs with its own sign-in only, so Magpie models are not available for it. "
                   "Remove the model binding of this Agent, or choose another program."))
        if not self.supports(config.harness):
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "runtime-option", "admission")

    def require_models(self, phase):
        """List the models, or refuse with the first problem the user has to fix in Magpie."""
        try:
            models = self.gateway.list_models()
        except ModelProviderError as error:
            refuse(codes.SERVICE_UNAVAILABLE, "gateway-unavailable", phase, guidance=error.guidance, problem=error.problem)
        if not models:
            refuse(codes.TARGET_NOT_FOUND, "model-not-found", phase, problem="no-models")
        return models

    def authorize(self, config):
        self.check_harness(config)
        if config.harness != "jev":
            if config.model not in self.require_models("validate"):
                refuse(codes.TARGET_NOT_FOUND, "model-not-found", "validate")
            return
        try:
            self.gateway.probe_decision_model(config.model)
        except ModelProviderError as error:
            if error.reason == "invalid_decision_model":
                refuse(codes.MODEL_CONFIGURATION_INVALID, "invalid-selection", "validate")
            if error.gateway_status is not None:
                refuse(codes.SERVICE_UNAVAILABLE, "gateway-refused", "validate", gateway_status=error.gateway_status)
            refuse(codes.SERVICE_UNAVAILABLE, "gateway-unavailable", "validate", guidance=error.guidance)

    def _selection(self, coordinator, binding_ref, binding_revision):
        with cell_fence(coordinator.scope, coordinator.cell.cell_id):
            state = coordinator.active_status()
            if state.pending is not None:
                refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "operation-in-progress")
            binding = state.binding
            if (
                binding is None
                or binding.binding_ref != binding_ref
                or binding.binding_revision != binding_revision
            ):
                refuse(codes.MODEL_CONFIGURATION_CONFLICT, "revision-mismatch")
            config = binding.configuration
            _, intent = coordinator.cell.read()
            if intent != {
                "kind": config.harness,
                "model": config.model,
            } or config.intent_digest != intent_digest(
                coordinator.member,
                config.harness,
                config.model,
            ):
                refuse(codes.MODEL_CONFIGURATION_CONFLICT, "cell-intent-mismatch")
            return config

    def complete_chat(self, coordinator, messages, *, temperature) -> ChatCompletion | None:
        state = coordinator.active_status()
        if state.pending is not None:
            refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "operation-in-progress")
        binding = state.binding
        if binding is None:
            return None
        revision = binding.binding_ref, binding.binding_revision
        config = self._selection(coordinator, *revision)
        self.check_harness(config)
        answer = self.gateway.complete_chat(config.model, messages, temperature=temperature)
        self._selection(coordinator, *revision)
        return answer

    def prepare_launch(
        self, coordinator, binding_ref, binding_revision, *, resume_model=None
    ):
        config = self._selection(coordinator, binding_ref, binding_revision)
        self.check_harness(config)
        if resume_model is not None and resume_model != config.model:
            refuse(codes.MODEL_RESUME_MISMATCH, "model-changed", "resume")
        try:
            prepare = self.gateway.prepare_decision_model if config.harness == "jev" else self.gateway.prepare_model
            execution = prepare(config.model)
        except ModelProviderError as error:
            if error.reason == "model_not_found":
                refuse(codes.TARGET_NOT_FOUND, "model-not-found", "admission")
            if error.reason == "no_models":
                refuse(codes.TARGET_NOT_FOUND, "model-not-found", "admission", problem="no-models")
            refuse(codes.SERVICE_UNAVAILABLE, "gateway-unavailable", "admission", guidance=error.guidance,
                   problem=None if config.harness == "jev" else error.problem)
        if execution.model_id != config.model:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "model-mismatch", "admission")
        self._selection(coordinator, binding_ref, binding_revision)
        return execution
