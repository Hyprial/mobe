"""Project and enforce the saved-model requirement for managed launches."""

from mobe.error import codes
from mobe.identity import AgentError
from mobe.kernel import HarnessLaunchSpec, member_actor_parts, parse_agent_uri

NEEDS_MODEL = frozenset({"claude", "codex", "pi"})
WAITING = "waiting-for-model"
REFUSAL = "这个 Agent 在等选模型。请在 mobe 页面的 Agent 编辑页选择，或运行 mobe agent model configure。"


def _published(app, agent):
    """The harness members a published Cell names with their declared program, or none when it is unreadable."""
    from mobe.core.app.application.actors.cell_admin.service import _require_agent_cell

    try:
        cell = _require_agent_cell(getattr(app, "_cell_runtime", None), agent)
        declared = cell.param("cell.members")
        rows = []
        for member in cell.members:
            data = declared.get(member.ref) if isinstance(declared, dict) else None
            kind = data.get("kind") if isinstance(data, dict) else None
            rows.append((member.ref, member.role, kind))
        return rows
    except Exception:  # noqa: BLE001 - without a readable cell only the launch records count
        return ()


def _launches(app, agent, desired):
    """Return the member launch records, with a fallback for the Agent's own program and published members."""
    rows = [row for row in desired.harnesses if row.name == agent.actor]
    members = {_key(agent, row)[1] for row in rows}
    harness = agent.preferred_harness or agent.last_harness
    if agent.uri not in members and harness in NEEDS_MODEL:
        rows.append(HarnessLaunchSpec(harness, agent.actor))
        members.add(agent.uri)
    for name, role, kind in _published(app, agent):
        if role == "harness" and kind in NEEDS_MODEL and name not in members:
            rows.append(HarnessLaunchSpec(kind, agent.actor, member=name))
            members.add(name)
    return [row for row in rows if row.harness in NEEDS_MODEL]


def _key(agent, spec):
    from mobe.core.app.composition.cells.reconcile import launch_member_name

    try:
        known = agent.agent_id
    except AgentError:
        known = agent.entity_token
    return known, launch_member_name(agent, spec)


def _chosen(desired):
    return {(row.agent_id, row.member_id) for row in desired.model_bindings}


def waits_for_model(app, spec):
    from mobe.core.app.composition.cells import CUSTODY_EXTERNAL, agent_custody

    if spec.harness not in NEEDS_MODEL:
        return False
    agent = app.agents.get(spec.name)
    if agent is None:
        return True
    return agent_custody(agent) != CUSTODY_EXTERNAL and _key(agent, spec) not in _chosen(app.desired_state.load())


def chosen_program(app, row):
    """The program of the saved model, or the one of the record when no model is saved."""
    key = _key(app.agents.require(row.name), row)
    return next((item.configuration.harness for item in app.desired_state.load().model_bindings
                 if (item.agent_id, item.member_id) == key), row.harness)


def refuse_launch(app, spec):
    from .admission import refuse

    if waits_for_model(app, spec):
        refuse(codes.MODEL_CONFIGURATION_INCOMPLETE, "bind", "model-not-chosen", REFUSAL)


def refuse_start(app, spec):
    """For a start that has not looked yet whether the program runs; one that runs gets its usual answer."""
    if waits_for_model(app, spec) and not app._managed_worker_running(app._canonical_harness_uri(spec.name, spec)):
        refuse_launch(app, spec)


def waiting_launches(app, agent):
    """The launches of this Agent's members that wait and do not run."""
    from mobe.core.app.composition.cells import CUSTODY_EXTERNAL, agent_custody

    if agent_custody(agent) == CUSTODY_EXTERNAL:
        return []
    desired = app.desired_state.load()
    chosen = _chosen(desired)
    return [spec for spec in _launches(app, agent, desired) if _key(agent, spec) not in chosen
            and not app._managed_worker_running(app._canonical_harness_uri(spec.name, spec))]


def waiting_fields(app, agent):
    """Project the waiting reason and the members that can open the model picker."""
    if not (waiting := waiting_launches(app, agent)):
        return {}
    return {"restoreStatus": WAITING, "waitingForModel": [{"member": _key(agent, spec)[1]} for spec in waiting]}


def message_waits(app, address):
    """Look up the waiting hint after the message has already been stored."""
    from mobe.core.app.terminals.members import message_reader

    try:
        parsed = parse_agent_uri(address)
        named = member_actor_parts(parsed[2]) if parsed is not None else None
        agent = app.agents.get(named[0] if named is not None else address)
        waiting = [] if agent is None else waiting_launches(app, agent)
        reader = message_reader(app, address) if waiting else None
        return any(app._canonical_harness_uri(spec.name, spec) == reader for spec in waiting)
    except Exception as error:  # noqa: BLE001 - only the hint is missing then
        app._log("warn", "daemon", "agent.model.waiting_unknown", errorType=type(error).__name__)
        return False
