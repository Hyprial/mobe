"""Removing a routine again after the first removal was refused or failed (#2189).

The routine service, its registry and the coordinator are real; PAC is a double.
"""

import threading

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.domain.pac.routine.execution.coordinator import RoutineCoordinator, RoutineCoordinatorError, remove_command
from mobe.kernel import PortAdmission
from tests.biz.routines.coordinator.test_routine_coordinator_safety import (
    _claim_probe,
    _inject_start,
    _wait_for,
)
from tests.support.pac import load_authored_routine


class _Rig:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp_path = tmp_path
        self.service, self.pac, self.claims = _claim_probe(tmp_path, monkeypatch)
        self.closes, self.number = [], 0
        self.open()

    def open(self):
        self.coordinator = RoutineCoordinator(
            state_dir=self.tmp_path, routines=self.service,
            ensure_coordinator=lambda routine: {"actor": routine["actor"]},
            retire_coordinator=lambda routine: {"actor": routine["actor"]},
            close_graph=lambda graph_id, actor: self.closes.append(graph_id),
            load_authored=load_authored_routine,
            actor_host_fallback=standalone_actor_host_registry,
        )

    def begin(self):
        self.number += 1
        operation = f"remove-{self.number}"
        command = remove_command(operation_id=operation, name="duty", enforce_last=False)
        assert self.coordinator.begin(command) is PortAdmission.ACCEPTED
        return operation

    def remove(self):
        return self.coordinator.wait(self.begin(), 5.0)

    def reservation(self):
        return self.service._projection.removal_reservation("duty")

    def fail_status_once(self, monkeypatch):
        status = self.service.status

        def fail(**kwargs):
            if self.reservation() is None:
                return status(**kwargs)
            monkeypatch.setattr(self.service, "status", status)
            raise OSError("synthetic status failure")

        monkeypatch.setattr(self.service, "status", fail)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    rig = _Rig(tmp_path, monkeypatch)
    yield rig
    rig.coordinator.close(3.0)
    rig.service.close()


def test_a_failed_status_read_does_not_leave_the_routine_reserved(rig, monkeypatch):
    rig.fail_status_once(monkeypatch)
    with pytest.raises(RoutineCoordinatorError, match="synthetic status failure"):
        rig.remove()
    assert rig.reservation() is None
    assert rig.remove()["removed"] is True


def test_the_reservation_is_cancelled_after_a_restart(rig, monkeypatch):
    rig.fail_status_once(monkeypatch)
    cancel, tried = rig.service.cancel_remove, threading.Event()

    def unavailable(**kwargs):
        tried.set()
        raise OSError("synthetic cancel failure")

    monkeypatch.setattr(rig.service, "cancel_remove", unavailable)
    operation = rig.begin()
    assert tried.wait(3.0)
    assert rig.reservation() is not None
    assert rig.coordinator.close(3.0)
    monkeypatch.setattr(rig.service, "cancel_remove", cancel)
    rig.open()
    with pytest.raises(RoutineCoordinatorError, match="synthetic status failure"):
        rig.coordinator.wait(operation, 5.0)
    assert rig.reservation() is None
    assert rig.remove()["removed"] is True


@pytest.mark.parametrize("paused", [False, True], ids=["enabled", "paused"])
def test_a_run_that_is_starting_is_closed_by_the_retry(rig, monkeypatch, paused):
    calling, answer, start = threading.Event(), threading.Event(), rig.pac.start_idempotent

    def held(**kwargs):
        calling.set()
        assert answer.wait(10.0)
        return start(**kwargs)

    monkeypatch.setattr(rig.pac, "start_idempotent", held)
    try:
        _inject_start(rig.service, rig.tmp_path)
        assert calling.wait(3.0)
        if paused:
            rig.service.pause(name="duty")
        with pytest.raises(RoutineCoordinatorError, match="is starting a run; try again shortly") as refused:
            rig.remove()
        assert refused.value.code == "ROUTINE_BUSY"
        assert rig.reservation() is None and rig.closes == []
    finally:
        answer.set()
    assert _wait_for(lambda: rig.service._projection.in_flight(routine="duty"))
    assert rig.remove()["removed"] is True
    assert rig.closes == rig.pac.starts and len(rig.closes) == 1


def test_a_start_that_was_not_claimed_does_not_block_the_removal(rig, monkeypatch):
    planned = threading.Event()
    monkeypatch.setattr(rig.service, "_admit_start", lambda effect: planned.set())
    _inject_start(rig.service, rig.tmp_path)
    assert planned.wait(3.0)
    assert rig.remove()["removed"] is True
    assert rig.pac.starts == [] and rig.closes == []
