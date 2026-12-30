"""Settle only a previous daemon's exact external resume before handing the stop back."""

import logging
from dataclasses import replace

from mobe.core.app.composition import harness_launch_projection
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
    running = next((row for row in snapshot.desired.harnesses
                    if row.name == target.agent_name and row.status == "running"), None)
    if running is not None and harness_launch_projection(running) != replace(
        target.harness, session_ref=target.harness.session_ref or running.session_ref,
    ):
        return
    updated = snapshot.desired.confirmed_connector_stop(
        stopped, original.resource_token, original.attempt_token, inverse.attempt_token, running=running,
    )
    if updated is None or not _stopped(member_supervisor(app), agent, original.resource_token):
        return
    current = app.agents.get(target.agent_name)
    if (current and current.actor == target.agent_name and current.uri == target.actor
            and current.entity_token == target.expected_entity_token and not app.stop_event.is_set()):
        app.desired_state.compare_and_save(updated, expected_version=snapshot.version)


def verify_expired_stops(app, operations):
    """Run after serving opens. An inconclusive check leaves the exact launch held."""
    journal = app._state_persistence.settled_journal
    for operation in operations:
        if app.stop_event.is_set():
            return
        try:
            _expired_stop(app, journal, operation)
        except (KeyError, TypeError, ValueError, RuntimeError, OSError, HcTransportError) as error:
            logging.getLogger(__name__).warning("Connector stop still unverified (%s)", type(error).__name__)


def interrupted_resumes(app):
    """Capture the old generation before the coordinator can admit fresh commands."""
    state = app.desired_state.load()
    if not any(row.harness == "external" for row in state.harnesses):
        return None
    journal = app._state_persistence.settled_journal
    tokens = {r.resource_token for r in state.lifecycle_resources
              if r.domain == "harness" and r.resource_key.startswith("harness:external:")}
    expired = {op: token for op, token in journal.timed_out_harnesses() if token in tokens}
    app._expired_connector_stops = tuple(expired)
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
    app._interrupted_connector_tokens = frozenset(expired.values()).union(
        r.resource_token for r in interrupted.values()
    )
    if not interrupted:
        return None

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
