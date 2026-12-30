"""Read one incarnation/member binding and pin it before any launch effects.

Local binding revisions are distinct from grant revisions. Cell intent includes
only the selected member's identity, harness and model, not unrelated members.
A conversation is continued only while the saved launch row still names the
model it used; a stop by the user removes that row (#2873).  ``refuse_resume``
is the one refusal for this: it uses the pair ``resume`` that ``agent.start``
declares, because any other pair is replaced by a general text on the way to
the user, and it names commands that work.  A plain start takes up a row stored as
stopped, so a conversation that cannot continue has to be given up by a stop first.
"""

from dataclasses import replace
from shlex import quote
from uuid import uuid4
from mobe.core.runtime.agent.interface import intent_digest as intent_digest

from mobe.error import codes
from mobe.identity import AgentError
from mobe.kernel import DaemonRequestError

WORKFLOW_NEEDS_MODEL = "请在工作流的 launch.model 中填写 Magpie 模型。"
ROUTINE_NEEDS_MODEL = "请在例程的 launch.model 中填写 Magpie 模型。"


class ModelLaunchAdmissionError(DaemonRequestError):
    permanent_start_failure = True
    start_precondition_failure = True


def refuse(code, phase, reason, message=None):
    raise ModelLaunchAdmissionError(
        code, message or f"{code}: {phase}/{reason}", data={"phase": phase, "reason": reason}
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
    start = f"mobe agent start {spec.harness} --name {quote(spec.name)}{member}"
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


def _require_incarnation(app, name, expected_entity_token):
    current = app.agents.get(name)
    if current is None or current.entity_token != expected_entity_token:
        raise DaemonRequestError(
            codes.AGENT_INCARNATION_MISMATCH,
            "Agent changed before fenced start",
        )
    return current


def select(app, spec, *, allow_unpinned=False, expected_entity_token=None):
    from mobe.core.app.composition.cells.reconcile import launch_member_name

    agent = (
        _require_incarnation(app, spec.name, expected_entity_token)
        if expected_entity_token is not None
        else app.agents.get(spec.name)
    )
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
    if config.harness == "agy":
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option",
               "agy runs with its own sign-in only, so Magpie models are not available for it. "
               "Remove the model binding of this Agent, or choose another program.")
    if config.harness != spec.harness or spec.model_provider is not None:
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "runtime-option")
    if spec.model is not None and spec.model != config.model:
        if spec.model_binding:
            refuse(codes.MODEL_RESUME_MISMATCH, "resume", "model-changed")
        refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "model-mismatch")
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


def pin(app, spec, *, expected_entity_token=None):
    from .waiting import refuse_start

    binding = select(
        app, spec, allow_unpinned=True, expected_entity_token=expected_entity_token
    )
    if binding is None:
        refuse_start(app, spec)
        return spec
    return replace(
        spec,
        model_binding=snapshot(binding),
        model=binding.configuration.model,
        model_provider=None,
    )


def _refuse_model(agent, spec, saved):
    now = "no Magpie model" if saved is None else f"{saved['model']} for {saved['harness']}"
    model = spec.model if spec.model is not None else "no model"
    asked = f"{model} for {spec.harness}"
    if spec.model_vendor is not None:
        asked = f"{model} from {spec.model_vendor} for {spec.harness}"
    refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "model-mismatch",
           f"Agent {agent.uri} already has {now}, not {asked}. Nothing was started; "
           "change it with 'mobe agent model configure' or use another name.")


def _admit_detached_start(app, agent, member, selection):
    """Repair a detached earlier-attached Cell only for an authorized explicit first start."""
    from mobe.core.domain.cells.interface import (
        attached_earlier,
        begin_supervision,
        repaired_detached_cell_valid,
        require_agent_cell,
    )
    from mobe.core.runtime.agent.interface import logical_configuration
    from .configure.service import (
        DetachedStartAuthorization,
        ModelBindingError,
        authorize_launch_configuration,
    )

    if member != agent.uri or not attached_earlier(agent):
        return None
    registrar = getattr(app, "_agent_cell_registrar", None)
    if registrar is None:
        return None
    status(app, agent, member)
    try:
        cell = require_agent_cell(getattr(app, "_cell_runtime", None), agent)
    except Exception:
        return None
    if not repaired_detached_cell_valid(agent, cell, member):
        return None
    expected_cell_revision = cell.revision
    try:
        config = logical_configuration(member, selection)
    except ModelBindingError:
        refuse(codes.MODEL_CONFIGURATION_INVALID, "validate", "invalid-selection")
    authorize_launch_configuration(app, config)
    live = app.agents.get(agent.actor)
    if (
        live is None
        or live.agent_id != agent.agent_id
        or live.entity_token != agent.entity_token
    ):
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "agent-incarnation-changed")
    try:
        current_cell = require_agent_cell(getattr(app, "_cell_runtime", None), live)
    except DaemonRequestError:
        raise
    except Exception:
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "cell-outcome-unknown")
    if current_cell.revision != expected_cell_revision:
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "cell-revision-mismatch")
    if not repaired_detached_cell_valid(live, current_cell, member):
        refuse(codes.MODEL_CONFIGURATION_CONFLICT, "bind", "cell-intent-mismatch")
    begin_supervision(app.agents, live)
    registrar.settle(live.actor)
    return DetachedStartAuthorization(
        agent_id=live.agent_id,
        entity_token=live.entity_token,
        member=member,
        configuration=config,
    )


def is_magpie_selection(spec) -> bool:
    vendor = spec.model_vendor
    return spec.model is not None and (
        vendor == "magpie" or (vendor is None and "/" in spec.model)
    )


def _pin_without_configure(app, spec, *, missing=None, expected_entity_token=None):
    from .waiting import NEEDS_MODEL

    agent = (
        _require_incarnation(app, spec.name, expected_entity_token)
        if expected_entity_token is not None
        else app.agents.get(spec.name)
    )
    member = (
        None
        if agent is None
        else spec.member
        if spec.member not in (None, spec.name, agent.actor)
        else agent.uri
    )
    vendor = spec.model_vendor
    saved = (
        status(app, agent, member).binding
        if agent is not None and vendor not in (None, "magpie")
        else None
    )
    if saved is not None and saved.configuration.harness in NEEDS_MODEL:
        _refuse_model(
            agent,
            spec,
            {
                "harness": saved.configuration.harness,
                "model": saved.configuration.model,
            },
        )
    if (
        missing is not None
        and spec.model is None
        and (agent is None or status(app, agent, member).binding is None)
    ):
        refuse(
            codes.MODEL_CONFIGURATION_INCOMPLETE,
            "bind",
            "model-not-chosen",
            missing,
        )
    return pin(app, spec, expected_entity_token=expected_entity_token)


def preflight_start(app, spec, *, expected_entity_token=None):
    """Run the local read-only admission checks of ``prepare_start`` without mutating state."""
    from mobe.core.runtime.agent.interface import logical_configuration
    from .configure.service import ModelBindingError
    from .waiting import NEEDS_MODEL

    if expected_entity_token is not None:
        _require_incarnation(app, spec.name, expected_entity_token)
    if spec.harness not in NEEDS_MODEL:
        return pin(app, spec, expected_entity_token=expected_entity_token)
    if app._managed_worker_running(app._canonical_harness_uri(spec.name, spec)):
        return spec
    if not is_magpie_selection(spec):
        return _pin_without_configure(
            app, spec, expected_entity_token=expected_entity_token
        )
    clean = spec.without_model_vendor()
    agent = (
        _require_incarnation(app, clean.name, expected_entity_token)
        if expected_entity_token is not None
        else app.agents.get(clean.name)
    )
    if agent is None:
        return None
    member = (
        spec.member
        if spec.member not in (None, clean.name, agent.actor)
        else agent.uri
    )
    binding = status(app, agent, member).binding
    selection = {"harness": clean.harness, "model": clean.model}
    if binding is not None:
        saved = {
            "harness": binding.configuration.harness,
            "model": binding.configuration.model,
        }
        if saved != selection:
            _refuse_model(agent, clean, saved)
        return pin(app, clean, expected_entity_token=expected_entity_token)
    try:
        logical_configuration(member, selection)
    except ModelBindingError:
        refuse(codes.MODEL_CONFIGURATION_INVALID, "validate", "invalid-selection")
    return None


def prepare_start(
    app, spec, *, missing=None, expected_entity_token=None, admit_detached_start=False
):
    """Save a Magpie model named at the start through agent.model.configure, then pin it.

    When status cannot read the member's Cell intent (``cell.revision`` is ``None``),
    pass ``0`` so configure reaches ``CellIntent.read`` and preserves the Cell conflict
    or error instead of failing integer validation; real Cell revisions start at ``1``,
    so a concurrent Cell appearance still conflicts on ``cell-revision-mismatch``.
    """
    from mobe.core.app.composition import DomainCommandError
    from .waiting import NEEDS_MODEL

    if expected_entity_token is not None:
        _require_incarnation(app, spec.name, expected_entity_token)
    if spec.harness not in NEEDS_MODEL:
        return pin(app, spec, expected_entity_token=expected_entity_token)
    if app._managed_worker_running(app._canonical_harness_uri(spec.name, spec)):
        return spec
    if not is_magpie_selection(spec):
        return _pin_without_configure(
            app, spec, missing=missing, expected_entity_token=expected_entity_token
        )
    clean = spec.without_model_vendor()
    made = None
    reused_token = None
    agent = None
    if expected_entity_token is not None:
        agent = _require_incarnation(app, clean.name, expected_entity_token)
    elif app.agents.get(clean.name) is None:
        try:
            made = app.agents.create(clean.name, preferred_harness=clean.harness,
                                     capabilities={"creationOrigin": "managed-launch"}).entity_token
        except (AgentError, DomainCommandError) as error:
            if error.code != codes.AGENT_EXISTS:
                raise DaemonRequestError(error.code, str(error)) from error
            if app.agents.get(clean.name) is None:
                try:
                    landed = app.agents.current(clean.name)
                except AgentError as read_error:
                    raise DaemonRequestError(read_error.code, str(read_error)) from read_error
                if landed is None:
                    raise DaemonRequestError(
                        codes.AGENT_INCARNATION_MISMATCH,
                        "Agent changed before start",
                    ) from error
                try:
                    app.agents.create(
                        clean.name,
                        preferred_harness=clean.harness,
                        capabilities={"creationOrigin": "managed-launch"},
                        reuse_existing=True,
                        expected_entity_token=landed.entity_token,
                    )
                    reused_token = landed.entity_token
                except (AgentError, DomainCommandError) as reuse_error:
                    raise DaemonRequestError(reuse_error.code, str(reuse_error)) from reuse_error
    effective_token = expected_entity_token or reused_token
    try:
        from .configure.service import handle
        agent = (
            _require_incarnation(app, clean.name, effective_token)
            if effective_token is not None
            else app.agents.require(clean.name)
        )
        if made is not None or reused_token is not None:
            from mobe.core.app.composition.cells import cell_runtime

            cell_runtime(app)
            registrar = getattr(app, "_agent_cell_registrar", None)
            if registrar is not None:
                registrar.settle(agent.actor)
        member = spec.member if spec.member not in (None, clean.name, agent.actor) else agent.uri
        fence = {} if effective_token is None else {"expected_entity_token": effective_token}
        state = handle(app, "status", {"name": agent.actor, "member": member}, **fence)
        binding = state["binding"]
        selection = {"harness": clean.harness, "model": clean.model}
        saved = None if binding is None else {key: binding["configuration"][key] for key in ("harness", "model")}
        if binding is not None and saved != selection:
            _refuse_model(agent, clean, saved)
        configure_fence = fence
        if binding is None:
            detached_auth = None
            if (
                admit_detached_start
                and expected_entity_token is None
                and state["cell"]["revision"] is None
            ):
                detached_auth = _admit_detached_start(app, agent, member, selection)
                if detached_auth is not None:
                    configure_fence = {"expected_entity_token": detached_auth.entity_token}
                    state = handle(
                        app, "status", {"name": agent.actor, "member": member}, **configure_fence
                    )
            revision = state["cell"]["revision"]
            configure_kwargs = (
                configure_fence
                if detached_auth is None
                else {**configure_fence, "_detached_authorization": detached_auth}
            )
            handle(app, "configure", {
                "name": agent.actor, "member": member, "operationId": f"start:{uuid4().hex}",
                "expectedBindingRevision": 0,
                "expectedCellRevision": 0 if revision is None else revision,
                "configuration": selection,
            }, **configure_kwargs)
        bound = pin(
            app,
            clean,
            expected_entity_token=configure_fence.get("expected_entity_token"),
        )
        if bound.model_binding is None:
            _refuse_model(agent, clean, None)
        return bound
    except DaemonRequestError as error:
        if made is None:
            raise
        uri = agent.uri if agent is not None else clean.name
        error.args = (f"{error} Agent {uri} was created and kept, but this program was not started. "
                      "Start it again with a model that works, or delete it.",)
        raise
