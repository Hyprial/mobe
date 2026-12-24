"""Work that mobe hands out runs in a terminal Agent, from the start to the result (#2469).

The registry, the lifecycle actor, the harness runtime, the graph store and
the command handlers are real.  Only the program is synthetic: the launcher
records what it was asked to start and returns a process that carries a member
session, as the terminal connector does.  A green run therefore says nothing
about a real terminal start.

The result always comes from the Agent's own command.  Nothing here reads
whether the program is busy or how often it stopped working.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
import yaml

from mobe.core.app.application.actors.stored_agent_uris import resolve_routine_target
from mobe.core.app.application.ports import RoutineRuntimeDeps
from mobe.core.app.daemon_wiring.routines import routine_runtime_factory
from mobe.core.domain.pac.actors.coordinator import ActorCoordinator, FileLaunchResolver
from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.kernel import DaemonRequestError
from tests.daemon.cells.observability.mount.test_mount import Process
from tests.daemon.cells.observability.mount.test_mount import composed as composed
from tests.support.identity.cell_runtime import registry_cell_runtime
from tests.support.pac import load_authored_workflow

SESSION = "terminal-member-session"
LAUNCH = {"harness": "pi", "provider": "zai-coding-cn", "model": "glm-5.3-flash"}


class _Sender:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    def send(self, **message):
        self.sent.append(message)
        return message["idempotency_key"]


@pytest.fixture
def world(composed):
    app, launcher, *_rest = composed
    registry_cell_runtime(app)
    app._restore_done.set()
    specs = []

    def start(spec):
        specs.append(spec)
        process = Process()
        process.worker_channel = SimpleNamespace(session_ref=SESSION)
        launcher.processes.append(process)
        return process

    launcher.start = start
    sender = _Sender()
    service = GraphWorkflowService(
        state_dir=app.state_dir, owner=app.owner, machine=app.node_id, sender=sender,
        admit=app._workflow_admit, agent_reader=app.agents.current, start_thread=False,
        load_authored=load_authored_workflow,
    )
    app._workflow_service = service
    try:
        yield SimpleNamespace(app=app, specs=specs, processes=launcher.processes,
                              sender=sender, service=service)
    finally:
        app._workflow_service = None
        assert service.close()


def _complete(app, agent, graph_id, **extra):
    return app.handle("workflow.complete", {
        "actor": agent.uri, "sessionRef": SESSION, "graphId": graph_id, "nodeId": "work",
        "reasonRef": "test:done", **extra,
    }, _trusted_message_origin="ipc")


def _wait_for(read, timeout: float = 10.0):
    deadline = time.monotonic() + timeout
    while not (value := read()):
        assert time.monotonic() < deadline, "condition did not become true"
        time.sleep(0.01)
    return value


def test_a_workflow_worker_does_its_task_in_a_terminal_and_is_then_reclaimed(world, tmp_path):
    app, service = world.app, world.service
    graph_id = service.start(
        yaml_text=yaml.safe_dump({"version": 2, "name": "terminal-worker", "nodes": [
            {"id": "work", "task": "do the work", "launch": LAUNCH},
        ]}),
        sender=f"user:{app.owner}", operation_key="terminal-worker",
    )["graphId"]
    store = PacGraphStore(service.database)
    try:
        coordinator = ActorCoordinator(store, DaemonActorRuntime(app), daemon_epoch="epoch",
                                       resolver=FileLaunchResolver(tmp_path))
        coordinator.reconcile_all()
        [spec] = world.specs
        assert spec.headless is False
        [receipt] = store.workflow_worker_receipts(graph_id)
        agent = app.agents.require(receipt["actor_name"])
        assert app._agent_liveness.binding(agent.uri).runtime == "interactive"

        service._tick()
        [node] = service.status(run_id=graph_id)["nodes"]
        assert node["state"] == "requested"
        assert [item["recipient"] for item in world.sender.sent
                if "do the work" in item["text"]] == [node["owner"]]

        assert _complete(app, agent, graph_id, requestId=node["requestId"])["ok"] is True
        service._tick()
        coordinator.reconcile_all()

        assert service.status(run_id=graph_id)["nodes"][0]["state"] == "completed"
        [intent] = store.workflow_worker_cleanup_intents(graph_id)
        assert intent["state"] == "complete"
        [process] = world.processes
        assert process.running is False
    finally:
        store.close()


def test_an_existing_terminal_agent_executes_a_task_and_keeps_running(world, tmp_path):
    app, service = world.app, world.service
    app._ipc_lifecycle_start("lifecycle.start", {
        "provider": "pi", "name": "helper", "headless": False,
        "modelProvider": LAUNCH["provider"], "model": LAUNCH["model"],
    })
    agent = app.agents.require("helper")
    assert agent.capabilities["interactive"] is True
    graph_id = service.start(
        yaml_text=yaml.safe_dump({"version": 2, "name": "borrowed-terminal", "nodes": [
            {"id": "work", "task": "do the work", "owner": agent.uri, "role": "execute"},
        ]}),
        sender=f"user:{app.owner}", operation_key="borrowed-terminal",
    )["graphId"]
    service._tick()
    [node] = service.status(run_id=graph_id)["nodes"]
    assert [item["recipient"] for item in world.sender.sent
            if "do the work" in item["text"]] == [agent.uri]

    assert _complete(app, agent, graph_id, requestId=node["requestId"])["ok"] is True
    service._tick()
    store = PacGraphStore(service.database)
    try:
        ActorCoordinator(store, DaemonActorRuntime(app), daemon_epoch="epoch",
                         resolver=FileLaunchResolver(tmp_path)).reconcile_all()
    finally:
        store.close()

    assert service.status(run_id=graph_id)["nodes"][0]["state"] == "completed"
    [process] = world.processes
    assert process.running is True


@pytest.fixture
def routine(world):
    app = world.app
    clock, delivered = [1_000_000], []

    def deliver(**message):
        delivered.append(message)
        return True

    runtime = routine_runtime_factory(RoutineRuntimeDeps(
        state_dir=app.state_dir, mobe_home=app.mobe_home, owner=app.owner, logger=None,
        alarm=SimpleNamespace(escalate=lambda **_kwargs: None),
        deliver_task=deliver, clock_ms=lambda: clock[0],
        resolve_principal=app._resolve_routine_principal,
        resolve_routine_target=lambda name, target: resolve_routine_target(app, name, target),
        migrate_address=app._migrate_stored_routine_address, workflow_service=world.service,
        binding_key=app._routine_binding_key,
    ))
    app._routine_service = runtime.service
    service = runtime.service.service
    try:
        yield SimpleNamespace(service=service, clock=clock, delivered=delivered)
    finally:
        app._routine_service = None
        service.close()


def test_a_routine_hands_its_task_to_its_own_terminal_agent_and_gets_the_result(world, routine):
    app = world.app
    routine.service.add(yaml_text=yaml.safe_dump({
        "version": 2, "mode": "scheduled", "name": "coordinate",
        "schedule": {"interval": "1m"}, "task": "one scheduled task",
        "produces": f"agent:{app.owner}:{app.node_id}:worker", "launch": LAUNCH,
        "role": "dispatch",
        "on_task_timeout": {"action": "escalate", "escalate_to": f"user:{app.owner}"},
    }), owner=f"user:{app.owner}", enabled=True)
    started = app._ensure_routine_coordinator(
        routine.service.status(name="coordinate"), recovering=False)
    [spec] = world.specs
    assert spec.headless is False
    agent = app.agents.require("worker")
    assert started["actor"] == agent.uri

    routine.clock[0] += 60_000
    routine.service.submit_timer()
    [message] = _wait_for(lambda: routine.delivered)
    assert message["target"] == agent.uri
    assert "one scheduled task" in message["text"]
    graph_id = message["text"].split("mobe workflow complete ")[1].split()[0]

    assert _complete(app, agent, graph_id)["ok"] is True
    store = PacGraphStore(world.service.database)
    try:
        assert store.node(graph_id, "work").flag
    finally:
        store.close()
    again = app._ensure_routine_coordinator(
        routine.service.status(name="coordinate"), recovering=True)
    assert again == {"actor": agent.uri, "restored": True, "changed": False}
    assert len(world.specs) == 1


def test_a_routine_does_not_guess_who_its_agent_is(world, routine):
    app = world.app
    target = f"agent:{app.owner}:{app.node_id}:worker"
    routine.service.add(yaml_text=yaml.safe_dump({
        "version": 2, "mode": "scheduled", "name": "coordinate",
        "schedule": {"interval": "1m"}, "task": "one scheduled task",
        "produces": target, "launch": LAUNCH, "role": "dispatch",
        "on_task_timeout": {"action": "escalate", "escalate_to": f"user:{app.owner}"},
    }), owner=f"user:{app.owner}", enabled=False)
    app._ensure_routine_coordinator(
        routine.service.status(name="coordinate"), recovering=False)
    agent = app.agents.require("worker")
    assert resolve_routine_target(app, "coordinate", target) == agent.uri

    app._agent_liveness.release(agent.uri)
    app._agent_liveness.bind(agent.uri, harness="pi", runtime="interactive")
    with pytest.raises(DaemonRequestError) as refused:
        resolve_routine_target(app, "coordinate", target)
    assert refused.value.code == "ROUTINE_COORDINATOR_IDENTITY_MISMATCH"
