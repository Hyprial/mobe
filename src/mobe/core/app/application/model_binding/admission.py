"""Read one incarnation/member binding and pin it before any launch effects.

Local binding revisions are distinct from grant revisions. Cell intent includes
only the selected member's identity, harness and model, not unrelated members.

Terminal mode is refused where the platform has no terminal Agents (Windows,
#2772). ``select`` is the one check every start, resume, relaunch and automatic
restore passes; ``agent.start`` and ``agent.model.configure`` also ask first.
The refusal uses the declared ``admission/mode`` pair, so the GUI recognises it
by the first words of ``TERMINAL_UNSUPPORTED_TEXT``.

A conversation is continued only while the saved launch row still names the
model it used; a stop by the user removes that row (#2873).  ``refuse_resume``
is the one refusal for this: it uses the pair ``resume`` that ``agent.start``
declares, because any other pair is replaced by a general text on the way to
the user, and it names commands that work.  A plain start takes up a row stored as
stopped, so a conversation that cannot continue has to be given up by a stop first.
"""

from dataclasses import replace
from shlex import quote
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


def _of_member(rows, spec):
    member = spec.name, spec.member or spec.name
    return [row for row in rows if row.session_ref and (row.name, row.member or row.name) == member]


def _continues(row, spec):
    return bool(row.model_binding and spec.model_binding and row.model and row.model == spec.model
                and row.model_binding["bindingRef"] == spec.model_binding["bindingRef"])


def refuse_resume(rows, spec):
    """Say why the conversation of *spec* cannot continue, and how to start the Agent instead."""
    kept = _of_member(rows, spec)
    asked = next((row for row in kept if row.session_ref == spec.session_ref), None)
    taken = next((row for row in kept if row.harness == spec.harness and row.status == "stopped"), None)
    member = f" --member {quote(spec.member)}" if spec.member and spec.member != spec.name else ""
    start = f"mobe agent start {spec.harness} --name {quote(spec.name)}{member}{' --headless' if spec.headless else ''}"
    advice = (f"To begin a new conversation, run `mobe agent stop {quote(spec.name)}`, then `{start}`. "
              "After the stop, the saved conversation cannot be continued.")
    if asked is not None and asked.harness != spec.harness:
        reason, why = "binding-changed", f"it was held with {asked.harness}, and this Agent now uses {spec.harness}"
    elif asked is None or asked.model_binding is None or not asked.model:
        reason, why = "provenance-missing", "mobe has no record of the model it used"
        if asked is None and taken is None:
            advice = f"Start the Agent without a session: `{start}`. That begins a new conversation."
        elif asked is None and _continues(taken, spec):
            advice = f"Start the Agent without a session: `{start}`. That continues its last conversation."
    elif asked.model != spec.model:
        reason, why = "model-changed", "it used another model than this Agent uses now"
        advice = (f"To continue it, set the model back to {asked.model}, then run "
                  f"`{start} --resume {quote(asked.session_ref)}`. {advice}")
    else:
        reason, why = "binding-changed", "the model settings of this Agent were made anew after it"
    raise ModelLaunchAdmissionError(
        codes.MODEL_RESUME_MISMATCH,
        f"{codes.MODEL_RESUME_MISMATCH}: resume/{reason}. Cannot continue the conversation: {why}. {advice}",
        data={"phase": "resume", "reason": reason},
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
    if spec.harness == "external":
        from mobe.core.app.application.actors.communications import approved

        approved(app, agent, spec)
        return None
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
            if spec.model_binding:
                refuse(codes.MODEL_RESUME_MISMATCH, "resume", "model-changed")
            refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "model-mismatch")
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
    matches = [row for row in _of_member(rows, spec) if row.harness == spec.harness and row.session_ref == spec.session_ref]
    if (len(matches) != 1 or matches[0].model_binding is None or spec.model_binding is None
            or matches[0].model_binding['bindingRef'] != spec.model_binding['bindingRef'] or not matches[0].model):
        refuse_resume(rows, spec)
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
