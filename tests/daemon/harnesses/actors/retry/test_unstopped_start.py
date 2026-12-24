"""A failed start hands over a program it could not stop, so nothing starts beside it (#2729, #2749).

The launcher, the harness actor, its I/O port and process custody are real, and every program
is a real child. Only the client around the child is a double, except in the Python worker test.
"""

import os
import subprocess
import sys
import threading

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.edge.adapters.harness import python_worker
from mobe.core.edge.adapters.harness.python_worker import PythonHarnessProcess
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.kernel import HarnessLaunchSpec, ProcessLiveness, ProcessLivenessState, ipc_errors
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.harnesses.python.support import bound_spec, child_launch

FACTORIES = {
    "claude": "agent_sdk_factory",
    "pi": "pi_rpc_factory",
    "codex": "codex_app_server_factory",
    "jev": "python_worker_factory",
    "agy": "acp_factory",
}


class _Client:
    p2_managed = True
    last_error = "the worker did not answer"

    def __init__(self, rig):
        self.rig, self.ready = rig, rig.ready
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

    def wait_ready(self, *, timeout):
        return self.ready

    def stop(self):
        if self.rig.stuck.is_set():
            raise RuntimeError("the worker did not stop")
        self.child.kill()
        self.child.wait(5)


class _Rig:
    def __init__(self, harness, factory=None):
        self.children, self.ready, self.stuck = [], False, threading.Event()
        self.stuck.set()
        self.spec = HarnessLaunchSpec(harness, "worker", True)
        launcher = HarnessLauncher(
            actor_host_fallback=standalone_actor_host_registry,
            python_delivery_gate=python_worker_delivery_gate,
            recorded_codex_versions=recorded_codex_versions,
            **{FACTORIES[harness]: factory or (lambda _spec: _Client(self))},
        )
        self.runtime = ManagedHarnessRuntime(launcher, failure_budget=1)

    @property
    def living(self):
        return sum(child.poll() is None for child in self.children)

    def start_fails(self):
        with pytest.raises(Exception) as failure:
            self.runtime.start(self.spec)
        return failure.value

    def nothing_starts_beside_it(self, *, identified=True):
        way_out = f"End process {self.children[0].pid}, then" if identified else "restart the computer"
        for _ in range(3):
            refused = self.start_fails()
            assert getattr(refused, "code", None) == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS, refused
            assert way_out in str(refused) and ("End process" in str(refused)) is identified
            self.runtime.reconcile()
            assert (len(self.children), self.living) == (1, 1)

    def ends_and_starts_again(self):
        self.stuck.clear()
        actor = self.runtime._actor
        wait_until(lambda: self.runtime.reconcile() or not (self.living or actor._start_inflight), timeout=10)
        self.ready = True
        assert self.runtime.start(self.spec)
        assert (len(self.children), self.living) == (2, 1)

    def close(self):
        self.stuck.clear()
        self.runtime.stop()
        for child in self.children:
            child.kill()
            child.wait(5)


@pytest.fixture
def rigs():
    created = []

    def build(*args):
        created.append(_Rig(*args))
        return created[-1]

    yield build
    for rig in created:
        rig.close()


@pytest.mark.parametrize("harness", FACTORIES)
def test_a_start_that_is_not_ready_and_cannot_be_stopped_keeps_its_program(rigs, harness):
    rig = rigs(harness)
    assert "the worker did not stop" in str(rig.start_fails())
    rig.nothing_starts_beside_it()
    rig.ends_and_starts_again()


@pytest.mark.parametrize("harness", FACTORIES)
def test_a_start_that_cannot_be_registered_or_stopped_keeps_its_program(rigs, monkeypatch, harness):
    rig = rigs(harness)
    rig.ready = True
    custody = rig.runtime._actor._io._orphan_processes
    with monkeypatch.context() as full:
        full.setattr(custody, "_capacity", 0)
        assert "custody" in str(rig.start_fails())
    rig.nothing_starts_beside_it()
    rig.ends_and_starts_again()


def test_a_pid_that_now_names_another_program_is_not_shown(rigs, monkeypatch):
    rig = rigs("pi")
    rig.start_fails()
    monkeypatch.setattr(rig.runtime._actor._io, "_identity_reader", lambda _pid: "another program")
    refused = str(rig.start_fails())
    assert "restart the computer" in refused and str(rig.children[0].pid) not in refused


@pytest.mark.parametrize("harness", FACTORIES)
def test_a_start_that_cannot_be_registered_stops_its_program(rigs, monkeypatch, harness):
    rig = rigs(harness)
    rig.ready = True
    rig.stuck.clear()
    custody = rig.runtime._actor._io._orphan_processes
    with monkeypatch.context() as full:
        full.setattr(custody, "_capacity", 0)
        assert "custody" in str(rig.start_fails())
        assert (len(rig.children), rig.living) == (1, 0)


def test_a_python_worker_that_outlives_its_own_stop_is_kept(rigs, monkeypatch, tmp_path):
    """The real worker class stops itself in its constructor, before the launcher has it."""

    def build(spec):
        environment = {name: os.environ[name] for name in ("PATH", "PYTHONPATH", "SYSTEMROOT") if name in os.environ}
        environment.update(HOME=str(tmp_path), HARNESS_STATE_DIR=str(tmp_path / "state"))
        return PythonHarnessProcess(
            bound_spec(spec), complete_launch=child_launch(environment),
            startup_timeout_seconds=60 if rig.ready else 0.01, stop_timeout_seconds=0.1,
            delivery_gate=python_worker_delivery_gate,
        )

    class Child(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            rig.children.append(self)

        def wait(self, timeout=None):
            if rig.stuck.is_set():
                raise subprocess.TimeoutExpired(self.args, timeout)
            return super().wait(timeout)

        def send_signal(self, sig):
            if not rig.stuck.is_set():
                super().send_signal(sig)

    write = PythonHarnessProcess._write_frame

    def frame(self, line):
        if rig.stuck.is_set():
            raise BrokenPipeError("the worker reads nothing")
        write(self, line)

    rig = rigs("jev", build)
    monkeypatch.setattr(python_worker.subprocess, "Popen", Child)
    monkeypatch.setattr(PythonHarnessProcess, "_write_frame", frame)
    assert "timed out" in str(rig.start_fails())
    rig.nothing_starts_beside_it(identified=False)
    rig.ends_and_starts_again()
