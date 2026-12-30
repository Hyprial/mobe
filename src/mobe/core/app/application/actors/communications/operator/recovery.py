"""Settle only a previous daemon's exact external resume before handing the stop back."""

from mobe.core.app.lifecycle_manager import LifecycleStepFailed, LifecycleStepUnresolved
from mobe.core.app.terminals.members import member_supervisor, resumed_terminal_id
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import DesiredStateError


def _stopped(supervisor, agent, token):
    keys = tuple(MemberTerminalKey(agent.agent_id, agent.actor, role) for role in ("tui", "app-server"))

    def terminals():
        if supervisor.core_absent():
            return ()
        return supervisor.member_roles_snapshot(keys)

    rows = terminals()
    if rows == ():
        return True
    if not rows or len(rows) != 1:
        return False
    row, = rows
    if (row.key != keys[0] or not row.ref or not row.core_id or not row.spec_digest
            or row.evidence not in (TerminalEvidence.LIVE, TerminalEvidence.PROGRAM_ENDED)
            or row.launch_id != resumed_terminal_id(token, row.spec_digest).hex):
        return False
    supervisor.stop_member_terminal(row, ended_only=row.evidence == TerminalEvidence.PROGRAM_ENDED)
    return terminals() == ()


def interrupted_resumes(app):
    """Capture the old generation before the coordinator can admit fresh commands."""
    if not any(row.harness == "external" for row in app.desired_state.load().harnesses):
        return None
    journal = app._state_persistence.settled_journal
    interrupted = {}
    for operation in journal.pending():
        if ("harness.ensure" not in journal.compensable_forward(operation)
                or journal.effect_done(operation, "harness.ensure", "compensation")):
            continue
        try:
            retained = journal.load(operation).target.retained_stopped
        except (KeyError, TypeError, ValueError):
            continue
        if retained is not None and retained.harness == "external":
            interrupted[operation] = journal.completed_receipt(operation, "harness.ensure", "forward")
    if not interrupted:
        return None
    app._interrupted_connector_tokens = frozenset(r.resource_token for r in interrupted.values())

    def confirm(request):
        original = interrupted.get(request.operation_id)
        if original is None:
            return False
        command = request.payload
        agent = app.agents.get(command.name)
        if (agent is None or agent.actor != command.name or not agent.entity_token
                or agent.entity_token != request.expected_entity_token
                or request.expected_resource_token != original.resource_token
                or command.expected_launch_attempt != original.attempt_token):
            raise LifecycleStepFailed("Connector launch was superseded")
        try:
            app.desired_state.load().connector_rollback_source(request)
        except DesiredStateError as error:
            raise LifecycleStepFailed("Connector resource was superseded") from error
        try:
            if _stopped(member_supervisor(app), agent, original.resource_token):
                return True
        except Exception as error:
            raise LifecycleStepUnresolved("Cannot verify connector termination") from error
        raise LifecycleStepUnresolved("Awaiting connector termination")

    return confirm
