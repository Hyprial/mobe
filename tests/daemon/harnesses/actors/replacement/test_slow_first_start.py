"""A launcher call that has not ended may have started its program: nothing launches again (#2729).

Every launch starts a real child at once and answers only when it may, as a slow start does.
The tests count launcher calls and living children.
"""

import subprocess
import sys
from threading import Event, Thread

import pytest

from mobe.core.app.application.actors import lifecycle_ops
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.error.domain import DomainCommandError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ProcessLiveness, ProcessLivenessState
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

KEY = "pi:worker"
OPEN = f"The last start of {KEY} has not ended yet"


class _Slow:
    def __init__(self, app, launcher, monkeypatch):
        self.app, self.client, self.harness = app, app._harnesses, app._harnesses.actor
        self.children, self.errors, self.fails = [], [], 0
        self.entered, self.answer = Event(), Event()
        self.launch = launcher.start
        monkeypatch.setattr(launcher, "start", self.start)
        monkeypatch.setattr(self.harness, "_restart_backoff_seconds", 0.0)
        app.handle("agent.create", {"name": "worker"})
        self.spec = HarnessLaunchSpec("pi", "worker", True, cwd=app.test_workspace)

    def start(self, spec):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.children.append(child)
        self.entered.set()
        assert self.answer.wait(30)
        if self.fails:
            self.fails -= 1
            self.end(child)
            raise RuntimeError("injected start failure")
        process = self.launch(spec)

        def stop():
            self.end(child)
            process.running = False

        def liveness():
            state = ProcessLivenessState.ALIVE if child.poll() is None else ProcessLivenessState.DEAD
            return ProcessLiveness(state, observed=True)

        process.pid, process.stop, process.liveness = child.pid, stop, liveness
        self.process = process
        return process

    @staticmethod
    def end(child):
        child.kill()
        child.wait(5)

    @property
    def living(self):
        return sum(child.poll() is None for child in self.children)

    @property
    def row(self):
        return next((row for row in self.client.status() if row["id"] == KEY), {})

    def managed(self, name="start", **limits):
        self.app._run_lifecycle_operation(
            LifecycleOperation.create(name, self.app._lifecycle_spec(self.spec)), **limits)

    def background(self, start):
        def run():
            try:
                start()
            except (DomainCommandError, DaemonRequestError) as error:
                self.errors.append(error)

        thread = Thread(target=run, daemon=True)
        thread.start()
        assert self.entered.wait(10)
        return thread

    def only_one(self):
        """Ticks and time do not launch anything while the first call is open."""

        for _ in range(5):
            self.client.reconcile()
            Event().wait(0.1)
            assert (len(self.children), self.living) == (1, 1)

    def settled(self):
        wait_until(lambda: not self.harness._start_inflight and self.harness._io.in_flight == 0, timeout=10)


@pytest.fixture
def slow(real_rig, monkeypatch):
    slow = _Slow(*real_rig, monkeypatch)
    monkeypatch.setattr(slow.harness, "_start_timeout_seconds", 0.1)
    yield slow
    slow.answer.set()
    for child in slow.children:
        slow.end(child)


def test_a_slow_first_start_is_waited_for(slow):
    starting = slow.background(slow.managed)
    wait_until(lambda: "has not answered for 0.1 s" in slow.row.get("error", ""), timeout=5)
    assert slow.row["starting"]
    slow.only_one()
    slow.answer.set()
    starting.join(10)
    assert not starting.is_alive() and not slow.errors
    assert (len(slow.children), slow.living) == (1, 1)
    assert slow.row["running"] and "error" not in slow.row


def test_a_first_start_that_fails_late_is_repeated_once_and_only_then(slow):
    slow.fails = 1
    starting = slow.background(slow.managed)
    slow.only_one()
    slow.answer.set()
    starting.join(10)
    assert not starting.is_alive() and not slow.errors
    assert (len(slow.children), slow.living) == (2, 1)


def test_a_first_start_that_never_answers_can_be_stopped(slow, monkeypatch):
    starting = slow.background(lambda: slow.managed(timeout=1.0))
    slow.only_one()
    starting.join(10)
    error, = slow.errors
    assert error.code == "LIFECYCLE_OPERATION_UNSETTLED"
    assert str(error).startswith("Not started yet: the start of worker has not answered.")
    assert "`mobe agent stop worker`" in str(error)
    monkeypatch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.3)
    with pytest.raises(DaemonRequestError, match=f"Not stopped yet: {KEY}.*restart the daemon") as refused:
        slow.app.handle("agent.stop", {"name": "worker"})
    assert refused.value.code == "HARNESS_LIFECYCLE_IN_PROGRESS"
    slow.only_one()
    slow.answer.set()
    slow.settled()
    wait_until(lambda: not slow.living, timeout=5)
    wait_until(lambda: not slow.app._state_persistence.settled_journal.pending(), timeout=10)
    slow.client.reconcile()
    assert len(slow.children) == 1
    slow.managed("again")
    assert (len(slow.children), slow.living) == (2, 1)


def test_a_direct_start_is_refused_while_the_one_before_is_open(slow):
    starting = slow.background(lambda: slow.client.start(slow.spec))
    starting.join(10)
    assert [error.code for error in slow.errors] == ["HARNESS_START_TIMEOUT"]
    with pytest.raises(DomainCommandError, match=OPEN) as refused:
        slow.client.start(slow.spec)
    assert refused.value.code == "HARNESS_LIFECYCLE_IN_PROGRESS"
    slow.only_one()
    slow.answer.set()
    slow.settled()
    assert not slow.living
    slow.client.start(slow.spec)
    assert (len(slow.children), slow.living) == (2, 1)


def test_a_refused_start_does_not_undo_the_automatic_restart_it_met(slow, monkeypatch):
    monkeypatch.setattr(slow.harness, "_start_timeout_seconds", 30.0)
    slow.answer.set()
    slow.managed()
    slow.answer.clear()
    slow.entered.clear()
    slow.process.stop()
    wait_until(lambda: slow.client.reconcile() or slow.entered.is_set(), timeout=10)
    with pytest.raises(DaemonRequestError, match=OPEN) as refused:
        slow.managed("again")
    assert refused.value.code == "HARNESS_LIFECYCLE_IN_PROGRESS"
    slow.answer.set()
    wait_until(lambda: slow.client.reconcile() or slow.row.get("running"), timeout=10)
    assert (len(slow.children), slow.living) == (2, 1)


@pytest.mark.parametrize("managed", [False, True], ids=["direct", "managed"])
def test_a_first_start_refused_for_lack_of_room_is_not_made_later(slow, monkeypatch, managed):
    """#2741: the caller was told no, so no tick may start it once there is room."""

    slow.answer.set()
    start = slow.managed if managed else lambda: slow.client.start(slow.spec)
    with monkeypatch.context() as full:
        full.setattr(slow.harness, "_start_admission_width", 0)
        with pytest.raises((DomainCommandError, DaemonRequestError), match="start admission is full"):
            start()
    for _ in range(5):
        slow.client.reconcile()
    slow.settled()
    assert not slow.children and not slow.row
    if managed:
        slow.managed("again")
    else:
        start()
    assert (len(slow.children), slow.living) == (1, 1)
