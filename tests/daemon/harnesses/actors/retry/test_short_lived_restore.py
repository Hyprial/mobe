# Decision record (file header; no inline comments by repository rule):
# - KP-240 (t1rd 2026-12-07): the budget-zero test waits, per round, for the
#   runtime to launch a new process before it marks that one exited, under a
#   10 s wall-clock deadline. An exit is observed only when the process
#   owner's facts poll settles on its I/O worker, after reconcile returns; a
#   fixed ten reconciles with 1 ms sleeps gave each round about 10 ms of wall
#   time, so a slow poll re-marked the same process and the run counted 2 or
#   3 restarts. The restart count itself is no longer asserted: every round
#   must produce a new process or fail at the deadline.
# - #1761: a stop that meets a restart in flight reports an incomplete drain and
#   keeps its engine. The budget-zero test repeats the stop until it is complete.
"""A successful launch must not replenish the budget of a crash loop."""
import time

from mobe.kernel import HarnessLaunchSpec, ProcessLiveness, ProcessLivenessState
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime


class Process:
    running = True
    pid = None
    last_error = "startup exited"

    def stop(self):
        self.running = False

    def liveness(self):
        return ProcessLiveness(
            ProcessLivenessState.ALIVE if self.running else ProcessLivenessState.DEAD,
            observed=False,
        )


_DRAIN_LIMIT_SECONDS = 30.0


def _stop_until_drained(runtime: ManagedHarnessRuntime) -> None:
    """Repeat stop() until the runtime reports a complete drain (#1761, #1975).

    A stop that meets a restart in flight reports an incomplete drain and keeps
    its engine, so a single stop() is no promise that nothing is left running.
    The first stop() is unconditional: the runtime reports a complete drain
    before it has ever been asked to stop.  The limit is generous next to the
    runtime's own bounded stop work, and a drain that never completes fails here
    with the runtime's status instead of letting the test end with an engine
    still alive.
    """

    runtime.stop()
    deadline = time.monotonic() + _DRAIN_LIMIT_SECONDS
    while not runtime.drain_complete and time.monotonic() < deadline:
        time.sleep(0.01)
        runtime.stop()
    assert runtime.drain_complete, (
        f"the harness runtime did not drain within {_DRAIN_LIMIT_SECONDS:g}s: "
        f"{runtime.status()}"
    )


def test_short_lived_successes_stop_at_failure_budget(tmp_path):
    now = [0.0]
    processes = []

    class Launcher:
        def start(self, _spec):
            process = Process()
            processes.append(process)
            return process

    runtime = ManagedHarnessRuntime(
        Launcher(), clock=lambda: now[0], restart_backoff_seconds=1,
        failure_budget=3, orphan_state_path=tmp_path / "orphans.json",
    )
    try:
        runtime.start(HarnessLaunchSpec("pi", "offline", True))
        for _ in range(5):
            processes[-1].running = False
            # Let the asynchronous facts/stop/start operations settle via ticks.
            for _ in range(20):
                runtime.reconcile()
                now[0] += 0.2
                time.sleep(0.005)
        assert len(processes) == 3
        assert runtime.status()[0].get("state") == "failed"
        assert runtime.drain_failed_events() == ("pi:offline",)
    finally:
        _stop_until_drained(runtime)


def test_a_stable_run_does_not_count_its_exit_against_the_budget(tmp_path):
    """Negative arm: the fix must not turn every exit into a failure.

    With a budget of one, a run that proved stable for longer than the
    early-exit window may still exit (a normal stop/crash) without being
    reported failed -- the budget is for crash loops, not for long-lived
    workers that end.
    """

    now = [0.0]
    processes = []

    class Launcher:
        def start(self, _spec):
            process = Process()
            processes.append(process)
            return process

    runtime = ManagedHarnessRuntime(
        Launcher(), clock=lambda: now[0], restart_backoff_seconds=1,
        failure_budget=1, orphan_state_path=tmp_path / "orphans.json",
    )
    try:
        runtime.start(HarnessLaunchSpec("pi", "offline", True))
        # Prove the worker stable for longer than the early-exit window.
        for _ in range(20):
            runtime.reconcile()
            now[0] += 5.0
        assert runtime.status()[0].get("state") is None
        # Now it exits once after that stable run: not a crash-loop failure.
        processes[-1].running = False
        for _ in range(40):
            runtime.reconcile()
            now[0] += 0.2
            time.sleep(0.001)
        assert runtime.status()[0].get("state") != "failed"
        assert runtime.drain_failed_events() == ()
    finally:
        _stop_until_drained(runtime)


def test_budget_zero_keeps_the_infinite_retry_opt_in(tmp_path):
    """Negative arm: budget 0 still means "retry forever under backoff"."""

    now = [0.0]
    processes = []

    class Launcher:
        def start(self, _spec):
            process = Process()
            processes.append(process)
            return process

    runtime = ManagedHarnessRuntime(
        Launcher(), clock=lambda: now[0], restart_backoff_seconds=0,
        failure_budget=0, orphan_state_path=tmp_path / "orphans.json",
    )
    try:
        runtime.start(HarnessLaunchSpec("pi", "offline", True))
        for _ in range(6):
            exited = processes[-1]
            exited.running = False
            deadline = time.monotonic() + 10.0
            while processes[-1] is exited:
                assert time.monotonic() < deadline, "budget 0 must keep restarting"
                runtime.reconcile()
                now[0] += 0.2
                time.sleep(0.001)
        assert runtime.status()[0].get("state") != "failed"
        assert runtime.drain_failed_events() == ()
    finally:
        runtime.stop()
        deadline = time.monotonic() + 10.0
        while not runtime.drain_complete and time.monotonic() < deadline:
            time.sleep(0.01)
            runtime.stop()
