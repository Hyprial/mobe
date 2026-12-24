"""Dispatch role/metadata admission survives replacement of legacy workflow."""
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
import os
from types import SimpleNamespace

import pytest
import yaml

from mobe.error.pac import PacError
from mobe.kernel import ipc_errors
from mobe.core.domain.messaging.dispatch.admission import dispatch_gate
from mobe.core.domain.messaging.dispatch.remote import RemoteWorkflow
from mobe.core.domain.pac.graphs.reactor import NullSender
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.core.domain.pac.contracts.workflow import WorkflowSchemaError, load_workflow_text
from mobe.core.domain.pac.routine.contracts.schema import load_routine_text
from mobe.core.domain.pac.routine.templates import render_template
from mobe.core.app.composition import AgentIdentityProjectionView, CorrelatedDomainEvents, HarnessPortClient
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from tests.daemon.dispatch.without.test_dispatch_without_pac import DRIVER_URI, PI_NAME, PI_URI, _register_driver, _send
from tests.daemon.harnesses.actors.authority.support import _Launcher
from tests.daemon.lifecycle.restart.test_lifecycle_restart_compensation import _LocalDelivery, _Transport
from tests.daemon.dispatch.without.test_dispatch_without_pac import harness as harness
from tests.support.pac import TIER_LAUNCHES, load_authored_workflow


@pytest.fixture(autouse=True)
def terminal_agents(monkeypatch):
    """These cases start or save terminal Agents, which Windows refuses first (#2772)."""

    monkeypatch.setattr("mobe.core.app.application.model_binding.admission.terminal_agents_supported", lambda: True)


@pytest.fixture
def interactive_address(harness, monkeypatch, tmp_path):
    """Start the interactive Pi member through the daemon and expose its official address."""

    app, *_ = harness
    binary = tmp_path / ("pi.exe" if os.name == "nt" else "pi")
    binary.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    events = CorrelatedDomainEvents()
    launcher = _Launcher()
    runtime = HarnessRuntimeActor(
        launcher, event_sink=events, desired_state=app.desired_state,
        agent_identity=AgentIdentityProjectionView(app._agent_session_domains),
    actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    app._harnesses = HarnessPortClient(runtime, events)
    app._start_lifecycle_manager(
        transport=_Transport(), inbox=app._inbox,
        local_delivery=_LocalDelivery(), harnesses=app._harnesses,
    )
    started = app.handle("agent.start", {
        "name": PI_NAME, "harness": "pi", "mode": "interactive", "cwd": str(workspace),
        "provider": "kimi-coding", "model": "k3",
    })
    assert started["running"] and len(launcher.processes) == 1
    agent = app.agents.require(PI_URI)
    assert agent.capabilities["interactive"] is True
    assert agent.uri != PI_URI
    return agent.uri


def test_execute_interactive_rejected_before_inbox(harness, interactive_address):
    app, *_ = harness
    _register_driver(app)
    with pytest.raises(ipc_errors.DaemonRequestError) as error:
        _send(app, role="execute", to=[interactive_address])
    assert error.value.code == ipc_errors.DISPATCH_ROLE_MISMATCH
    assert app._inbox.pending_all() == ()


@pytest.mark.parametrize("role", ["review", "plan", "dispatch", None])
def test_non_execution_and_conversation_allowed(harness, interactive_address, role):
    app, *_ = harness
    _register_driver(app)
    assert _send(app, to=[interactive_address], **({"role": role} if role else {}))["ok"] is True


def test_graph_admission_cannot_bypass_interactive_gate(harness, interactive_address, tmp_path):
    app, *_ = harness
    _register_driver(app)
    service = GraphWorkflowService(
        state_dir=tmp_path / "pac",
        owner=app.owner,
        machine=app.node_id,
        sender=NullSender(),
        admit=app._workflow_admit,
        start_thread=False,
        load_authored=load_authored_workflow,
    )
    try:
        raw = yaml.safe_dump(
            {
                "version": 2,
                "name": "dispatch",
                "nodes": [{"id": "work", "owner": interactive_address, "task": "implement"}],
            }
        )
        with pytest.raises(ipc_errors.DaemonRequestError) as error:
            service.start(yaml_text=raw, sender=DRIVER_URI, operation_key="same")
        assert error.value.code == ipc_errors.DISPATCH_ROLE_MISMATCH
        store = PacGraphStore(service.database)
        try:
            assert store._db.execute("SELECT COUNT(*) FROM graphs").fetchone()[0] == 0
            assert (
                store._db.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
                == 0
            )
        finally:
            store.close()
    finally:
        service.close()


@pytest.mark.parametrize("borrowed", [True, False])
def test_routine_add_rejects_execute_targeting_known_interactive(
    harness, interactive_address, borrowed
):
    app, *_ = harness
    routine_service = app._routine_service
    app._routine_service = object()
    if borrowed:
        raw = yaml.safe_dump(
            {
                "version": 2,
                "mode": "scheduled",
                "name": "interactive-routine",
                "schedule": {"interval": "15m"},
                "task": "do work",
                "actor": interactive_address,
                "role": "execute",
                "on_task_timeout": {
                    "action": "escalate",
                    "escalate_to": "user:allen",
                },
            }
        )
    else:
        document = yaml.safe_load(
            render_template("selfdrive", owner=interactive_address, escalate_to="user:allen", tier_launches=TIER_LAUNCHES)
        )
        document["role"] = "execute"
        raw = yaml.safe_dump(document)

    try:
        with pytest.raises(ipc_errors.DaemonRequestError) as error:
            app.handle("routine.add", {"yaml": raw, "actor": "user:allen"})
        assert error.value.code == ipc_errors.DISPATCH_ROLE_MISMATCH
    finally:
        app._routine_service = routine_service


def test_routine_admission_warns_but_allows_unknown_capabilities(harness):
    app, events, *_ = harness
    unknown = "agent:allen:gate-node:not-created-yet"
    document = yaml.safe_load(
        render_template("selfdrive", owner=unknown, escalate_to="user:allen", tier_launches=TIER_LAUNCHES)
    )
    document["role"] = "execute"

    app._routine_admit(load_routine_text(yaml.safe_dump(document), tier_launches=TIER_LAUNCHES))

    assert any(
        item.get("event") == "dispatch.capabilities_unknown"
        and item.get("target") == unknown
        and item.get("source") == "routine.add"
        for item in events()
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"role": "owner"},
        {"human_gates": False},
        {"human_gates": [{"who": "a"}]},
        {"human_gates": [{"who": "a", "what": "b", "extra": 1}]},
        {"first_output_eta": 1},
    ],
)
def test_workflow_rejects_invalid_dispatch_declarations(fields):
    with pytest.raises(WorkflowSchemaError):
        load_workflow_text(
            yaml.safe_dump(
                {
                    "version": 2,
                    "name": "test",
                    "nodes": [{"id": "work", "task": "do work", **fields}],
                }
            ),
            tier_launches=TIER_LAUNCHES,
        )


def test_rhythm_lint_remains_a_warning_and_explicit_gates_suppress_it():
    events = []
    arguments = dict(
        target="worker",
        capabilities={"interactive": False},
        role="execute",
        first_output_eta="tomorrow",
        emit=lambda *a, **k: events.append(k),
        source="test",
    )
    assert len(dispatch_gate(**arguments)) == 1
    assert dispatch_gate(**arguments, human_gates_declared=True) == ()


@pytest.mark.parametrize("remote_user", [False, True])
def test_remote_owner_requires_available_home_daemon(harness, remote_user):
    app, *_ = harness
    owner = (
        f"user:{app.owner}-other"
        if remote_user
        else f"agent:{app.owner}:{app.node_id}-remote:worker"
    )
    spec = load_workflow_text(
        yaml.safe_dump(
            {
                "version": 2,
                "name": "remote",
                "nodes": [{"id": "work", "owner": owner, "task": "work"}],
            }
        ),
        tier_launches=TIER_LAUNCHES,
    )
    with pytest.raises(ipc_errors.DaemonRequestError) as error:
        app._workflow_admit(spec, f"user:{app.owner}")
    assert error.value.code == ("WORKFLOW_REMOTE_OWNER_UNSUPPORTED" if remote_user else "WORKFLOW_REMOTE_UNAVAILABLE")


@pytest.mark.parametrize("peer", ["ordinary", "expansion", "missing", "interactive"])
def test_borrowed_remote_routine_uses_complete_admission_shape(harness, monkeypatch, peer):
    """Real routine/remote admission; only the external wire response is synthetic."""

    app, *_ = harness
    target = "agent:other:remote-node:a.aaaaaaaaaaaaaaaaaaaaaaaaaa"
    calls = []

    def wire_call(owner, method, fields):
        calls.append((owner, method, fields))
        if peer in ("missing", "interactive"):
            raise PacError(
                "WORKFLOW_REMOTE_ACTOR_NOT_FOUND" if peer == "missing" else "DISPATCH_ROLE_MISMATCH",
                "remote admission refused",
            )
        return {"ok": True, "features": ["pac-expansion-v1"] if peer == "expansion" else []}

    remote = RemoteWorkflow.__new__(RemoteWorkflow)
    remote.app = app
    remote.wire = SimpleNamespace(call=wire_call)
    spec = load_routine_text(yaml.safe_dump({
        "version": 2, "mode": "scheduled", "name": "remote-borrowed",
        "schedule": {"interval": "15m"}, "task": "work",
        "actor": target, "role": "execute",
        "on_task_timeout": {"action": "escalate", "escalate_to": "user:allen"},
    }), tier_launches=TIER_LAUNCHES)
    with monkeypatch.context() as patched:
        patched.setattr(app, "_remote_workflow", remote)
        if peer in ("missing", "interactive"):
            with pytest.raises(ipc_errors.DaemonRequestError) as failure:
                app._routine_admit(spec)
            assert failure.value.code == (
                "WORKFLOW_REMOTE_ACTOR_NOT_FOUND" if peer == "missing" else "DISPATCH_ROLE_MISMATCH"
            )
        else:
            app._routine_admit(spec)
    assert calls == [(target, "admit", {
        "owner": target, "role": "execute", "firstOutputEta": None, "humanGatesDeclared": False,
    })]
    if peer == "ordinary":
        with pytest.raises(PacError) as failure:
            remote.admit(SimpleNamespace(
                owner=target, role="plan", first_output_eta=None, human_gates=None, expands="slot",
            ))
        assert failure.value.code == "WORKFLOW_REMOTE_INVALID"
