"""Settle only a previous daemon's exact external resume before handing the stop back."""

import logging

from mobe.core.app.lifecycle_manager import (
    LifecycleKind, LifecycleState, LifecycleStepFailed, LifecycleStepUnresolved,
)
from mobe.core.app.terminals import HcTransportError
from mobe.core.app.terminals.members import member_supervisor, resumed_terminal_id
from mobe.core.runtime.ports import MemberTerminalKey, TerminalEvidence
from mobe.kernel import DesiredStateError, ipc_errors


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


def _expired_stop(app, journal, operation):
    """A new boot may verify a timed-out stop. Never reopen the failed operation."""
    failure = journal.result(operation)
    if (failure.state != LifecycleState.FAILED or failure.error_code != ipc_errors.LIFECYCLE_COMPENSATION_TIMEOUT
            or "harness.ensure" not in journal.compensable_forward(operation)
            or journal.effect_done(operation, "harness.ensure", "compensation")):
        return
    resume = journal.load(operation)
    target = resume.target
    stopped = target.retained_stopped
    if (resume.kind != LifecycleKind.RESUME or resume.operation_id != operation or not stopped
            or target.harness.harness != "external" or target.harness.connector_version != stopped.connector_version
            or target.harness.name != target.agent_name or target.harness.member != target.agent_name
            or stopped.name != target.agent_name or (stopped.member or stopped.name) != target.agent_name):
        return
    agent = app.agents.get(target.agent_name)
    if (not agent or agent.actor != target.agent_name or agent.uri != target.actor or not agent.entity_token
            or agent.entity_token != target.expected_entity_token or agent.entity_token != resume.observed_entity_token):
        return
    original = journal.completed_receipt(operation, "harness.ensure", "forward")
    inverse = journal.effect_receipt(operation, "harness.ensure", "compensation")
    owner, _, ordinal = original.attempt_token.rpartition(":forward:")
    if (owner != operation or not ordinal.isdecimal() or not inverse
            or inverse.attempt_token != f"{operation}:compensation:{ordinal}"):
        return
    snapshot = app._state_persistence.projection()
    updated = snapshot.desired.confirmed_connector_stop(
        stopped, original.resource_token, original.attempt_token, inverse.attempt_token,
    )
    if updated is not None and _stopped(member_supervisor(app), agent, original.resource_token):
        app.desired_state.compare_and_save(updated, expected_version=snapshot.version)


def interrupted_resumes(app):
    """Capture the old generation before the coordinator can admit fresh commands."""
    state = app.desired_state.load()
    if not any(row.harness == "external" for row in state.harnesses):
        return None
    journal = app._state_persistence.settled_journal
    for operation in state.connector_stop_operations():
        try:
            _expired_stop(app, journal, operation)
        except (KeyError, TypeError, ValueError, RuntimeError, OSError, HcTransportError) as error:
            logging.getLogger(__name__).warning("Connector stop still unverified (%s)", type(error).__name__)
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
