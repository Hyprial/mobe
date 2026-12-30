"""Work that mobe hands out runs in a terminal Agent, from the start to the result (#2469).

The registry, the lifecycle actor, the harness runtime, the graph store and
the command handlers are real.  Only the program is synthetic: the launcher
records what it was asked to start and returns a process that carries a member
session, as the terminal connector does.  A green run therefore says nothing
about a real terminal start.

The result always comes from the Agent's own command.  Nothing here reads
whether the program is busy or how often it stopped working.

``capabilities.interactive`` is false for every Agent (#2464), so the binding
is what shows that the program runs in a terminal.  Saving a model writes the
Agent's cell, so that case has the real cell runtime over a local OrgFS.
"""

from __future__ import annotations

import re
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
import yaml

from mobe.core.app.application.actors.stored_agent_uris import resolve_routine_target
from mobe.core.app.application.ports import RoutineRuntimeDeps
from mobe.core.app.composition.cells.agents import attach_agent_cells
from mobe.core.app.daemon_wiring.routines import routine_runtime_factory
from mobe.core.domain.pac.actors.coordinator import ActorCoordinator, FileLaunchResolver
from mobe.core.domain.pac.actors.daemon import DaemonActorRuntime
from mobe.core.domain.pac.storage.store import PacGraphStore
from mobe.core.domain.pac.workflows.runtime import GraphWorkflowService
from mobe.core.runtime.harness.runtime.launcher import _interactive_key_refusal
from mobe.kernel import DaemonRequestError
from tests.daemon.application.actors.model_configuration.test_gateway import Provider
from tests.daemon.cells.observability.mount.test_mount import Process
from tests.daemon.cells.observability.mount.test_mount import composed as composed
from tests.daemon.cells.runtime.cell_runtime_support import org_fs
from tests.daemon.cells.runtime.cell_runtime_support import runtime as local_cell_runtime
from tests.support.pac import load_authored_workflow

SESSION = "terminal-member-session"
LAUNCH = {"harness": "pi", "model": "group/work"}


class _Sender:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    def send(self, **message):
        self.sent.append(message)
        return message["idempotency_key"]


@pytest.fixture
def world(composed, tmp_path, monkeypatch):
    app, launcher, *_rest = composed
    _real_cells(app, tmp_path, monkeypatch)
    app.model_provider = Provider()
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
    app._inbox = SimpleNamespace(pending_messages=lambda _actor: ())
    app._presence = SimpleNamespace(online_actors=lambda: ())
    try:
        yield SimpleNamespace(app=app, launcher=launcher, specs=specs, processes=launcher.processes,
                              sender=sender, service=service)
    finally:
        app._workflow_service = app._inbox = app._presence = None
        assert service.close()


def _complete(app, agent, message):
    """Call the tool with the arguments the message carries, as the Agent's own session."""

    text = message["text"]
    graph_id, node_id, request_id = re.search(
        r"Complete explicitly: call the workflow_complete tool with "
        r"graphId (\S+), nodeId (\S+), requestId (\S+) and reasonRef", text).groups()
    assert text.index("workflow_fail tool") < text.index("mobe workflow ")
    return app.handle("workflow.complete", {
        "actor": agent.uri, "sessionRef": SESSION, "graphId": graph_id, "nodeId": node_id,
        "requestId": request_id, "reasonRef": "test:done",
    }, _trusted_message_origin="ipc")


def _task_messages(world, task):
    return [item for item in world.sender.sent if task in item["text"]]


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
        [message] = _task_messages(world, "do the work")
        assert message["recipient"] == agent.uri

        assert _complete(app, agent, message)["ok"] is True
        service._tick()
        coordinator.reconcile_all()

        assert service.status(run_id=graph_id)["nodes"][0]["state"] == "done"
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
        "model": LAUNCH["model"],
    })
    agent = app.agents.require("helper")
    assert agent.capabilities["interactive"] is False
    assert app._agent_liveness.binding(agent.uri).runtime == "interactive"
    graph_id = service.start(
        yaml_text=yaml.safe_dump({"version": 2, "name": "borrowed-terminal", "nodes": [
            {"id": "work", "task": "do the work", "owner": agent.uri, "role": "execute"},
        ]}),
        sender=f"user:{app.owner}", operation_key="borrowed-terminal",
    )["graphId"]
    service._tick()
    [message] = _task_messages(world, "do the work")
    assert message["recipient"] == agent.uri

    assert _complete(app, agent, message)["ok"] is True
    service._tick()
    store = PacGraphStore(service.database)
    try:
        ActorCoordinator(store, DaemonActorRuntime(app), daemon_epoch="epoch",
                         resolver=FileLaunchResolver(tmp_path)).reconcile_all()
    finally:
        store.close()

    assert service.status(run_id=graph_id)["nodes"][0]["state"] == "done"
    [process] = world.processes
    assert process.running is True


@pytest.fixture
def routine(world):
    app = world.app
    clock = [1_000_000]

    def deliver(**_message):
        raise AssertionError("a routine sends its task through the workflow service")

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
        yield SimpleNamespace(service=service, clock=clock)
    finally:
        app._routine_service = None
        service.close()


def _start_routine(world, routine, *, enabled, launch=LAUNCH):
    app = world.app
    target = f"agent:{app.owner}:{app.node_id}:worker"
    routine.service.add(yaml_text=yaml.safe_dump({
        "version": 2, "mode": "scheduled", "name": "coordinate",
        "schedule": {"interval": "1m"}, "task": "one scheduled task",
        "produces": target, "launch": launch, "role": "dispatch",
        "on_task_timeout": {"action": "escalate", "escalate_to": f"user:{app.owner}"},
    }), owner=f"user:{app.owner}", enabled=enabled)
    started = app._ensure_routine_coordinator(
        routine.service.status(name="coordinate"), recovering=False)
    agent = app.agents.require("worker")
    assert started["actor"] == agent.uri
    return target, agent


def test_a_routine_hands_its_task_to_its_own_terminal_agent_and_gets_the_result(world, routine):
    app = world.app
    _target, agent = _start_routine(world, routine, enabled=True)
    [spec] = world.specs
    assert spec.headless is False

    def dispatched():
        world.service._tick()
        return _task_messages(world, "one scheduled task")

    routine.clock[0] += 60_000
    routine.service.submit_timer()
    [message] = _wait_for(dispatched)
    assert message["recipient"] == agent.uri

    assert _complete(app, agent, message)["ok"] is True
    graph_id = message["text"].split("Graph: ")[1].split(";")[0]
    world.service._tick()
    assert world.service.status(run_id=graph_id)["nodes"][0]["state"] == "done"
    again = app._ensure_routine_coordinator(
        routine.service.status(name="coordinate"), recovering=True)
    assert again == {"actor": agent.uri, "restored": True, "changed": False}
    assert len(world.specs) == 1


def test_a_routine_keeps_the_address_of_its_agent_after_the_program_ended(world, routine):
    target, agent = _start_routine(world, routine, enabled=False)
    world.processes[0].running = False
    assert resolve_routine_target(world.app, "coordinate", target) == agent.uri


@pytest.mark.parametrize("fault", ["new-binding", "foreign-marker", "missing-marker", "removed"])
def test_a_routine_does_not_guess_who_its_agent_is(world, routine, fault):
    app = world.app
    target, agent = _start_routine(world, routine, enabled=False)
    assert resolve_routine_target(app, "coordinate", target) == agent.uri

    if fault == "new-binding":
        app._agent_liveness.release(agent.uri)
        app._agent_liveness.bind(agent.uri, harness="pi", runtime="interactive")
    elif fault == "removed":
        app._harnesses.actor.projection.publish({}, 100)
    else:
        spec = app.desired_state.harness_spec("worker")
        app.desired_state.upsert_harness(replace(
            spec, nickname="routine:other" if fault == "foreign-marker" else None))
    with pytest.raises(DaemonRequestError) as refused:
        resolve_routine_target(app, "coordinate", target)
    assert refused.value.code == "ROUTINE_COORDINATOR_IDENTITY_MISMATCH"


def _real_cells(app, tmp_path, monkeypatch):
    fs, _ = org_fs(f"user:{app.owner}")
    monkeypatch.setattr(app, "_require_orgfs_runtime", lambda: SimpleNamespace(facade=fs))
    app._cell_runtime, _ = local_cell_runtime(tmp_path, fs)
    app._agent_cell_registrar = attach_agent_cells(app, app._cell_runtime)
    app._agent_cells_detach = app._agent_cell_registrar.detach


def test_a_routine_starts_an_agent_with_a_saved_model(world, routine):
    app = world.app
    app.handle("agent.create", {"name": "worker", "harness": "pi"})
    status = app.handle("agent.model.status", {"name": "worker"}, _trusted_message_origin="ipc")
    saved = app.handle("agent.model.configure", {
        "name": "worker", "operationId": "configure-worker",
        "expectedCellRevision": status["cell"]["revision"], "expectedBindingRevision": 0,
        "configuration": {"harness": "pi", "model": "group/work"},
    }, _trusted_message_origin="ipc")
    _start_routine(world, routine, enabled=False, launch={"harness": "pi", "model": "group/work"})
    [spec] = world.specs
    assert (spec.headless, spec.model) == (False, "group/work")
    assert spec.model_binding["bindingRevision"] == 1
    assert spec.model_binding["bindingRef"] == saved["binding"]["bindingRef"]


@pytest.mark.parametrize("moment", ["added", "after-restart"])
def test_a_routine_says_at_once_that_its_agent_uses_a_saved_key(
    world, routine, monkeypatch, moment
):
    app = world.app
    if moment == "after-restart":
        target, _agent = _start_routine(world, routine, enabled=False)
        spec = app.desired_state.harness_spec("worker")
        app.desired_state.upsert_harness(replace(spec, model_binding=None))
        app._harnesses.actor.projection.publish({}, 100)
    model_key = SimpleNamespace(logical_launch_purpose=lambda: "model")
    monkeypatch.setattr(app._agent_registry, "secret_inventory", lambda *_args, **_kwargs: (model_key,))
    if moment == "added":
        app.agents.create("worker")
        app._agent_cell_registrar.settle("worker")

        def refuse(spec):
            raise _interactive_key_refusal(spec)

        monkeypatch.setattr(world.launcher, "start", refuse)
    with pytest.raises(DaemonRequestError) as refused:
        if moment == "added":
            _start_routine(world, routine, enabled=False)
        else:
            resolve_routine_target(app, "coordinate", target)
    assert refused.value.code == "ROUTINE_COORDINATOR_UNAVAILABLE"
    assert "saved key" in str(refused.value) and "Magpie" in str(refused.value)
    assert len(world.specs) == (1 if moment == "after-restart" else 0)
