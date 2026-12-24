"""Read one incarnation/member binding and pin it before any launch effects.

Local binding revisions are distinct from grant revisions. Cell intent includes
only the selected member's identity, harness and model, not unrelated members.

Terminal mode is refused where the platform has no terminal Agents (Windows,
#2772). ``select`` is the one check every start, resume, relaunch and automatic
restore passes; ``agent.start`` and ``agent.model.configure`` also ask first.
The refusal uses the declared ``admission/mode`` pair, so the GUI recognises it
by the first words of ``TERMINAL_UNSUPPORTED_TEXT``.
"""

from dataclasses import replace
from mobe.core.runtime.agent.interface import LogicalConfiguration, intent_digest as intent_digest

from mobe.error import codes
from mobe.kernel import DaemonRequestError, terminal_agents_supported

TERMINAL_UNSUPPORTED_TEXT = (
    "Windows does not support terminal Agents yet. Use background (headless) mode; "
    "if terminal mode is saved for this Agent, save it as headless first."
)


class ModelLaunchAdmissionError(DaemonRequestError):
    permanent_start_failure = True
    start_precondition_failure = True


def refuse(code, phase, reason):
    raise ModelLaunchAdmissionError(
        code, f"{code}: {phase}/{reason}", data={"phase": phase, "reason": reason}
    )


def require_terminal_support(mode):
    if mode == "interactive" and not terminal_agents_supported():
        raise ModelLaunchAdmissionError(
            codes.MODEL_COMBINATION_UNSUPPORTED, TERMINAL_UNSUPPORTED_TEXT,
            data={"phase": "admission", "reason": "mode"},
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


def select(app, spec, *, allow_unpinned=False):
    from mobe.core.app.composition.cells.reconcile import launch_member_name

    require_terminal_support("headless" if spec.headless else "interactive")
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
    if isinstance(config, LogicalConfiguration):
        if config.harness == "agy":
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
        require_terminal_support(config.mode)
        if config.mode != ("headless" if spec.headless else "interactive"):
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "mode")
        if config.harness != spec.harness or spec.model_provider is not None:
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
        if spec.model is not None and spec.model != config.model:
            refuse(codes.MODEL_RESUME_MISMATCH if spec.model_binding else codes.MODEL_COMBINATION_UNSUPPORTED,
                   "admission", "model-mismatch")
        validate_cell(app, agent, member, binding)
        return binding
    if not spec.headless and config.auth_kind == "connection":
        raise ModelLaunchAdmissionError(codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED,
                                        "Interactive launches require native authentication.")
    if (
        config.auth_kind != "connection"
        or config.harness != "pi"
        or spec.harness != "pi"
    ):
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    if config.mode != "headless" or not spec.headless:
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "mode")
    if spec.model not in (None, config.model) or spec.model_provider not in (
        None,
        connection_provider(config),
    ):
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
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
        model_provider=connection_provider(binding.configuration),
    )


def pinned_to_magpie(spec):
    """Whether ``pin`` gave *spec* a Magpie model; the older kinds of binding always name a connection."""

    return spec.model_binding is not None and spec.model_provider is None
