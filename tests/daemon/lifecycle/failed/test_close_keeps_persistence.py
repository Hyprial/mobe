# KP-402 regression tests for close_runtime when lifecycle terminalization times out.
#
# Decision: keep these deterministic B1/B2 cases and the non-admitting teardown
# guard in a separate module under tests/daemon/lifecycle/failed/ (importing
# RemoveRig/remove_request/wait_until from test_lifecycle_failed_remove) rather
# than editing test_lifecycle_failed_remove.py, and gate actor turns /
# persistence commits with threading.Event instead of sleep.
"""Regression tests for KP-402: close_runtime keeps persistence open on timeout."""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from mobe.core.app.lifecycle.lifecycle_receipts import LifecycleMutationFailed
from mobe.core.app.lifecycle_manager import LifecycleOperation
from mobe.core.runtime.harness.runtime.ports import RemoveHarnessCommand
from mobe.kernel import (
    HarnessLaunchSpec,
    LifecycleMutationRequest,
    PortCommandRejected,
)
from mobe.kernel.impl.contracts.ports import PortAdmission
from tests.daemon.harnesses.actors.authority.support import WAIT_TIMEOUT_SECONDS
from tests.daemon.lifecycle.failed.test_lifecycle_failed_remove import (
    RemoveRig,
    remove_request,
    wait_until,
)


def _rejected_persistence_events(rig: RemoveRig) -> list[PortCommandRejected]:
    return [
        event
        for event in rig.observed
        if isinstance(event, PortCommandRejected)
        and event.code == "HARNESS_PERSISTENCE_OVERLOADED"
    ]


def _failed_attempt_tokens(rig: RemoveRig) -> set[str]:
    return {
        event.attempt_token
        for event in rig.observed
        if isinstance(event, LifecycleMutationFailed)
    }


def test_close_runtime_timeout_before_first_persistence_submit_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: deadline expiring before Turn 1 submits must not close persistence."""
    rig = RemoveRig(tmp_path, "H")
    entered_term = threading.Event()
    release_term = threading.Event()
    try:
        rig.start()
        request = remove_request(rig)
        assert rig.actor.submit(request) is PortAdmission.ACCEPTED
        assert rig.launcher.processes[0].entered.wait(WAIT_TIMEOUT_SECONDS)
        assert len(rig.app.desired_state.load().lifecycle_receipts) == 1

        orig_term = rig.actor._terminalize_incomplete_lifecycle

        def gated_term(command: object) -> None:
            if not entered_term.is_set():
                entered_term.set()
                release_term.wait(WAIT_TIMEOUT_SECONDS)
            orig_term(command)

        monkeypatch.setattr(rig.actor, "_terminalize_incomplete_lifecycle", gated_term)

        assert not rig.actor.close_runtime(0.05)
        assert entered_term.wait(WAIT_TIMEOUT_SECONDS)

        release_term.set()
        rig.launcher.release.set()
        wait_until(
            lambda: rig.actor._io.in_flight == 0, timeout=WAIT_TIMEOUT_SECONDS
        )

        assert rig.actor.close_runtime(WAIT_TIMEOUT_SECONDS)
        assert not _rejected_persistence_events(rig)
        assert not rig.app.desired_state.load().lifecycle_receipts
        assert not rig.app.desired_state.load().harnesses
        assert rig.actor.read_harness(rig.key) is None
        assert request.attempt_token in _failed_attempt_tokens(rig)
    finally:
        release_term.set()
        rig.launcher.release.set()
        rig.app._harnesses = None
        rig.close()


def test_close_runtime_timeout_during_first_of_two_receipts_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2: deadline expiring during receipt 1 must keep persistence open for receipt 2."""
    rig = RemoveRig(tmp_path, "H")
    first_committed = threading.Event()
    release_first = threading.Event()
    try:
        rig.start()
        spec2 = HarnessLaunchSpec("pi", "bi3-worker-2", True)
        key2 = "pi:bi3-worker-2"
        rig.app._run_lifecycle_operation(
            LifecycleOperation.create("bi3-create-2", rig.app._lifecycle_spec(spec2))
        )
        assert len(rig.launcher.processes) == 2

        req1 = remove_request(rig, "direct-remove-1")
        req2 = LifecycleMutationRequest(
            "lifecycle:direct-remove-2:forward:0",
            "direct-remove-2:forward:0",
            "direct-remove-2",
            None,
            RemoveHarnessCommand(
                "lifecycle:direct-remove-2:forward:0", spec2.harness, spec2.name
            ),
        )
        assert rig.actor.submit(req1) is PortAdmission.ACCEPTED
        assert rig.actor.submit(req2) is PortAdmission.ACCEPTED
        assert rig.launcher.processes[0].entered.wait(WAIT_TIMEOUT_SECONDS)
        assert rig.launcher.processes[1].entered.wait(WAIT_TIMEOUT_SECONDS)
        assert len(rig.app.desired_state.load().lifecycle_receipts) == 2

        seen: list[str] = []
        orig_fail = rig.app.desired_state.fail_harness_removal

        def gated_fail(attempt: str, token: str) -> bool:
            seen.append(attempt)
            result = orig_fail(attempt, token)
            if len(seen) == 1:
                first_committed.set()
                release_first.wait(WAIT_TIMEOUT_SECONDS)
            return result

        monkeypatch.setattr(rig.app.desired_state, "fail_harness_removal", gated_fail)

        assert not rig.actor.close_runtime(0.2)
        assert first_committed.wait(WAIT_TIMEOUT_SECONDS)

        release_first.set()
        rig.launcher.release.set()
        wait_until(
            lambda: rig.actor._io.in_flight == 0, timeout=WAIT_TIMEOUT_SECONDS
        )

        assert rig.actor.close_runtime(WAIT_TIMEOUT_SECONDS)
        assert not _rejected_persistence_events(rig)
        assert not rig.app.desired_state.load().lifecycle_receipts
        assert not rig.app.desired_state.load().harnesses
        assert rig.actor.read_harness(rig.key) is None
        assert rig.actor.read_harness(key2) is None
        failed_attempts = _failed_attempt_tokens(rig)
        assert req1.attempt_token in failed_attempts
        assert req2.attempt_token in failed_attempts
    finally:
        release_first.set()
        rig.launcher.release.set()
        rig.app._harnesses = None
        rig.close()


def test_close_runtime_tears_down_persistence_when_actor_cannot_admit(
    tmp_path: Path,
) -> None:
    """When actor admission is closed, close_runtime still tears down persistence."""
    rig = RemoveRig(tmp_path, "H")
    try:
        rig.start()
        assert rig.actor._persistence is not None
        assert not rig.actor._persistence._effects.snapshot().closed
        assert rig.actor._cell.stop(timeout=WAIT_TIMEOUT_SECONDS)
        assert rig.actor._handle is not None

        assert not rig.actor.close_runtime(WAIT_TIMEOUT_SECONDS)
        assert rig.actor._persistence._effects.snapshot().closed
        assert rig.actor._handle is None
    finally:
        rig.launcher.release.set()
        rig.app._harnesses = None
        rig.close()
