"""Read one incarnation/member binding and pin it before any launch effects.

Local binding revisions are distinct from grant revisions. Cell intent includes
only the selected member's identity, harness and model, not unrelated members.

Decision record (credential-method retirement, coordinator ruling 2026-12-09):
a launch of a name with no agent record is refused with
MODEL_CONFIGURATION_INCOMPLETE (bind/binding-missing) and a nextSteps line
naming ``mobe agent create`` with ``--model``; nothing is created and nothing
launches.  Only ``agent.start`` creating its agent passes ``creating=True``,
because its inner ``agent.create`` binds the model before the launch.
jev (a stateless caller that picks its model per request) is exempt from
model admission, as adapter harnesses are: ``select`` returns no binding for
it, registered or not; its resume stays an INVALID_ARGUMENT parameter error
(coordinator ruling 2026-12-09; whether jev is retired is a product decision
outside this change).
"""

import shlex
from dataclasses import replace
from mobe.core.runtime.agent.interface import LogicalConfiguration, intent_digest as intent_digest

from mobe.error import codes
from mobe.kernel import DaemonRequestError


class ModelLaunchAdmissionError(DaemonRequestError):
    permanent_start_failure = True
    start_precondition_failure = True


def refuse(code, phase, reason, **extra):
    raise ModelLaunchAdmissionError(
        code, f"{code}: {phase}/{reason}", data={"phase": phase, "reason": reason, **extra}
    )


def refuse_missing(name, agent, member, binding):
    target = shlex.quote(name) + ("" if member == agent.uri else " --member " + shlex.quote(member))
    revision = 0 if binding is None else binding.binding_revision
    refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "binding-missing", nextSteps=[
        f"mobe agent model status {target}",
        f"mobe agent model configure {target} --model <model> --binding-revision {revision} "
        "--cell-revision <cell-revision> --operation-id <new-operation-id>",
    ])


def refuse_unregistered(spec):
    mode = "headless" if spec.headless else "interactive"
    refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "binding-missing", nextSteps=[
        f"mobe agent create --name {shlex.quote(spec.name)} --harness {shlex.quote(spec.harness)} "
        f"--mode {mode} --model <model>",
    ])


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


def connection_provider(configuration):
    if isinstance(configuration, LogicalConfiguration):
        return None
    from mobe.core.edge.adapters.harness.pi.bindings import connection_provider_id

    return connection_provider_id(
        configuration.connection_ref, configuration.config_revision
    )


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


def select(app, spec, *, allow_unpinned=False, creating=False):
    from mobe.core.app.composition.cells.reconcile import launch_member_name

    from mobe.core.runtime.harness import requires_model

    if not requires_model(spec.harness):
        if spec.model_binding is not None:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
        return None
    agent = app.agents.get(spec.name)
    if agent is None:
        if spec.model_binding is not None:
            refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
        if creating:
            return None
        refuse_unregistered(spec)
    member = launch_member_name(agent, spec)
    binding = status(app, agent, member).binding
    if binding is None and spec.model_binding is not None:
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
    if binding is None or not isinstance(binding.configuration, LogicalConfiguration):
        refuse_missing(spec.name, agent, member, binding)
    if spec.model_binding != snapshot(binding) and not (
        allow_unpinned and spec.model_binding is None
    ):
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "revision-mismatch")
    config = binding.configuration
    if config.harness == "agy":
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    if config.mode != ("headless" if spec.headless else "interactive"):
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "mode")
    if config.harness != spec.harness or spec.model_provider is not None:
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    if spec.model is not None and spec.model != config.model:
        refuse(codes.MODEL_RESUME_MISMATCH if spec.model_binding else codes.MODEL_COMBINATION_UNSUPPORTED,
               "admission", "model-mismatch")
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


def pin(app, spec, *, creating=False):
    binding = select(app, spec, allow_unpinned=True, creating=creating)
    if binding is None:
        return spec
    return replace(
        spec,
        model_binding=snapshot(binding),
        model=binding.configuration.model,
        model_provider=connection_provider(binding.configuration),
    )
