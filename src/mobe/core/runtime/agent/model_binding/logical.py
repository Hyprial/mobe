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
    raw = record(selection, ("model", "harness", "mode"))
    model, harness = text(raw["model"]), text(raw["harness"])
    return LogicalConfiguration.from_json(
        {
            **raw,
            "schemaVersion": 2,
            "intentDigest": intent_digest(text(member), harness, model),
        }
    )


def inspect_directory(list_models, selections):
    try:
        models = frozenset(list_models())
    except (ModelProviderError, OSError):
        models = None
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
    return {"catalog": "unavailable" if models is None else "available", "members": members}


class GatewayModels:
    def __init__(self, gateway: ModelProviderPort, supports):
        self.gateway = gateway
        self.supports = supports

    def check_mode(self, config):
        if config.harness == "agy":
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "runtime-option", "admission", message=(
                   "agy runs with its own sign-in only, so Magpie models are not available for it. "
                   "Remove the model binding of this Agent, or choose another program."))
        if not self.supports(config.harness, config.mode):
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "mode", "admission")

    def authorize(self, config):
        self.check_mode(config)
        try:
            if config.harness == "jev":
                self.gateway.probe_decision_model(config.model)
                return
            available = self.gateway.list_models()
        except ModelProviderError as error:
            if error.reason == "invalid_decision_model":
                refuse(codes.MODEL_CONFIGURATION_INVALID, "invalid-selection", "validate")
            if error.gateway_status is not None:
                refuse(codes.SERVICE_UNAVAILABLE, "gateway-refused", "validate", gateway_status=error.gateway_status)
            refuse(codes.SERVICE_UNAVAILABLE, "gateway-unavailable", "validate")
        if config.model not in available:
            refuse(codes.TARGET_NOT_FOUND, "model-not-found", "validate")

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
            if not isinstance(config, LogicalConfiguration):
                refuse(codes.MODEL_CONFIGURATION_INVALID, "binding-format")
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
        self.check_mode(config)
        answer = self.gateway.complete_chat(config.model, messages, temperature=temperature)
        self._selection(coordinator, *revision)
        return answer

    def prepare_launch(
        self, coordinator, binding_ref, binding_revision, *, resume_model=None
    ):
        config = self._selection(coordinator, binding_ref, binding_revision)
        self.check_mode(config)
        if resume_model is not None and resume_model != config.model:
            refuse(codes.MODEL_RESUME_MISMATCH, "model-mismatch", "admission")
        try:
            prepare = self.gateway.prepare_decision_model if config.harness == "jev" else self.gateway.prepare_model
            execution = prepare(config.model)
        except ModelProviderError as error:
            if error.reason == "model_not_found":
                refuse(codes.TARGET_NOT_FOUND, "model-not-found", "admission")
            refuse(codes.SERVICE_UNAVAILABLE, "gateway-unavailable", "admission")
        if execution.model_id != config.model:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "model-mismatch", "admission")
        self._selection(coordinator, binding_ref, binding_revision)
        return execution
