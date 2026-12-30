from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mobe.core.runtime.ports import HarnessDelivery
from mobe.core.app.composition import AgentIdentityProjectionView
from mobe.core.domain.cells.kinds.agent.actor.ports import AgentProjection
from mobe.core.runtime.harness.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.actor.facade import HarnessRuntimeFacade
from mobe.kernel import HarnessLaunchSpec

from ..support import _Process, _envelope, _steer_envelope, _wait_for


def _agent(name, entity):
    return AgentProjection(
        version=1, actor=name, owner="op", machine="node",
        uri=f"agent:op:node:{name}", entity_token=entity * 32,
    )


class _ProcessWithQueue(_Process):
    dispatch_ready = True

    def __init__(self, steered, key):
        super().__init__()
        self.enqueued = []
        self.steered = steered
        self.key = key

    def enqueue(self, delivery):
        self.enqueued.append(delivery)
        return True

    def drain_results(self):
        return ()

    def interrupt(self, delivery_id, *, timeout=1.0):
        return True

    def steer(self, delivery_id, *, timeout=5.0):
        self.steered.append((self.key, delivery_id))
        return True


class _Launcher:
    def __init__(self):
        self.processes = {}
        self.steered = []

    def start(self, spec):
        key = spec.name, spec.member
        process = _ProcessWithQueue(self.steered, key)
        self.processes[key] = process
        return process


@pytest.fixture
def workers():
    agent = _agent("handoff", "a")
    other = _agent("harness", "b")
    by_name = {a.actor: a for a in (agent, other)}
    directory = SimpleNamespace(
        read_agent=lambda value: next(
            (a for a in by_name.values() if value in (a.actor, a.uri, a.agent_id)), None
        ),
        read_binding_key=lambda _: (1, "jev", "headless", None),
    )
    launcher = _Launcher()
    identity = AgentIdentityProjectionView(SimpleNamespace(agent=directory))
    actor = HarnessRuntimeActor(launcher, agent_identity=identity, restart_backoff_seconds=0, actor_host_fallback=standalone_actor_host_registry, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    runtime = HarnessRuntimeFacade(actor, reply_timeout=5.0)
    try:
        for backend, name, member in (
            ("codex", "harness", None),
            ("jev", "handoff", "harness-2"),
            ("jev", "handoff", "harness"),
            ("jev", "handoff", None),
        ):
            assert runtime.start(HarnessLaunchSpec(backend, name, True, member=member))
        _wait_for(lambda: len([r for r in actor._records.values() if r.process is not None]) == 4)
        yield runtime, launcher, agent, by_name
    finally:
        runtime.stop(2.0)


def _command(agent, member, *, steer=False):
    delivery = HarnessDelivery("question", "conversation", "sender", agent.uri, "work")
    command = _steer_envelope(member, "question") if steer else _envelope(delivery, member=member)
    return replace(command, stamp=replace(command.stamp, cell_id=agent.cell_id))


@pytest.mark.parametrize("member", ["harness", "harness-2", "self"])
def test_dispatch_targets_the_named_member_in_the_admitting_cell(workers, member):
    runtime, launcher, agent, _ = workers
    expected = ("handoff", "handoff" if member == "self" else member)
    command = _command(agent, agent.uri if member == "self" else member)
    assert runtime.dispatch(command)
    assert {k: p.enqueued for k, p in launcher.processes.items() if p.enqueued} == {expected: [command.input]}


def test_steer_does_not_target_an_unrelated_agent_with_the_same_name(workers):
    runtime, launcher, agent, _ = workers
    assert runtime.steer(_command(agent, "harness", steer=True))
    assert launcher.steered == [(("handoff", "harness"), "question")]


@pytest.mark.parametrize("case", ["not-ready", "foreign", "replaced", "absent"])
def test_no_sibling_or_global_name_fallback(workers, case):
    runtime, launcher, agent, by_name = workers
    member = "harness"
    if case == "not-ready":
        launcher.processes[("handoff", member)].dispatch_ready = False
        runtime.reconcile()
        _wait_for(lambda: any(
            r.spec.name == agent.actor and r.spec.member == member and not r.process.dispatch_ready
            for r in runtime._actor._records.values()
        ))
    if case == "foreign":
        member = by_name["harness"].uri
    if case == "replaced":
        by_name[agent.actor] = _agent(agent.actor, "c")
    if case == "absent":
        del by_name[agent.actor]
    assert not runtime.dispatch(_command(agent, member))
    assert not any(p.enqueued for p in launcher.processes.values())

def test_a_recreated_cell_cannot_deliver_to_a_previous_process(workers):
    runtime, launcher, agent, by_name = workers
    replacement = _agent(agent.actor, "c")
    by_name[agent.actor] = replacement
    assert not runtime.dispatch(_command(replacement, "harness"))
    assert not runtime.steer(_command(replacement, "harness", steer=True))
    assert not any(p.enqueued for p in launcher.processes.values())
    assert launcher.steered == []

def test_reply_projection_reads_only_the_live_members_current_turn(actor_host, request):
    from mobe.core.app.processes.process_owner import own_process
    from mobe.core.runtime.harness.actor.contracts import HarnessProjection, _Record
    from mobe.core.runtime.harness.streaming.base import BaseTurnProcess

    class Process(_ProcessWithQueue, BaseTurnProcess):
        running = True
        worker_channel = SimpleNamespace(session_ref="ref")
        _turn_runtime = SimpleNamespace(read_in_flight=lambda: active)

    projection = HarnessProjection()
    raw = Process([], "front")
    owned = own_process(raw, actor_host=actor_host)
    request.addfinalizer(owned.stop)
    record = _Record(
        HarnessLaunchSpec("pi", "worker", True, member="front"),
        process=owned, delivery_member=("cell", "front"), generation=1,
    )
    projection.publish({"pi:front": record}, 1)
    active = None
    read = projection.read_active_delivery_ids
    assert not read("cell", "front", "ref")
    active = HarnessDelivery("q1", "dm", "sender", "agent", "message", message_ids=("q1", "q2"))
    assert read("cell", "front", "ref") == ("q1", "q2")
    assert not read("cell", "other", "ref")
    assert not read("other", "front", "ref")
    assert not read("cell", "front", "stale")

    def restart():
        projection.publish({"pi:front": replace(record, generation=2)}, 2)
        return active

    raw._turn_runtime = SimpleNamespace(read_in_flight=restart)
    assert not read("cell", "front", "ref")
