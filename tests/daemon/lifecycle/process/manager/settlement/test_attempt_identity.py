"""A late completion must never finish another start, whatever its version says.

These cases guard a change that stops comparing versions.  They are green now
and must stay green.  Where a waiter is built by hand it accepts every version
that occurs, so only the correlation id, the attempt token and the generation
can keep a foreign completion out.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.app.correlation.correlation import CompletionReceipt, CorrelationEventRouter
from mobe.core.app.lifecycle.lifecycle_coordinator import LifecycleCoordinator
from mobe.core.app.lifecycle_manager import (
    LifecycleOperation,
    LifecyclePorts,
    LifecycleState,
    _LifecycleStore,
)
from mobe.core.runtime.harness.runtime.ports import HarnessMutationCompleted
from mobe.kernel import LifecycleMutationCompleted, MutationProvenance, StateDatabase
from mobe.kernel.impl.contracts.ports import PortAdmission

from ..support import TERMINAL_WAIT_SECONDS, _CompletionPorts, _settles, _spec
from .support import COMPLETION_TIMEOUT, HARNESS_ORDINAL, Rig

EVERY_VERSION = frozenset(range(16))


def _completed(attempt_token: str, *, generation: int = 1, version: int = 5) -> LifecycleMutationCompleted:
    correlation = f"lifecycle:{attempt_token}"
    return LifecycleMutationCompleted(
        correlation,
        attempt_token,
        generation,
        version,
        "harness",
        MutationProvenance(True, True, "resource"),
        HarnessMutationCompleted(correlation, generation, version, "codex:worker", True),
    )


@pytest.mark.parametrize(
    ("late", "late_generation", "waiting"),
    [
        pytest.param("old:forward:3", 1, "new:forward:3", id="older-start-of-the-same-agent"),
        pytest.param("same:forward:3", 1, "same:compensation:3", id="start-against-its-own-undo"),
        pytest.param("same:compensation:3", 1, "same:forward:3", id="undo-against-the-start"),
        pytest.param("same:forward:3", 1, "same:forward:3", id="same-attempt-older-actor-generation"),
    ],
)
def test_a_waiter_that_ignores_versions_still_refuses_a_foreign_completion(
    late: str, late_generation: int, waiting: str
) -> None:
    router = CorrelationEventRouter()
    generation = 2
    waiter = router.register(
        f"lifecycle:{waiting}",
        attempt_token=waiting,
        generation=generation,
        versions=EVERY_VERSION,
    )
    same_generation = late != waiting
    foreign = _completed(late, generation=generation if same_generation else late_generation)
    assert router.publish(foreign, attempt_token=late) is CompletionReceipt.STALE
    assert router.pending() == 1

    own = _completed(waiting, generation=generation)
    assert router.publish(own, attempt_token=waiting) is CompletionReceipt.COMMITTED
    assert waiter.wait(0.0) is own


def test_a_late_completion_of_the_first_start_does_not_finish_the_second(
    tmp_path: Path, actor_host: object
) -> None:
    """The same Agent is started, stopped and started again on the real parts."""

    rig = Rig(tmp_path, actor_host, launch_seconds=0.0, store_delay=0.0)
    try:
        rig.submit(LifecycleOperation.create("first", _spec()))
        assert rig.wait("first").state is LifecycleState.COMPLETED
        first_token = f"first:forward:{HARNESS_ORDINAL}"
        old = rig.completions(first_token)[-1].event
        rig.submit(LifecycleOperation.deactivate("stop", _spec()))
        assert rig.wait("stop").state is LifecycleState.COMPLETED

        rig.launcher.gate.clear()
        rig.submit(LifecycleOperation.create("second", _spec()))
        assert _settles(lambda: rig.launcher.starts == 2)
        assert _settles(lambda: rig.router.pending() == 1)
        for version in range(rig.client.version + 5):
            late = replace(old, version=version)  # type: ignore[type-var]
            assert rig.router.publish(late, attempt_token=first_token) is CompletionReceipt.STALE
        assert rig.coordinator.result("second").state is LifecycleState.RUNNING
        assert not rig.journal.effect_done("second", "harness.ensure", "forward")

        rig.launcher.gate.set()
        assert rig.wait("second").state is LifecycleState.COMPLETED
        assert rig.launcher.starts == 2
    finally:
        rig.close()


def test_a_restarted_daemon_never_waits_for_the_interrupted_start_again(
    tmp_path: Path, actor_host: object
) -> None:
    """Its attempt token is the only one that could return, and it is not reused."""

    database = tmp_path / "journal.sqlite3"
    operation = LifecycleOperation.create("interrupted", _spec())
    before = _LifecycleStore(StateDatabase(database))
    before.reserve(operation)
    names = ("agent.create", "route.persona.ensure", "agent.bind", "harness.ensure")
    for ordinal, name in enumerate(names):
        token = f"interrupted:forward:{ordinal}"
        before.prepare_effect("interrupted", ordinal, name, "forward", f"lifecycle:{token}", token)
        if ordinal == HARNESS_ORDINAL:
            before.mark_dispatched("interrupted", name, "forward")
        else:
            before.complete_effect(
                "interrupted", name, "forward", f"lifecycle:{token}",
                provenance=MutationProvenance(True, True, f"resource:{ordinal}"),
            )

    router = CorrelationEventRouter()
    ports = _CompletionPorts(router)
    after = LifecycleCoordinator(
        database,
        LifecyclePorts(ports, ports, ports),
        router,
        completion_timeout=COMPLETION_TIMEOUT,
        actor_host=actor_host,
    )
    try:
        assert after.wait("interrupted", TERMINAL_WAIT_SECONDS).state is LifecycleState.COMPENSATED
        assert after.submit(operation) is PortAdmission.ACCEPTED
        assert after.wait("interrupted", TERMINAL_WAIT_SECONDS).state is LifecycleState.COMPENSATED
        tokens = [request.attempt_token for request in ports.requests]
        assert tokens and all(":compensation:" in token for token in tokens), tokens
        late_token = f"interrupted:forward:{HARNESS_ORDINAL}"
        assert router.publish(_completed(late_token), attempt_token=late_token) is CompletionReceipt.STALE
    finally:
        after.drain(5.0)
