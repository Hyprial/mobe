"""One handover per member. Deactivate only the launch confirmed by the operator."""

from dataclasses import replace

from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.app.terminals.members import member_supervisor
from mobe.core.domain.cells.interface import begin_supervision

from ..access import denied, local_subject, offers_for
from ..selection import Selections
from . import _deliveries
from .source import current_launch, current_terminals, has_release_key, retired_connector, source_for, unavailable


def _fences(app, binding, source):
    fences = (("harness", source.token),)
    if not binding:
        return fences
    if binding.harness != source.row.harness:
        raise unavailable()
    if not binding.operation_id:
        if binding.session_id != source.row.session_ref:
            raise unavailable()
        return fences
    journal = app._state_persistence.settled_journal
    start = binding.operation_id
    if journal.forward_resource_token(start, "harness.ensure") != source.token:
        raise unavailable()
    return (*fences, ("route", journal.forward_resource_token(start, "route.managed.ensure")),
            ("agent", journal.forward_resource_token(start, "agent.bind")))


def _stop_verified(app, agent, choice):
    operation = f"member-handover:{choice.version}"
    manager = app._lifecycle_manager
    if manager is None:
        raise unavailable()
    try:
        result = manager.result(operation)
    except KeyError:
        source = source_for(app, agent.actor, stopping=choice)
        if not source.row or not source.retiring(choice.intent.source):
            raise unavailable() from None
        binding = app._agent_liveness.binding(agent.uri)
        target = replace(app._lifecycle_spec(source.row), expected_entity_token=agent.entity_token,
                         deactivate_fences=_fences(app, binding, source), retire_observed_harness=True)
        if source.live and source.row.harness != "external" and (not binding or not binding.operation_id):
            supervisor = member_supervisor(app)
            for role in sorted(source.live, key=lambda row: row.key.role != "tui"):
                supervisor.stop_member_terminal(role)
            if current_terminals(app, agent):
                raise unavailable()
        app._run_lifecycle_operation(LifecycleOperation.deactivate(operation, target))
        result = manager.result(operation)
    if result.state != "completed":
        raise unavailable()
    retired = app._state_persistence.settled_journal.load(operation).target
    if choice.intent.target == "revoked" and retired.harness.harness == "external":
        current = current_launch(app, agent.actor)[0]
        if current or Selections(app.state_dir).get(choice.intent.subject) != choice:
            raise unavailable()
        live = current_terminals(app, agent)
        if live or has_release_key(choice):
            terminal = retired_connector(app, agent, choice, retired, live)
            if terminal:
                member_supervisor(app).stop_member_terminal(terminal)
    binding = app._agent_liveness.binding(agent.uri)
    if binding:
        if (retired.expected_entity_token != agent.entity_token or retired.actor != agent.uri
                or binding.operation_id or binding.harness != retired.harness.harness
                or not binding.session_id or binding.session_id != retired.harness.session_ref
                or current_launch(app, agent.actor)[0] or current_terminals(app, agent)):
            raise unavailable()
        if not app._agent_liveness.release(agent.uri, expected_revision=binding.revision):
            raise unavailable()


def _revoke(app, agent, choice):
    owner = getattr(app, "_member_terminal_connector", None)
    process = owner.communication(agent.uri) if owner else None
    if process is not None:
        if process.spec.connector_version != choice.intent.previous:
            raise unavailable()
        process.relay.close()
        process.prompts.cancel()


def finish(app, store, agent, choice):
    if choice.phase != "stopping" or store.get(choice.intent.subject) != choice:
        raise denied()
    _revoke(app, agent, choice)
    if not app._inbox.expire_member_retries(agent.uri, choice.intent.subject.member):
        raise unavailable()
    _deliveries(app, agent)
    if choice.retire:
        _stop_verified(app, agent, choice)
    subject, _ = local_subject(app, app.agents.get(agent.actor))
    if (subject != choice.intent.subject or current_launch(app, agent.actor)[0]
            or current_terminals(app, agent)):
        raise unavailable()
    proposed = choice.intent.proposed
    if proposed:
        try:
            if offers_for(app).installation(proposed.route.host).key != proposed.public_key:
                raise unavailable()
            begin_supervision(app.agents, agent)
        except Exception:
            store.require_reapproval(choice)
            raise
    return store.commit(choice)


def release(app, params):
    from ...agent_start.orchestrator import member_start_gate
    from .lifecycle import connection_status

    if set(params) != {"name", "operation", "version"}:
        raise denied()
    agent = app.agents.get(params["name"])
    subject, _ = local_subject(app, agent)
    op, previous = params["operation"], params["version"]
    store = Selections(app.state_dir)
    with member_start_gate(app, agent.actor):
        choice = store.lookup(subject, op)
        if choice:
            if choice.intent.previous != previous or choice.intent.target != "revoked":
                raise denied()
        else:
            source = source_for(app, agent.actor, releasing=True)
            if source.subject != subject or source.version != previous:
                raise denied()
            choice = store.withdraw(subject, op, previous, source=source.release_key, retire=bool(source.row))
        if choice.phase == "stopping":
            finish(app, store, agent, choice)
        return connection_status(app, {"name": agent.actor, "operation": op})
