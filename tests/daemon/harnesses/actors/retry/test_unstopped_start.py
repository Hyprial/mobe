"""A failed start hands over a program it could not stop, so nothing starts beside it (#2729, #2749).

The launcher, the harness actor, its I/O port and process custody are real, and every program
is a real child. Only the client around the child is a double, except in the Python worker tests.
"""

import os
import subprocess
import sys
import threading
from functools import partial
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.actors import lifecycle_ops
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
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
        if self.rig.breaks and not self.ready:
            raise OSError("the wait broke")
        return self.ready

    def stop(self):
        if self.rig.stuck.is_set() and self.running:
            raise RuntimeError("the worker did not stop")
        self.child.kill()
        self.child.wait(5)


class _Rig:
    def __init__(self, harness, factory=None):
        self.children, self.ready, self.breaks, self.stuck = [], False, False, threading.Event()
        self.stuck.set()
        self.spec = HarnessLaunchSpec(harness, "worker", True)
        launcher = HarnessLauncher(
            actor_host_fallback=standalone_actor_host_registry,
            python_delivery_gate=python_worker_delivery_gate,
            recorded_codex_versions=recorded_codex_versions,
            **{FACTORIES[harness]: factory or (lambda _spec: _Client(self))},
        )
        launcher._python_worker_uses_observer = factory is not None
        self.runtime = ManagedHarnessRuntime(launcher, failure_budget=1)

    @property
    def living(self):
        return sum(child.poll() is None for child in self.children)

    def start_fails(self):
        with pytest.raises(Exception) as failure:
            self.runtime.start(self.spec)
        return failure.value

    def nothing_starts_beside_it(self):
        steps = ("stopped again automatically", "start it again", f"end process {self.children[0].pid}", "restart the computer")
        for _ in range(3):
            refused = self.start_fails()
            assert getattr(refused, "code", None) == ipc_errors.HARNESS_LIFECYCLE_IN_PROGRESS, refused
            places = [str(refused).index(step) for step in steps]
            assert places == sorted(places)
            self.runtime.reconcile()
            assert (len(self.children), self.living) == (1, 1)

    def ends_and_starts_again(self, *, by_itself=False):
        if by_itself:
            self.children[0].kill()
            self.children[0].wait(5)
        else:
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


@pytest.mark.parametrize("breaks", [False, True], ids=["not-ready", "wait-raises"])
@pytest.mark.parametrize("harness", FACTORIES)
def test_a_start_that_fails_and_cannot_be_stopped_keeps_its_program(rigs, harness, breaks):
    rig = rigs(harness)
    rig.breaks = breaks
    assert ("the wait broke" if breaks else "the worker did not stop") in str(rig.start_fails())
    rig.nothing_starts_beside_it()
    rig.ends_and_starts_again()


def test_a_program_that_ends_by_itself_frees_the_agent(rigs):
    rig = rigs("pi")
    rig.start_fails()
    rig.nothing_starts_beside_it()
    rig.ends_and_starts_again(by_itself=True)


def test_a_program_that_cannot_be_taken_over_is_still_kept(rigs, monkeypatch):
    rig = rigs("pi")
    rig.ready = True

    def refuse(*_args, **_kwargs):
        raise RuntimeError("no owner for it")

    with monkeypatch.context() as full:
        full.setattr(rig.runtime._actor._io, "_process_owner_factory", refuse)
        assert "no owner for it" in str(rig.start_fails())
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
    actor, pid = rig.runtime._actor, str(rig.children[0].pid)
    assert f"end process {pid}" in actor.left_by_start("pi:worker")
    with monkeypatch.context() as taken:
        taken.setattr(actor._io, "_identity_reader", lambda _pid: "another program")
        text = actor.left_by_start("pi:worker")
    assert "close that program if you still see it" in text and pid not in text


def test_a_pid_whose_identity_was_read_only_later_is_not_shown(rigs, monkeypatch):
    rig = rigs("pi")
    actor, reads = rig.runtime._actor, []
    read = actor._io._identity_reader

    def later(pid):
        reads.append(pid)
        return None if len(reads) == 1 else read(pid)

    with monkeypatch.context() as first:
        first.setattr(actor._io, "_identity_reader", later)
        rig.start_fails()
    text = actor.left_by_start("pi:worker")
    assert len(reads) > 1 and "close that program if you still see it" in text
    assert str(rig.children[0].pid) not in text


def test_a_terminal_program_whose_registration_fails_is_kept(rigs, monkeypatch):
    rig = rigs("pi")
    launcher = rig.runtime._actor._io._launcher
    rig.spec, rig.ready = HarnessLaunchSpec("pi", "worker", False), True
    launcher._dispatch["pi", "interactive"] = partial(launcher._start_interactive, lambda *_launch: _Client(rig))

    def refuse(*_registration):
        raise RuntimeError("no registration for it")

    with monkeypatch.context() as full:
        full.setattr(launcher, "_process_observer", refuse)
        assert "no registration for it" in str(rig.start_fails())
    rig.nothing_starts_beside_it()
    rig.ends_and_starts_again()


def test_a_stop_gives_the_same_way_out(real_rig, monkeypatch):
    app, fake = real_rig
    rig = SimpleNamespace(children=[], ready=False, breaks=False, stuck=threading.Event())
    rig.stuck.set()
    launcher = HarnessLauncher(
        actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
        pi_rpc_factory=lambda _spec: _Client(rig),
    )
    monkeypatch.setattr(fake, "start_with_observer", launcher.start_with_observer, raising=False)
    monkeypatch.setattr(lifecycle_ops, "LIFECYCLE_WAIT_MARGIN_SECONDS", 0.5)
    app.handle("agent.create", {"name": "worker"})
    try:
        with pytest.raises(DomainCommandError):
            app._harnesses.start(HarnessLaunchSpec("pi", "worker", True, cwd=app.test_workspace))
        with pytest.raises(DaemonRequestError, match="Not stopped yet: pi:worker") as refused:
            app.handle("agent.stop", {"name": "worker"})
        text = str(refused.value)
        assert app._harnesses.actor.left_by_start("pi:worker") in text
        assert f"end process {rig.children[0].pid}" in text and "restart the daemon" not in text
    finally:
        rig.stuck.clear()
        for child in rig.children:
            child.kill()
            child.wait(5)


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


@pytest.mark.parametrize("signals", ["ignored", "refused"])
def test_a_python_worker_that_outlives_its_own_stop_is_kept(rigs, monkeypatch, tmp_path, signals):
    """The real worker class stops itself in its constructor, before the launcher has it."""

    def build(spec, *, on_created):
        environment = {name: os.environ[name] for name in ("PATH", "PYTHONPATH", "SYSTEMROOT") if name in os.environ}
        environment.update(HOME=str(tmp_path), HARNESS_STATE_DIR=str(tmp_path / "state"))
        return PythonHarnessProcess(
            bound_spec(spec), complete_launch=child_launch(environment),
            startup_timeout_seconds=60 if rig.ready else 0.01, stop_timeout_seconds=0.1,
            on_created=on_created, delivery_gate=python_worker_delivery_gate,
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
            elif signals == "refused":
                raise PermissionError("no signal reaches it")

    write = PythonHarnessProcess._write_frame

    def frame(self, line):
        if rig.stuck.is_set():
            raise BrokenPipeError("the worker reads nothing")
        write(self, line)

    rig = rigs("jev", build)
    monkeypatch.setattr(python_worker.subprocess, "Popen", Child)
    monkeypatch.setattr(PythonHarnessProcess, "_write_frame", frame)
    assert ("timed out" if signals == "ignored" else "no signal reaches it") in str(rig.start_fails())
    rig.nothing_starts_beside_it()
    rig.ends_and_starts_again()
