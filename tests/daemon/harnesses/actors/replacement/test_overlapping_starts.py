"""One start at a time may touch an old process, and a refused start leaves no trace (#2279)."""

from threading import Event, Thread

import pytest

from mobe.core.runtime.harness.actor.contracts import ProcessIdentity
from mobe.error.domain import DomainCommandError
from mobe.core.runtime.harness.runtime.ports import HarnessProcessStarted
from mobe.kernel import AdmissionResult, DaemonRequestError
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.actors.replacement.test_failed_replacement import (
    KEY,
    _bad,
    _close_test_applications as _close_test_applications,
    real_rig as real_rig,
    rig as rig,
)
from tests.support.agent_destroy import destroy_agent

BUSY = "previous start is still replacing the running process"


def _start(rig, spec, errors):
    def run():
        try:
            rig.run(spec)
        except (DomainCommandError, DaemonRequestError) as error:
            errors.append(error)

    thread = Thread(target=run, daemon=True)
    thread.start()
    return thread


def _reuse_the_pid(rig, monkeypatch):
    rig.record.identity = reused = ProcessIdentity(4242, "old-marker")
    rig.old.pid = 4242
    verdict = rig.harness._io._recorded_identity_verdict
    monkeypatch.setattr(
        rig.harness._io, "_recorded_identity_verdict",
        lambda identity: "reused" if identity == reused else verdict(identity),
    )


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_an_agent_whose_pid_another_program_has_can_be_stopped(rig, monkeypatch, managed):
    rig.begin(managed=managed)
    _reuse_the_pid(rig, monkeypatch)
    if managed:
        assert KEY in rig.app.handle("agent.stop", {"name": "worker"})["removed"]
    else:
        assert rig.client.remove("pi", "worker")
    rig.tick(1)
    wait_until(lambda: not rig.harness._late_processes, timeout=5)
    assert rig.record is None and not rig.stops


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_a_reused_pid_means_that_the_old_process_has_ended(rig, monkeypatch, managed):
    rig.begin(managed=managed)
    _reuse_the_pid(rig, monkeypatch)
    if managed:
        rig.run(rig.new)
    else:
        rig.refuse(rig.new, "PID_REUSED")
    assert rig.record.process is not rig.owned
    rig.run(rig.new)
    assert rig.record.usable_process.running and rig.record.spec == rig.new
    rig.tick(1)
    wait_until(lambda: not rig.harness._late_processes, timeout=5)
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


@pytest.mark.parametrize("full", [False, True], ids=["mailbox-free", "mailbox-full"])
@pytest.mark.parametrize("timeout", [30.0, 0.0], ids=["with-timer", "no-timer"])
@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_a_start_the_io_port_refuses_is_undone_at_once(rig, monkeypatch, managed, timeout, full):
    """The refusal is settled in the same turn: nothing is sent, so a full mailbox cannot lose or repeat it."""

    rig.begin(managed=managed)
    rig.settled()
    completed, handled, emitted = rig.harness._on_start_completed, [], []
    monkeypatch.setattr(
        rig.harness, "_on_start_completed", lambda event: handled.append(event.correlation_id) or completed(event)
    )
    admit = rig.harness._admit

    def admitted(command):
        if isinstance(command, HarnessProcessStarted):
            emitted.append(command)
            if full:
                return AdmissionResult.OVERLOADED
        return admit(command)

    monkeypatch.setattr(rig.harness, "_admit", admitted)
    monkeypatch.setattr(rig.harness, "_start_timeout_seconds", timeout)
    port, slots = rig.harness._io, 0
    while port._start_slots.acquire(blocking=False):
        slots += 1
    try:
        rig.refuse(rig.new, "overloaded")
        rig.owns_old()
        record, harness = rig.record, rig.harness
        assert record.usable_process is rig.owned and record.previous_run is None
        assert record.explicit_correlation_id is None
        assert not (harness._start_inflight or harness._start_threads or harness._lifecycle_ensure_io or harness._timers)
        assert rig.client.streaming_generations() == rig.generations
        assert not emitted and len(handled) == len(set(handled)) == (3 if managed else 1)
    finally:
        port._start_slots.release(slots)
        monkeypatch.setattr(rig.harness, "_admit", admit)
    rig.run(rig.new)
    assert rig.running == rig.processes[1:] and len(rig.processes) == 2


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_a_start_that_was_never_admitted_keeps_the_old_process(rig, monkeypatch, managed):
    rig.begin(managed=managed)
    rig.settled()
    with monkeypatch.context() as full:
        full.setattr(rig.harness, "_start_admission_width", 0)
        rig.refuse(rig.new, "start admission is full")
    rig.owns_old()
    rig.tick()
    rig.owns_old()
    assert not rig.stops and rig.record.usable_process is rig.owned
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


@pytest.mark.parametrize("stops", [False, True], ids=["still-running", "stopped-late"])
def test_a_job_that_ends_after_the_operation_deadline_still_decides(rig, monkeypatch, stops):
    rig.begin(managed=True)
    rig.hold_stop = Event()
    if not stops:
        rig.stop_failures[id(rig.old)] = 1000
    engine = rig.app._lifecycle_manager._effects_engine
    monkeypatch.setattr(engine, "_operation_deadline", 0.5)
    monkeypatch.setattr(engine, "_completion_timeout", 0.05)
    monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 0.1)
    errors = []
    thread = _start(rig, rig.new, errors)
    assert rig.stopping.wait(5)
    thread.join(1.5)
    assert rig.old.running and len(rig.harness._start_inflight) == 1
    rig.hold_stop.set()
    thread.join(20)
    assert not thread.is_alive() and len(errors) == 1
    rig.settled()
    if stops:
        wait_until(lambda: not rig.running, timeout=5)
        assert rig.record is None
    else:
        rig.owns_old()
        assert len(rig.processes) == 1


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
@pytest.mark.parametrize("phase", ["stopping", "launching", "refused-second"])
@pytest.mark.parametrize("action", ["stop", "delete"])
def test_stop_and_delete_work_while_a_replacement_is_open(rig, managed, phase, action):
    """A stop ends every process; a deletion is refused until the job has ended, and then works.

    The caller of a direct start that is stopped gets no answer before its own time limit.
    """

    rig.begin(managed=managed)
    hold = Event()
    if phase == "launching":
        rig.hold_launch, reached = hold, rig.launching
    else:
        rig.hold_stop, reached = hold, rig.stopping
    errors, ended = [], []
    first = _start(rig, rig.new, errors)
    assert reached.wait(5)
    if phase == "refused-second" and not managed:
        rig.refuse(rig.new, BUSY)

    def act():
        try:
            if action == "delete":
                destroy_agent(rig.app, "worker")
            elif managed:
                rig.app.handle("down", {"target": "worker"})
            else:
                rig.client.remove("pi", "worker")
            ended.append("done")
        except (DomainCommandError, DaemonRequestError) as error:
            ended.append(error.code)

    second = Thread(target=act)
    second.start()
    second.join(0.5)
    hold.set()
    second.join(20)
    assert not second.is_alive()
    if managed:
        first.join(20)
        assert not first.is_alive()
    rig.settled()
    if action == "delete":
        assert ended == ["LIFECYCLE_OPERATION_UNSETTLED"] and rig.sentinel.exists()
        ended.clear()
        act()
    assert ended == ["done"]
    rig.settled()
    wait_until(lambda: not rig.running, timeout=5)
    assert rig.record is None and rig.sentinel.exists() is (action == "stop")


@pytest.mark.parametrize("stop", [False, True], ids=["start-ended", "agent-stopped"])
def test_ending_a_replacement_that_is_being_saved_never_loses_the_running_process(rig, monkeypatch, stop):
    rig.begin(managed=True)
    rig.settled()
    actor, state = rig.harness, rig.app.desired_state
    apply, applying = state.apply_harness_lifecycle, Event()

    def apply_after_the_end(*args, **kwargs):
        if not applying.is_set():
            applying.set()
            wait_until(lambda: any(entry[1] for entry in tuple(actor._starts_being_applied.values())), timeout=10)
        return apply(*args, **kwargs)

    monkeypatch.setattr(state, "apply_harness_lifecycle", apply_after_the_end)
    errors = []
    thread = _start(rig, rig.new, errors)
    assert applying.wait(5)
    if stop:
        assert KEY in rig.app.handle("agent.stop", {"name": "worker"})["removed"]
    else:
        assert rig.client.end_unfinished_starts(("worker",), None, timeout=10) == ((KEY,), ())
    thread.join(10)
    assert not thread.is_alive() and len(errors) == 1 and len(rig.processes) == 1
    if stop:
        assert not rig.running and rig.record is None
    else:
        rig.owns_old()
    rig.run(rig.new)
    assert rig.running == rig.processes[1:] and len(rig.processes) == 2
