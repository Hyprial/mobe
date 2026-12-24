"""Deleting an Agent whose program an earlier daemon left running (#2258).

Two applications use one state folder, one after the other. The child is real and ignores
SIGTERM, which is all the clean-up sends. Its handle is a double: the first daemon goes away
without ending the child, and only the saved row still names it.
"""

import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.core.app.composition.views import AgentIdentityProjectionView
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.runtime.harness.actor.behaviors import incarnation
from mobe.kernel import (
    HarnessLaunchSpec,
    ProcessLiveness,
    ProcessLivenessProbeError,
    ProcessLivenessState,
)
from tests.daemon.application.actors.destroy_confirmation.test_late_stop import _refusal
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    CorrelatedDomainEvents,
    DesiredStateIoPort,
    HarnessRuntimeActor,
    OrphanProcessAuthority,
    _Inbox,
    _LocalDelivery,
    _shut_down,
    _Transport,
    application,
    own_process,
)
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import (
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
)
from tests.support.agent_destroy import destroy_agent

LEFT = (
    "The Agent was not deleted: its program from before the last daemon restart is still running. "
    "End process {}, then delete the Agent again."
)
UNKNOWN = (
    "The Agent was not deleted: it cannot be confirmed that its program from before the last daemon "
    "restart has ended. If you still see that program, close it, then delete the Agent again. "
    "If that is still refused, restart the computer."
)
_CHILD = """
import signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL)
print("ready", flush=True)
time.sleep(60)
"""


class _Handle:
    """What a daemon holds of the child; ``ends`` says whether its stop ends it."""

    session_ref = None
    last_ready = {"type": "ready"}

    def __init__(self, child, *, ends):
        self.child, self.ends, self.pid, self.running = child, ends, child.pid, True

    def wait_ready(self, *, timeout=None):
        return self.running

    def stop(self):
        self.running = False
        if self.ends:
            _end(self.child)

    def liveness(self):
        if self.child.poll() is not None:
            return ProcessLiveness(ProcessLivenessState.DEAD, observed=True)
        return ProcessLiveness(ProcessLivenessState.UNKNOWN, observed=False)


def _end(child):
    """End the whole group and wait until the system has dropped it."""

    def gone():
        child.poll()
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            return True
        return False

    wait_until(gone, timeout=5)
    child.wait(5)


class _Daemons:
    def __init__(self, tmp_path, **options):
        self.home, self.work, self.events = tmp_path / "state", tmp_path / "work", []
        self.work.mkdir()
        self.child = subprocess.Popen(
            [sys.executable, "-c", _CHILD], start_new_session=True, stdout=subprocess.PIPE, text=True)
        assert self.child.stdout.readline() == "ready\n"
        self.spec = HarnessLaunchSpec("pi", "worker", True, cwd=str(self.work))
        self.open(ends=False, **options)

    def open(self, *, ends, **options):
        app = application(self.home)
        if self.events:
            app._expire_previous_generation_lifecycle_state()
        events = CorrelatedDomainEvents()
        self.events.append(events)
        self.harness = HarnessRuntimeActor(
            SimpleNamespace(start=lambda _spec: _Handle(self.child, ends=ends)),
            event_sink=events, desired_state=app.desired_state,
            actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort,
            orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process,
            orphan_state_path=self.home / "orphan-processes.json",
            agent_identity=AgentIdentityProjectionView(app._agent_session_domains), **options,
        )
        self.client = app._harnesses = HarnessPortClient(self.harness, events)
        app._lifecycle_manager = None
        app._start_lifecycle_manager(
            transport=_Transport(), inbox=_Inbox(), local_delivery=_LocalDelivery(), harnesses=self.client)
        app._restore_done.set()
        self.app = app

    def run(self, member=None):
        self.app.handle("agent.create", {"name": "worker"})
        self.sentinel = Path(self.app.agents.resolve_workspace_path("worker")) / "retained"
        self.sentinel.touch()
        self.spec = HarnessLaunchSpec("pi", "worker", True, member=member, cwd=str(self.work))
        self.app._run_lifecycle_operation(LifecycleOperation.create("start", self.app._lifecycle_spec(self.spec)))

    def restart(self, *, ends=False, identity=True):
        _shut_down(self.app)
        assert self.child.poll() is None
        self.open(ends=ends)
        row, = self.client.orphan_status()
        assert row["pid"] == self.child.pid and (row["marker"] is not None) is identity

    def refused(self, *, known=True):
        """The refusal names a process to end only if it is this Agent's program for sure."""

        text = LEFT.format(self.child.pid) if known else UNKNOWN
        assert _refusal(self.app) == ("LIFECYCLE_OPERATION_UNSETTLED", text)
        assert self.sentinel.is_file() and self.app.agents.find_destroy_plan("worker")[0].step == "1"

    def deleted(self):
        assert destroy_agent(self.app, "worker")["destroyed"] and not self.sentinel.exists()


@pytest.fixture
def daemons(tmp_path, request):
    """With ``no-identity`` the first daemon could not read who its child is."""

    unknown = {"identity_reader": lambda _pid: None}
    daemons = _Daemons(tmp_path, **(unknown if getattr(request, "param", None) == "no-identity" else {}))
    yield daemons
    _end(daemons.child)
    daemons.child.stdout.close()
    if daemons.app in _TEST_APPLICATIONS:
        _shut_down(daemons.app)
    for events in daemons.events:
        events.close()


@pytest.mark.parametrize("member", [None, "helper"], ids=["main", "other-name"])
def test_the_deletion_waits_until_the_program_has_ended(daemons, member):
    """Also when it is asked again: the first attempt removed the launch from the desired state."""

    daemons.run(member)
    daemons.restart()
    for _ in range(2):
        daemons.refused()
        daemons.harness.collect_orphans()
        assert daemons.child.poll() is None
    _end(daemons.child)
    assert daemons.client.orphan_status()
    daemons.deleted()


def test_the_rest_of_its_process_group_counts_too(daemons):
    daemons.run()
    daemons.restart()
    daemons.child.kill()
    daemons.child.wait(5)
    daemons.refused(known=False)


@pytest.mark.parametrize("identity", ["unreadable", "another"])
def test_only_another_identity_shows_that_the_pid_was_reused(daemons, monkeypatch, identity):
    daemons.run()
    daemons.restart()
    read = daemons.harness._io._identity_reader
    marker = None if identity == "unreadable" else read(os.getpid())
    assert marker != read(daemons.child.pid)
    monkeypatch.setattr(daemons.harness._io, "_identity_reader", lambda _pid: marker)
    if identity == "unreadable":
        daemons.refused(known=False)
    else:
        daemons.deleted()
    assert daemons.child.poll() is None


def test_a_program_that_was_taken_over_again_does_not_block(daemons):
    """As a terminal program that survived the restart: the deletion stops it, then asks."""

    daemons.run()
    daemons.restart(ends=True)
    daemons.client.start(daemons.spec)
    assert daemons.harness.left_running("worker", set()) == (daemons.child.pid, True)
    daemons.deleted()
    assert daemons.child.poll() is not None


def test_a_row_that_is_gone_by_now_does_not_hide_the_program(daemons):
    daemons.run()
    daemons.restart()
    daemons.harness._orphan_processes.retire_harness("pi:worker")
    assert not daemons.client.orphan_status()
    daemons.refused()


def test_a_continued_deletion_asks_too(daemons, monkeypatch):
    daemons.run()

    def interrupted(_agent):
        daemons.app.stop_event.set()
        raise RuntimeError("daemon ends during the deletion")

    with monkeypatch.context() as fault:
        fault.setattr(daemons.app, "_settle_destroy_launches", interrupted)
        with pytest.raises(RuntimeError, match="daemon ends"):
            destroy_agent(daemons.app, "worker")
    daemons.restart()
    plan, _ = daemons.app.agents.find_destroy_plan("worker")
    assert (plan.step, plan.last_error) == ("1", None)
    daemons.app._resume_agent_destroy_plans((plan,))
    assert daemons.child.poll() is None
    daemons.refused()
    _end(daemons.child)
    daemons.deleted()


@pytest.mark.parametrize("daemons", ["no-identity"], indirect=True)
@pytest.mark.parametrize("group", ["there", "gone", "unreadable"])
def test_a_row_without_an_identity_blocks_until_its_pid_and_group_are_gone(daemons, monkeypatch, group):
    """``gone`` with a living child is a child that leads no group, as Pi and Agy children."""

    def probe(pid):
        if group == "unreadable":
            raise ProcessLivenessProbeError("injected")
        return ProcessLiveness(ProcessLivenessState.DEAD, observed=True, pid=pid)

    daemons.run()
    daemons.restart(identity=False)
    with monkeypatch.context() as fault:
        if group != "there":
            fault.setattr(incarnation, "probe_process_group_or_pid", probe)
        daemons.refused(known=False)
        if group == "unreadable":
            daemons.child.kill()
            daemons.child.wait(5)
            daemons.refused(known=False)
    _end(daemons.child)
    daemons.deleted()


def test_a_second_restart_still_knows_the_program(daemons):
    daemons.run()
    daemons.restart()
    daemons.refused()
    daemons.restart()
    daemons.refused()
    _end(daemons.child)
    daemons.deleted()
    daemons.harness.collect_orphans()
    assert not daemons.client.orphan_status()
