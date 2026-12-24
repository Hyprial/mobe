"""Stopping all harnesses also ends the late processes that no record holds any more (#2258)."""

import time
from dataclasses import replace

import pytest

from mobe.core.runtime.harness.runtime.ports import HarnessesStopped, StopHarnessesCommand
from mobe.error.domain import DomainCommandError
from tests.daemon.harnesses.actors.replacement.test_failed_replacement import (
    _close_test_applications as _close_test_applications,
    real_rig as real_rig,
    rig as rig,
)


def _stop_all(rig, name):
    deadline = int((time.monotonic() + 5) * 1000)
    return rig.client.call(StopHarnessesCommand(name, deadline), HarnessesStopped, timeout=10)


@pytest.fixture
def late(rig, monkeypatch):
    """Two late processes and a running one, all of one key; the clean-up must not end them here."""

    monkeypatch.setattr(rig.harness._orphan_processes, "collect_once", lambda: 0)
    rig.managed = False
    for _ in range(2):
        rig.run(rig.spec)
        rig.stop_failures[id(rig.processes[-1])] = 1000
        with pytest.raises(DomainCommandError):
            rig.client.remove("pi", "worker")
    rig.run(rig.spec)
    assert len(rig.running) == 3 and len(rig.harness._late_processes) == 2
    assert {item.harness_id for item in rig.harness._late_processes.values()} == {"pi:worker"}
    return rig


def test_every_process_of_one_key_is_stopped(late):
    late.stop_failures.clear()
    stopped = _stop_all(late, "stop")
    assert not late.running and not stopped.remaining and stopped.drain_complete


def test_a_late_process_that_does_not_stop_keeps_the_shutdown_incomplete(late):
    """Then the final clean-up of the daemon runs, and a repeated stop tries again."""

    first = _stop_all(late, "first")
    assert late.running == late.processes[:2]
    assert len(first.remaining) == 2 and not first.drain_complete
    late.stop_failures.clear()
    second = _stop_all(late, "second")
    assert not late.running and not second.remaining and second.drain_complete


def test_a_terminal_program_survives(late):
    late.client.start(replace(late.spec, headless=False, member="terminal"))
    terminal = late.processes[-1]
    late.stop_failures.clear()
    assert _stop_all(late, "stop").drain_complete
    assert late.running == [terminal]
