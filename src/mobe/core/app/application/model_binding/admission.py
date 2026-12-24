"""Read one incarnation/member binding and pin it before any launch effects.

Local binding revisions are distinct from grant revisions. Cell intent includes
only the selected member's identity, harness and model, not unrelated members.
"""

from dataclasses import replace
from mobe.core.runtime.agent.interface import intent_digest as intent_digest

from mobe.error import codes
from mobe.kernel import DaemonRequestError


class ModelLaunchAdmissionError(DaemonRequestError):
    permanent_start_failure = True
    start_precondition_failure = True


def refuse(code, phase, reason, message=None):
    raise ModelLaunchAdmissionError(
        code, message or f"{code}: {phase}/{reason}", data={"phase": phase, "reason": reason}
    )


def status(app, agent, member):
    try:
        result = app.desired_state.model_binding_store.status(agent.agent_id, member)
    except Exception:
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "state-unreadable")
    if result.cleanup is not None:
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "destroy-cleanup-pending")
    if result.pending is not None:
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "operation-in-progress")
    return result


def snapshot(binding):
    return {
        "bindingRef": binding.binding_ref,
        "bindingRevision": binding.binding_revision,
    }


def validate_cell(app, agent, member, binding):
    from mobe.core.app.application.actors.cell_admin.service import (
        _require_agent_cell,
    )
    from mobe.core.domain.cells.structure import parse_structure

    try:
        cell = _require_agent_cell(getattr(app, "_cell_runtime", None), agent)
        structure = parse_structure(cell)
        selected = next(
            row
            for row in structure.members
            if row.name == member and row.role == "harness"
        )
        config = binding.configuration
        agrees = (
            not structure.problems
            and selected.kind == config.harness
            and selected.model == config.model
            and intent_digest(member, selected.kind, selected.model)
            == config.intent_digest
        )
    except Exception:
        agrees = False
    if not agrees:
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "cell-intent-mismatch")


def select(app, spec, *, allow_unpinned=False):
    from mobe.core.app.composition.cells.reconcile import launch_member_name

    agent = app.agents.get(spec.name)
    if agent is None:
        if spec.model_binding is not None:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
        return None
    member = launch_member_name(agent, spec)
    binding = status(app, agent, member).binding
    if binding is None:
        if spec.model_binding is not None:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
        return None
    if spec.model_binding != snapshot(binding) and not (
        allow_unpinned and spec.model_binding is None
    ):
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
    config = binding.configuration
    if config.harness == "agy":
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option",
               "agy runs with its own sign-in only, so Magpie models are not available for it. "
               "Remove the model binding of this Agent, or choose another program.")
    if config.harness != spec.harness or spec.model_provider is not None:
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    if spec.model is not None and spec.model != config.model:
        if spec.model_binding:
            refuse(codes.MODEL_RESUME_MISMATCH, "admission", "model-mismatch")
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "model-mismatch",
               f"This member's saved model is the Magpie model {config.model}; it cannot be started with "
               f"{spec.model}. To use the saved model, start it again without choosing a model. To start it with "
               f"{spec.model}, change the saved model first, then start it again.")
    validate_cell(app, agent, member, binding)
    return binding


def saved_session_model(rows, spec):
    if spec.session_ref is None:
        return None
    matches = [row for row in rows if row.name == spec.name and row.harness == spec.harness
               and (row.member or row.name) == (spec.member or spec.name) and row.session_ref == spec.session_ref]
    if (len(matches) != 1 or matches[0].model_binding is None or spec.model_binding is None
            or matches[0].model_binding['bindingRef'] != spec.model_binding['bindingRef'] or not matches[0].model):
        refuse(codes.MODEL_RESUME_MISMATCH, 'admission', 'model-mismatch')
    return matches[0].model


def pin(app, spec):
    binding = select(app, spec, allow_unpinned=True)
    if binding is None:
        return spec
    return replace(
        spec,
        model_binding=snapshot(binding),
        model=binding.configuration.model,
        model_provider=None,
    )
