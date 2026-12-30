"""Exercise daemon restore and message wake against the recording terminal host."""

from dataclasses import replace

import pytest

from mobe.core.app.composition.cells import cell_runtime
from mobe.core.app.composition.cells.wiring import _detach_cell_reconcile
from tests.daemon.application.actors.model_binding.test_managed_start import HARNESSES, pending, queue
from tests.support.members.model_binding import MODEL, Provider, select_model

from ..restart_world import SETTLE_SECONDS, World


@pytest.fixture
def managed_world(tmp_path_factory):
    worlds = []

    def make(harness):
        world = World(tmp_path_factory.mktemp("hc"), "writer", harness)
        worlds.append(world)
        return world

    yield make
    for world in worlds:
        world.close()


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("trigger", ["restart", "new-message"])
@pytest.mark.parametrize("bound", [False, True], ids=["no-model", "saved-model"])
def test_restore_and_message_wake_require_a_saved_model(managed_world, harness, trigger, bound):
    world = managed_world(harness)
    app = world.app
    app.desired_state.remove_harness(world.row.harness, world.row.name, world.row.member)
    app.desired_state.upsert_harness(replace(world.row, status="stopped", session_ref=None))
    app._start_runtime()
    app.model_provider = Provider()
    assert cell_runtime(app) is not None
    _detach_cell_reconcile(app)
    row = replace(world.row, status="running" if trigger == "restart" else "stopped", session_ref=None)
    if bound:
        saved = select_model(app, {"name": "writer"}, harness)
        row = replace(row, model=MODEL, model_binding={key: saved[key] for key in ("bindingRef", "bindingRevision")})
    if trigger == "restart":
        app.desired_state.remove_harness(world.row.harness, world.row.name, world.row.member)
    app.desired_state.upsert_harness(row)
    world.start_host()

    if trigger == "restart":
        message = queue(app, world.address)
        world.reopen()
        app = world.app
        app.model_provider = Provider()
        assert cell_runtime(app) is not None
        _detach_cell_reconcile(app)
        world.restart_daemon()
    else:
        world.restart_daemon()
        assert not world.starts(), world.measure("before the message")
        message = world.send("kept for the Agent")["deliveries"][0]["messageId"]

    started = world.wait(lambda: bool(world.starts()), seconds=15.0 if bound else SETTLE_SECONDS)
    seen = world.measure(trigger, message=message)
    assert pending(app, world.address) == [message], seen
    if bound:
        assert started and world.wait(world.running) and len(world.starts()) == 1, seen
    else:
        assert not started and not world.programs and not world.running(), seen
        [agent] = seen["agentList"]
        assert agent["restoreStatus"] == "waiting-for-model", seen
        assert agent["waitingForModel"] == [{"member": world.agent.uri}], seen
