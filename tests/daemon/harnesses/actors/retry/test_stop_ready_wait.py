"""`agent stop` ends the ready wait of a start that has its program; without one it says so (#2729).

The stop command, lifecycle manager, harness actor, I/O port and launcher are real, and every
program is a real child. The client around the child is a double, except for the Python worker.
"""

import os
import subprocess
import sys
from threading import Event, Thread

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.actors import lifecycle_ops
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.edge.adapters.harness import python_worker
from mobe.core.edge.adapters.harness.python_worker import PythonHarnessProcess
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.error.domain import DomainCommandError
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ProcessLiveness, ProcessLivenessState, ipc_errors
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.python.support import bound_spec, child_launch
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
)

FACTORIES = {
    "claude": "agent_sdk_factory",
    "pi": "pi_rpc_factory",
    "codex": "codex_app_server_factory",
    "agy": "acp_factory",
}


class _Client:
    p2_managed = True
    last_error = "the worker did not answer"

    def __init__(self, rig):
        self.rig, self.settled = rig, Event()
        self.child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        rig.children.append(self.child)

    @property
    def pid(self):
        return self.child.pid if self.running else None

    @property
    def running(self):
        return self.child.poll() is None

    def liveness(self):
        state = ProcessLivenessState.ALIVE if self.running else ProcessLivenessState.DEAD
        return ProcessLiveness(state, observed=True, pid=self.child.pid)

    def halt_reconnect(self):
        self.settled.set()

    def wait_ready(self, *, timeout):
        if self.rig.ready:
            return True
        self.rig.waiting.set()
        self.settled.wait(timeout)
        return False

    def stop(self):
        if self.rig.stuck.is_set():
            raise RuntimeError("the worker did not stop")
        self.child.kill()
        self.child.wait(5)


class _Rig:
    def __init__(self, app, fake, monkeypatch, tmp_path, harness):
        self.app, self.client, self.harness = app, app._harnesses, app._harnesses.actor
        self.monkeypatch, self.home = monkeypatch, tmp_path
        self.children, self.errors, self.ready = [], [], False
        self.waiting, self.stuck, self.preparing, self.prepared = Event(), Event(), Event(), Event()
        self.prepared.set()
        self.key = f"{harness}:worker"
        app.handle("agent.create", {"name": "worker"})
        self.spec = HarnessLaunchSpec(harness, "worker", True, cwd=app.test_workspace)
        factory = {"python_worker_factory": self.python} if harness == "jev" else {FACTORIES[harness]: self.build}
        launcher = HarnessLauncher(
            actor_host_fallback=standalone_actor_host_registry,
            python_delivery_gate=python_worker_delivery_gate,
            recorded_codex_versions=recorded_codex_versions,
            **factory,
        )
        launcher._python_worker_uses_observer = True
        monkeypatch.setattr(fake, "start_with_observer", launcher.start_with_observer, raising=False)

    def build(self, _spec):
        self.preparing.set()
        assert self.prepared.wait(30)
        return _Client(self)

    def python(self, spec, *, on_created):
        """The real worker, whose ready answer is dropped until the test wants it."""

        rig, ready = self, PythonHarnessProcess._handle_ready

        class Child(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                rig.children.append(self)

        def answer(process, frame):
            if rig.ready:
                ready(process, frame)

        def created(process):
            rig.waiting.set()
            on_created(process)

        environment = {name: os.environ[name] for name in ("PATH", "PYTHONPATH", "SYSTEMROOT") if name in os.environ}
        environment.update(HOME=str(self.home), HARNESS_STATE_DIR=str(self.home / "worker-state"))
        with self.monkeypatch.context() as patch:
            patch.setattr(python_worker.subprocess, "Popen", Child)
            patch.setattr(PythonHarnessProcess, "_handle_ready", answer)
            return PythonHarnessProcess(
                bound_spec(spec), complete_launch=child_launch(environment),
                on_created=created, delivery_gate=python_worker_delivery_gate,
            )

    @property
    def living(self):
        return sum(child.poll() is None for child in self.children)

    @property
    def row(self):
        return next((row for row in self.client.status() if row["id"] == self.key), {})

    def start(self, name="start"):
        self.app._run_lifecycle_operation(LifecycleOperation.create(name, self.app._lifecycle_spec(self.spec)))

    def background(self, reached):
        def run():
            try:
                self.start()
            except (DomainCommandError, DaemonRequestError) as error:
                self.errors.append(error)

        thread = Thread(target=run, daemon=True)
        thread.start()
        assert reached.wait(10)
        return thread

    def stop(self):
        return self.app.handle("agent.stop", {"name": "worker"})

    def not_stopped(self):
        self.monkeypatch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.5)
        with pytest.raises(DaemonRequestError, match=f"Not stopped yet: {self.key}") as refused:
            self.stop()
        assert refused.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS
        return str(refused.value)

    def refused_beside_it(self):
        with pytest.raises((DomainCommandError, DaemonRequestError)) as refused:
            self.client.start(self.spec)
        assert refused.value.code == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS

    def ended(self):
        return not (self.harness._start_inflight or self.harness._late_processes or self.living)

    def starts_again(self, thread):
        wait_until(lambda: self.client.reconcile() or self.ended(), timeout=10)
        thread.join(10)
        assert not thread.is_alive()
        wait_until(lambda: not self.app._state_persistence.settled_journal.pending(), timeout=10)
        self.ready = True
        self.start("again")
        assert (len(self.children), self.living) == (2, 1)


@pytest.fixture
def rigs(real_rig, monkeypatch, tmp_path):
    created = []

    def build(harness):
        created.append(_Rig(*real_rig, monkeypatch, tmp_path, harness))
        return created[-1]

    yield build
    for rig in created:
        rig.stuck.clear()
        rig.prepared.set()
        for child in rig.children:
            child.kill()
            child.wait(5)


@pytest.mark.parametrize("harness", [*FACTORIES, "jev"])
def test_a_stop_ends_the_ready_wait_and_the_program(rigs, harness):
    rig = rigs(harness)
    starting = rig.background(rig.waiting)
    assert rig.stop()["ok"]
    assert (len(rig.children), rig.living) == (1, 0)
    rig.starts_again(starting)


@pytest.mark.parametrize("harness", FACTORIES)
def test_a_program_that_does_not_stop_is_named_as_the_reason(rigs, harness):
    rig = rigs(harness)
    rig.monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 0.1)
    rig.stuck.set()
    starting = rig.background(rig.waiting)
    wait_until(lambda: "You can stop it and try again" in rig.row.get("error", ""), timeout=5)
    text = rig.not_stopped()
    assert "check again later" in text or "stopped again automatically" in text
    assert "daemon restart" not in text
    rig.refused_beside_it()
    assert (len(rig.children), rig.living) == (1, 1)
    rig.stuck.clear()
    rig.starts_again(starting)


def test_a_start_without_a_known_program_says_how_to_go_on(rigs):
    """The program that still appears is told to end at once: the stop came first."""

    rig = rigs("pi")
    rig.monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 0.1)
    rig.prepared.clear()
    starting = rig.background(rig.preparing)
    wait_until(lambda: "No program is known" in rig.row.get("error", ""), timeout=5)
    assert "`mobe daemon restart`" in rig.row["error"]
    text = rig.not_stopped()
    places = [text.index(step) for step in ("working folder can be opened", "look again", "`mobe daemon restart`", "still appears is stopped")]
    assert places == sorted(places)
    rig.refused_beside_it()
    assert not rig.children
    rig.prepared.set()
    assert rig.waiting.wait(10)
    rig.starts_again(starting)


def test_the_status_follows_a_program_that_appears_after_the_limit(rigs):
    rig = rigs("pi")
    rig.monkeypatch.setattr(rig.harness, "_start_timeout_seconds", 0.1)
    rig.prepared.clear()
    starting = rig.background(rig.preparing)
    wait_until(lambda: "No program is known" in rig.row.get("error", ""), timeout=5)
    rig.prepared.set()
    assert rig.waiting.wait(10)
    wait_until(lambda: rig.client.reconcile() or "You can stop it and try again" in rig.row.get("error", ""), timeout=5)
    assert "daemon restart" not in rig.row["error"] and rig.row["starting"]
    assert rig.stop()["ok"]
    rig.starts_again(starting)
