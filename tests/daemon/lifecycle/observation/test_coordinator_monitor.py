"""Exercise the live coordinator, not the retired legacy lifecycle runner."""

import time
from types import SimpleNamespace

from mobe.kernel import LifecycleTarget, HarnessLaunchSpec
from mobe.core.runtime.harness.actor.contracts import HarnessProjection, _Record
from mobe.core.app.correlation.correlation import CorrelationEventRouter
from mobe.core.app.lifecycle.lifecycle_coordinator import LifecycleCoordinator
from mobe.core.app.lifecycle_manager import LifecyclePorts


def test_a_failing_recovery_pass_keeps_the_coordinator_running(tmp_path, monkeypatch, actor_host):
    port = SimpleNamespace()
    coordinator = LifecycleCoordinator(
        tmp_path / "lifecycle.sqlite3", LifecyclePorts(port, port, port),
        CorrelationEventRouter(), observation_host_id="test-host",
        actor_host=actor_host,
    )
    projection = HarnessProjection()
    process = SimpleNamespace(running=True)
    record = _Record(HarnessLaunchSpec(harness="pi", name="child", headless=True), process=process)
    projection.publish({"pi:child": record}, 1)
    child = projection.lifecycle_observations
    target = LifecycleTarget("test-host", "harness.lifecycle", "canonical/child-incarnation")
    child.bind(target, "pi:child", record.incarnation)
    reader = coordinator.lifecycle_observations.reader
    before = reader.snapshot(coordinator.lifecycle_target)
    assert before.state == "running"
    subscription = reader.open(coordinator.lifecycle_target)

    def crash():
        raise RuntimeError("injected recovery failure")

    try:
        monkeypatch.setattr(coordinator._store, "pending", crash)
        deadline = time.monotonic() + 3
        while coordinator.last_error is None:
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert coordinator._recover_thread.is_alive() and not coordinator.crashed
        batch = reader.observe(coordinator.lifecycle_target, epoch=before.epoch,
                               after_revision=before.revision)
        assert batch.current.state == "running" and batch.current.available
        assert not batch.events
        assert child.reader.snapshot(target).state == "running"
        assert process.running
    finally:
        assert coordinator.drain(3)
    assert reader.observe(coordinator.lifecycle_target,
                          observer_id=subscription.observer_id).status == "closed"
    assert child.reader.snapshot(target).state == "running"
