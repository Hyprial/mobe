"""Confirm a saved native model and its current availability before releasing the source."""

import shutil

from mobe.core.app.application.model_binding.admission import pin, status
from mobe.core.app.application.model_binding.configure.service import gateway_binding, launchable
from mobe.core.runtime.agent.interface import LogicalConfiguration, refuse
from mobe.core.runtime.harness import external_protocol as protocol
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors

from ..access import denied, local_subject
from ..selection import Selections
from .handover import finish
from .source import guarded, source_for


def _target(app, agent, request, version):
    from ...agent_start.preflight import requires_secret

    name = agent.actor
    harness = request["harness"]
    if harness not in {"claude", "pi", "codex"} or request["mode"] != "interactive":
        raise denied()
    if not shutil.which(harness):
        raise DaemonRequestError(ipc_errors.HARNESS_BINARY_MISSING, "Install the selected program before switching")
    spec = pin(app, HarnessLaunchSpec(harness, name, False, model=request["model"]))
    binding = status(app, agent, agent.uri).binding
    if (not binding or not isinstance(binding.configuration, LogicalConfiguration)
            or binding.binding_revision != version or not spec.model_binding
            or spec.model_binding["bindingRevision"] != version
            or spec.model_binding["bindingRef"] != binding.binding_ref
            or requires_secret(app, agent, harness, logical=True)):
        raise denied()
    _, gateway = gateway_binding(app, {"name": name, "member": binding.member_id}, supports=launchable)
    gateway.check_mode(binding.configuration)
    if binding.configuration.model not in gateway.require_models("admission"):
        refuse(ipc_errors.TARGET_NOT_FOUND, "model-not-found", "admission")
    return spec


def _take_over(app, name, params, deadline):
    from .lifecycle import _reply

    proof = params["connector"]
    if (set(params) != {"name", "harness", "mode", "model", "connector"}
            or type(proof) is not dict or set(proof) != {"replace", "operation", "version", "bindingRevision"}
            or proof["replace"] is not True or type(proof["bindingRevision"]) is not int
            or not protocol.reference(proof["operation"]) or not protocol.reference(proof["version"])
            or not isinstance(params["model"], str) or not params["model"].strip()):
        raise denied()
    request = {k: v for k, v in params.items() if k != "connector"}
    member = app.agents.get(name)
    subject, login = local_subject(app, member)
    store = Selections(app.state_dir)
    op, previous, revision = proof["operation"], proof["version"], proof["bindingRevision"]
    target = protocol.fingerprint(request["harness"], request["mode"], request["model"], str(revision))
    choice = store.lookup(subject, op)
    if choice:
        if (choice.intent.previous != previous or choice.intent.target != "native"
                or choice.intent.native != target or store.get(subject) != choice):
            raise denied()
        if choice.phase == "native":
            if not store.started(choice):
                raise denied()
            return _reply(bool(app._managed_worker_running(member.uri)))
    else:
        current = store.get(subject)
        if current is None or current.phase not in {"external", "needs-recovery"} or current.version != previous:
            raise denied()
    pinned = _target(app, member, request, revision)
    if not choice:
        source = source_for(app, name)
        if source.subject != subject or source.login != login or source.version != previous:
            raise denied()
        choice = store.withdraw(subject, op, previous, target="native", source=source.key,
                                retire=bool(source.row), native=target)
    committed = finish(app, store, member, choice)
    if (local_subject(app, app.agents.get(name)) != (subject, login)
            or _target(app, member, request, revision) != pinned):
        raise denied()
    result = app._start_agent_member(request, name, None, confirm_deadline=deadline)
    if result.get("accepted"):
        store.mark_launch(committed, started=True)
    return result


def take_over(app, name, params, deadline):
    return guarded(lambda: _take_over(app, name, params, deadline))
