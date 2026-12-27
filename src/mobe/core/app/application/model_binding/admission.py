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


def pin(app, spec):
    from .waiting import refuse_start

    binding = select(app, spec, allow_unpinned=True)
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
    if spec.model_provider is not None:
        asked = f"{model} from {spec.model_provider} for {spec.harness}"
    refuse(codes.MODEL_COMBINATION_UNSUPPORTED, "admission", "model-mismatch",
           f"Agent {agent.uri} already has {now}, not {asked}. Nothing was started; "
           "change it with 'mobe agent model configure' or use another name.")


def prepare_start(app, spec, *, missing=None):
    """Save a Magpie model named at the start through agent.model.configure, then pin it.

    When status cannot read the member's Cell intent (``cell.revision`` is ``None``),
    pass ``0`` so configure reaches ``CellIntent.read`` and preserves the Cell conflict
    or error instead of failing integer validation; real Cell revisions start at ``1``,
    so a concurrent Cell appearance still conflicts on ``cell-revision-mismatch``.
    """
    from mobe.core.app.composition import DomainCommandError
    from .waiting import NEEDS_MODEL

    if spec.harness not in NEEDS_MODEL:
        return pin(app, spec)
    if app._managed_worker_running(app._canonical_harness_uri(spec.name, spec)):
        return spec
    vendor = spec.model_provider
    if spec.model is None or not (vendor == "magpie" or vendor is None and "/" in spec.model):
        agent = app.agents.get(spec.name)
        member = None if agent is None else spec.member if spec.member not in (None, spec.name, agent.actor) else agent.uri
        saved = status(app, agent, member).binding if agent is not None and vendor not in (None, "magpie") else None
        if saved is not None and saved.configuration.harness in NEEDS_MODEL:
            _refuse_model(agent, spec, {"harness": saved.configuration.harness, "model": saved.configuration.model})
        if missing is not None and spec.model is None and (agent is None or status(app, agent, member).binding is None):
            refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "model-not-chosen", missing)
        return pin(app, spec)
    clean = replace(spec, model_provider=None)
    made = None
    agent = None
    if app.agents.get(clean.name) is None:
        try:
            made = app.agents.create(clean.name, preferred_harness=clean.harness,
                                     capabilities={"creationOrigin": "managed-launch"}).entity_token
        except (AgentError, DomainCommandError) as error:
            if error.code != codes.AGENT_EXISTS:
                raise DaemonRequestError(error.code, str(error)) from error
    try:
        from .configure.service import handle
        agent = app.agents.require(clean.name)
        if made is not None:
            app._agent_cell_registrar.settle(agent.actor)
        member = spec.member if spec.member not in (None, clean.name, agent.actor) else agent.uri
        state = handle(app, "status", {"name": agent.actor, "member": member})
        binding = state["binding"]
        selection = {"harness": clean.harness, "model": clean.model}
        saved = None if binding is None else {key: binding["configuration"][key] for key in ("harness", "model")}
        if binding is not None and saved != selection:
            _refuse_model(agent, clean, saved)
        if binding is None:
            revision = state["cell"]["revision"]
            handle(app, "configure", {
                "name": agent.actor, "member": member, "operationId": f"start:{uuid4().hex}",
                "expectedBindingRevision": 0,
                "expectedCellRevision": 0 if revision is None else revision,
                "configuration": selection,
            })
        bound = pin(app, clean)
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
