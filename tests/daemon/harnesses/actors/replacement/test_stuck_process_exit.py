"""How soon a new start is admitted after a stuck old process has ended (#2267).

The daemon event bridge, its orphan collection lane and the start request are
real.  The bridge gets the daemon's maintenance interval, one tick per second.
"""

import time

from mobe.core.app import DaemonEventBridge
from mobe.kernel import DaemonRequestError
from tests.daemon.application.ports.test_daemon_agent_sdk import FakeInbox, FakeTransport
from tests.daemon.harnesses.actors.replacement.test_failed_replacement import (
    _close_test_applications as _close_test_applications,
    real_rig as real_rig,
    rig as rig,
)
from tests.support.runtime.cell_delivery import AdmittingCellDelivery

TICK_SECONDS = 1.0


def _start_code(app):
    try:
        app.handle("agent.start", {"name": "worker", "harness": "pi"})
    except DaemonRequestError as error:
        return error.code
    return None


def test_agent_start_is_admitted_soon_after_the_stuck_process_ends(rig, tmp_path, actor_host):
    rig.begin(managed=True)
    rig.stop_failures[id(rig.old)] = 1000
    rig.refuse(rig.new, "did not stop")
    bridge = DaemonEventBridge(
        state_dir=tmp_path / "bridge", node_id="node-1", desired_state=rig.app.desired_state,
        transport=FakeTransport(), inbox=FakeInbox(), harnesses=rig.client,
        harness_actor_uri=lambda name: name, actor_host=actor_host, cell_delivery=AdmittingCellDelivery(),
    )
    rig.client._actor_host = actor_host
    bridge.start()
    try:
        bridge.on_timer()
        assert _start_code(rig.app) == "AGENT_ALREADY_RUNNING"
        rig.stop_failures.clear()
        rig.old.running = False
        ended = next_tick = time.monotonic()
        next_tick += TICK_SECONDS
        while (code := _start_code(rig.app)) == "AGENT_ALREADY_RUNNING":
            assert time.monotonic() - ended < 10 * TICK_SECONDS
            time.sleep(0.02)
            if time.monotonic() >= next_tick:
                bridge.on_timer()
                next_tick += TICK_SECONDS
        print(f"ADMITTED after {time.monotonic() - ended:.2f}s with {code}")
        assert time.monotonic() - ended < 5 * TICK_SECONDS
        assert not rig.old.running and len(rig.running) <= 1
    finally:
        bridge.stop()
