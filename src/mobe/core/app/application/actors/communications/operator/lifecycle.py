"""Authorize an ordinary agent, then start its single supervised communication program."""

from dataclasses import replace
from uuid import uuid4

from mobe.core.app.composition.cells import nudge_member_reconcile
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.runtime.ports import external_wire
from mobe.kernel import HarnessLaunchSpec

from ..access import approved, denied, local_subject
from ..selection import Selections
from . import authorize
from .handover import finish
from .source import current_launch, guarded, source_for, unavailable


def _process(app, subject, version):
    owner = getattr(app, "_member_terminal_connector", None)
    process = owner.communication(subject.agent) if owner else None
    if process and process.spec.connector_version == version and process._identity():
        return process
    return None


def _status(app, params):
    subject, _ = local_subject(app, app.agents.get(params["name"]))
    store = Selections(app.state_dir)
    latest = store.get(subject)
    requested = params.get("operation")
    choice = store.lookup(subject, requested) if requested else latest
    if choice is None:
        return {"ok": True, "state": "unknown" if requested else "unbound"}
    response = {"ok": True, "operation": choice.intent.operation, "version": choice.version,
                "state": choice.phase if latest == choice else "superseded"}
    if response["state"] == "native" and not store.started(choice):
        response["state"] = "needs-recovery"
    if response["state"] == "external":
        process = _process(app, subject, choice.version)
        response["state"] = "online" if process and process.reachable() else "offline"
        if not process:
            state = app.desired_state.load()
            if state.connector_stop_pending(subject.member):
                response["state"] = "needs-recovery"
                return response
            row, _ = current_launch(app, subject.member)
            stopped = row.status == "stopped" if row else store.started(choice)
            response["state"] = "stopped" if stopped else "needs-recovery"
        if process:
            response["endpoint"] = str(external_wire.host_path(process.relay.path))
    return response


def connection_status(app, params):
    return guarded(lambda: _status(app, params))


def _reply(running):
    return {"ok": True, "accepted": True, "running": running, "mode": "interactive"}


def _enroll(app, name, selection):
    source, intent = selection.source, selection.intent
    if source.agent:
        return source.agent, intent
    result = app.agent_request("agent.create", {"name": name})
    agent = app.agents.get(name)
    subject, login = local_subject(app, agent)
    if (not result["created"] or result["agent"]["uri"] != agent.uri or login != source.login
            or replace(subject, agent="new", entity="unassigned") != source.subject):
        raise denied()
    expected = intent.proposed
    proposed = subject.assignment(expected.route, expected.version, expected.public_key)
    return agent, replace(intent, proposed=proposed, subject=subject)


def _launch(app, agent, choice, *, retained=None):
    name = agent.actor
    spec = HarnessLaunchSpec("external", name, False, cwd=str(app.state_dir.resolve()),
                             connector_version=choice.version)
    store = Selections(app.state_dir)
    store.mark_launch(choice, started=False)
    approved(app, agent, spec, launching=True)
    app._prepare_managed_agent_home(agent)
    app.agents.clear_restore_disposition(name, expected_entity_token=agent.entity_token)
    app._publish_restore_eligibility(spec=spec, entity_token=agent.entity_token, suppressed=False)
    target = replace(app._lifecycle_spec(spec), expected_entity_token=agent.entity_token,
                     retained_stopped=retained)
    operation = LifecycleOperation.resume(f"lifecycle-start:{uuid4().hex}", target)
    app._run_lifecycle_operation(replace(operation, observed_entity_token=agent.entity_token))
    store.mark_launch(choice, started=True)
    ready = app._observe_start_readiness(spec.harness, name, member=spec.member)
    app._supersede_earlier_member_refs(agent.uri)
    nudge_member_reconcile(app, name)
    return _reply(ready)


def _start(app, name, params):
    if set(params) != {"name", "harness", "mode", "connector"} or params["mode"] != "interactive":
        raise denied()
    proof = params["connector"]
    if type(proof) is not dict:
        raise denied()
    store = Selections(app.state_dir)
    existing = app.agents.get(name)
    if existing:
        subject, _ = local_subject(app, existing)
        current = store.get(subject)
        if (current and current.phase == "stopping" and current.intent.target == "external"
                and proof == {"resume": True, "version": current.version}):
            committed = finish(app, store, existing, current)
            return _launch(app, app.agents.get(name), committed)
        if current and current.phase == "external" and current.version == proof.get("version"):
            if proof.get("operation") == current.intent.operation:
                return _reply(_process(app, subject, current.version) is not None)
            if proof == {"resume": True, "version": current.version}:
                source = source_for(app, name)
                if source.live or source.row and source.row.status != "stopped":
                    raise unavailable()
                return _launch(app, existing, current, retained=source.row)
    selection = authorize(app, name, proof)
    agent, intent = _enroll(app, name, selection)
    app._prepare_managed_agent_home(agent)
    choice = store.begin(intent, retire=bool(selection.source.row))
    committed = finish(app, store, agent, choice)
    return _launch(app, app.agents.get(name), committed)


def start_external(app, name, params):
    return guarded(lambda: _start(app, name, params))
