"""One start at a time may touch an old process, and a refused start leaves no trace (#2279)."""

from threading import Event, Thread

import pytest

from mobe.core.runtime.harness.actor.contracts import ProcessIdentity
from mobe.error.domain import DomainCommandError
from mobe.kernel import DaemonRequestError
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.actors.replacement.test_failed_replacement import (
    _bad,
    _close_test_applications as _close_test_applications,
    real_rig as real_rig,
    rig as rig,
)

BUSY = "previous start is still replacing the running process"


def _start(rig, spec, errors):
    def run():
        try:
            rig.run(spec)
        except (DomainCommandError, DaemonRequestError) as error:
            errors.append(error)

    thread = Thread(target=run)
    thread.start()
    return thread


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_a_reused_pid_means_that_the_old_process_has_ended(rig, monkeypatch, managed):
    rig.begin(managed=managed)
    rig.record.identity = reused = ProcessIdentity(4242, "old-marker")
    verdict = rig.harness._io._recorded_identity_verdict
    monkeypatch.setattr(
        rig.harness._io, "_recorded_identity_verdict",
        lambda identity: "reused" if identity == reused else verdict(identity),
    )
    if managed:
        rig.run(rig.new)
    else:
        rig.refuse(rig.new, "PID_REUSED")
    assert rig.record.process is not rig.owned
    rig.run(rig.new)
    assert rig.record.usable_process.running and rig.record.spec == rig.new
    assert not rig.stops and len(rig.processes) == 2


@pytest.mark.parametrize("timed_out", [False, True], ids=["running", "timed-out"])
@pytest.mark.parametrize("late", ["still-running", "launch-fails"])
@pytest.mark.parametrize("trigger", ["missing-cwd", "good"])
def test_a_second_start_cannot_hide_the_result_of_the_first(rig, timed_out, late, trigger):
    rig.begin()
    rig.hold_stop = Event()
    if late == "still-running":
        rig.stop_failures[id(rig.old)] = 1000
    else:
        rig.launch_error = RuntimeError("injected launch failure")
    errors = []
    if timed_out:
        rig.timed_out_start(rig.new)
    else:
        first = _start(rig, rig.new, errors)
    assert rig.stopping.wait(5)
    second = _bad(rig, "missing-cwd")[0] if trigger == "missing-cwd" else rig.new
    rig.refuse(second, BUSY)
    assert rig.record.usable_process is None and len(rig.harness._start_inflight) == 1
    rig.hold_stop.set()
    rig.settled()
    if not timed_out:
        first.join(5)
        assert not first.is_alive() and len(errors) == 1
    if late == "still-running":
        rig.owns_old()
        assert rig.record.usable_process is None and not rig.client.streaming_actors()
        assert rig.client.reconcile_session_refs() == {}
        return
    assert not rig.old.running and rig.record.process is not rig.owned and not rig.record.early_exits
    rig.launch_error = None
    rig.restarted_once(rig.spec if timed_out else rig.new)


@pytest.mark.parametrize("stops", [False, True], ids=["still-running", "stopped-late"])
def test_a_slow_managed_start_keeps_waiting_for_its_only_job(rig, monkeypatch, stops):
    rig.begin(managed=True)
    rig.hold_stop = Event()
    if not stops:
        rig.stop_failures[id(rig.old)] = 1000
    monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 0.1)
    errors = []
    thread = _start(rig, rig.new, errors)
    assert rig.stopping.wait(5)
    wait_until(lambda: not rig.harness._timers, timeout=5)
    for _ in range(5):
        rig.tick(1)
        thread.join(0.1)
        assert thread.is_alive() and len(rig.harness._start_inflight) == 1 and rig.old.running
    rig.hold_stop.set()
    thread.join(10)
    assert not thread.is_alive() and len(errors) == (0 if stops else 1)
    rig.settled()
    if stops:
        assert rig.running == rig.processes[1:] and len(rig.processes) == 2 and rig.record.spec == rig.new
    else:
        rig.owns_old()
        assert len(rig.processes) == 1


@pytest.mark.parametrize("timeout", [30.0, 0.0], ids=["with-timer", "no-timer"])
@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_a_start_the_io_port_refuses_is_undone_at_once(rig, monkeypatch, managed, timeout):
    rig.begin(managed=managed)
    rig.settled()
    monkeypatch.setattr(rig.harness, "_start_timeout_seconds", timeout)
    port, slots = rig.harness._io, 0
    while port._slots.acquire(blocking=False):
        slots += 1
    try:
        rig.refuse(rig.new, "overloaded")
        rig.owns_old()
        record, harness = rig.record, rig.harness
        assert record.usable_process is rig.owned and record.previous_run is None
        assert record.explicit_correlation_id is None
        assert not (harness._start_inflight or harness._start_keys or harness._lifecycle_ensure_io or harness._timers)
        assert rig.client.streaming_generations() == rig.generations
    finally:
        port._slots.release(slots)
    rig.run(rig.new)
    assert rig.running == rig.processes[1:] and len(rig.processes) == 2


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_starting_the_running_configuration_clears_the_old_error(rig, managed):
    rig.begin(managed=managed)
    rig.refuse(*_bad(rig, "missing-cwd"))
    assert "cwd does not exist" in rig.row["error"]
    rig.run(rig.spec)
    rig.owns_old()
    assert "error" not in rig.row and len(rig.processes) == 1
