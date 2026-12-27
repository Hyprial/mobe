"""F1 (PR #332): a restore batch must settle even when a lifecycle effect
owns one of its targets.

The defect, on baseline f6598d1: ``_on_restore`` reported a lifecycle-owned
target as ``deferred`` and moved on, but left the key in ``batch.pending``;
``_finish_start_attempt`` -- the only place that empties ``pending`` -- runs
only for admitted starts, so the batch never completed, ``HarnessRestoreCompleted``
never fired, and the facade's then-unbounded settlement wait blocked forever.
The daemon's gate never opened: ``handle()``
admitted only ping/shutdown and answered everything else ``DAEMON_RESTORING``.

Two doors reached that state, both pinned here:

* door 1 -- the lifecycle claim lands before the restore command is
  processed (``_on_restore`` sees the key in ``_lifecycle_effect_resources``);
* door 2 -- the claim lands while a key sits in ``batch.queued`` (admission
  drains one settlement at a time), so ``_begin_start``'s lifecycle guard
  silently returned for a key the batch still counted as pending.

And the wait ceiling: U7 removed the flat 45s wall clock; its replacement is
derived, not constant -- every key now has a disposition owner (immediate
deferred settle, or a start bounded by the per-start settlement timer), so
the facade waits at most ``ceil(targets / width) + 1`` rounds of one start
timeout, and converts a lost settlement into ``TimeoutError`` on the
degraded-start path instead of a gate that never opens.

Decision (KP-259): under CI load, a 1.0s per-start timeout can elapse before
``_GateLauncher`` completes (gate run 48241829442). The door-1 deferred
settlement tests exercise lifecycle-claim deferral rather than start timeouts,
so ``_RESTORE_START_TIMEOUT_SECONDS`` is set to 30.0s; bounded return is still
enforced by the ``elapsed < 5.0`` assertion.
"""

from __future__ import annotations
from tests.support.actor_hosts import module_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from collections.abc import Mapping
import inspect
import threading
import time
from typing import Any, Iterator

import pytest

from mobe.core.runtime.ports import StoredLifecycleReceipt
from mobe.core.app.state_persistence.impl.desired_state_io import (
    DesiredStateOperation,
)
from mobe.core.runtime.agent.desired_state import DesiredState, DesiredStateStore
from mobe.kernel.impl.contracts.ports import PortAdmission
from mobe.kernel import HarnessLaunchSpec
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.runtime.ports import (
    HarnessLaunchProjection,
    HarnessRestoreCompleted,
    RestoreHarnessesCommand,
)
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime

_RESTORE_START_TIMEOUT_SECONDS = 30.0


class _FakeProcess:
    @property
    def running(self) -> bool:
        return True

    @property
    def pid(self) -> int | None:
        return None

    def stop(self) -> None:
        return None


class _StubDesiredState:
    """Minimal desired-state stub covering actor startup reads and restore failure writes.

    Same seam the repro (``docs/notes/repro/test_repro_restore_hang_pr332.py``)
    uses: the actor constructor seeds its lifecycle-claim set from the two
    incomplete-lifecycle readers, and ``_persist_restore_failure`` commits
    failed status through ``mark_harness_failed`` followed by ``load`` in
    ``DesiredStateIoPort._execute_owned``.
    """

    def __init__(
        self,
        incomplete: set[str],
        rows: Mapping[tuple[str, str, str | None], str] | None = None,
    ) -> None:
        self._incomplete = tuple(sorted(incomplete))
        self._rows: dict[tuple[str, str, str | None], str] = dict(rows or {})
        self._lock = threading.Lock()

    def load(self) -> DesiredState:
        with self._lock:
            items = tuple(
                sorted(
                    self._rows.items(),
                    key=lambda item: (item[0][0], item[0][1], item[0][2] or ""),
                )
            )
        return DesiredState(
            harnesses=tuple(
                HarnessLaunchSpec(
                    harness=harness,
                    name=name,
                    headless=True,
                    member=member,
                    status=status,
                )
                for (harness, name, member), status in items
            )
        )

    def mark_harness_failed(
        self, harness: str, name: str, member: str | None = None
    ) -> bool:
        key = (harness, name, member)
        with self._lock:
            if key not in self._rows:
                return False
            self._rows[key] = "failed"
            return True

    def incomplete_harness_lifecycle_resources(self) -> tuple[str, ...]:
        return self._incomplete

    def incomplete_harness_lifecycle_receipts(
        self,
    ) -> tuple[StoredLifecycleReceipt, ...]:
        return ()


class _GateLauncher:
    """First-named start blocks until released; the rest return immediately.

    The block is what holds a fleet of three at admission width one with the
    second target still sitting in ``batch.queued`` -- the window door 2
    needs, reached deterministically instead of by racing the actor.
    """

    def __init__(self, gated: str) -> None:
        self._gated = gated
        self.entered = threading.Event()
        self.release = threading.Event()
        self.contacted: list[str] = []
        self._lock = threading.Lock()

    def start(self, spec: HarnessLaunchSpec) -> _FakeProcess:
        with self._lock:
            self.contacted.append(spec.name)
        if spec.name == self._gated:
            self.entered.set()
            self.release.wait(timeout=10.0)
        return _FakeProcess()


class _FailingLauncher:
    """Raises immediately on the named target so restore failure is deterministic."""

    def __init__(self, failing: str) -> None:
        self._failing = failing

    def start(self, spec: HarnessLaunchSpec) -> _FakeProcess:
        if spec.name == self._failing:
            raise RuntimeError(f"synthetic start failure for {spec.name}")
        return _FakeProcess()


def _specs(count: int, *, harness: str = "fake") -> tuple[HarnessLaunchSpec, ...]:
    return tuple(
        HarnessLaunchSpec(harness=harness, name=f"c{index:02d}", headless=True)
        for index in range(count)
    )


def _wait_for(predicate: Any, timeout: float = 5.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, f"{what} never happened"
        time.sleep(0.02)


@pytest.fixture(name="runtimes")
def _runtimes() -> Iterator[list[ManagedHarnessRuntime]]:
    created: list[ManagedHarnessRuntime] = []
    yield created
    for runtime in created:
        runtime.stop(2.0)


# --------------------------------------------------------------------------- #
# Door 1: the claim precedes the restore command.
# --------------------------------------------------------------------------- #


def test_restore_returns_when_a_lifecycle_effect_owns_one_target(
    runtimes: list[ManagedHarnessRuntime],
) -> None:
    """Spec's named test: 3 targets, 1 lifecycle-owned => bounded return.

    ``restore()`` must come back (the repro hung here for 5s+ on f6598d1),
    the deferred target must appear in the readiness reports, and the
    summary must account for every attempted target -- no unexplained
    remainder between attempted and restored+failed+deferred.
    """

    managed = ManagedHarnessRuntime(
        _GateLauncher(gated="none"),
        start_timeout_seconds=_RESTORE_START_TIMEOUT_SECONDS,
        start_max_workers=2,
        restart_backoff_seconds=0.0,
        desired_state=_StubDesiredState({"fake:c01"}),
    )
    runtimes.append(managed)

    started = time.monotonic()
    summary = managed.restore(_specs(3))
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, "restore() must return in bounded time"
    assert summary.attempted == 3
    assert summary.restored == 2
    assert summary.failed == 0
    assert summary.deferred == 1
    reports = managed.drain_readiness_reports()
    by_source = {report.source: report for report in reports}
    assert len(reports) == 3, "one report per desired target, deferred included"
    assert by_source["fake:c01"].verdict == "deferred"
    assert by_source["fake:c01"].phase == "connector-up"
    assert by_source["fake:c00"].verdict == "ready"
    assert by_source["fake:c02"].verdict == "ready"
    running = sum(1 for row in managed.status() if row.get("running"))
    assert running == 2


def test_restore_survives_a_start_slower_than_one_second(
    runtimes: list[ManagedHarnessRuntime],
) -> None:
    """A lifecycle-deferred restore batch tolerates a target taking 1.5s to start.

    Reproduces the CI load timing of
    ``test_restore_returns_when_a_lifecycle_effect_owns_one_target`` by gating
    ``c00`` for 1.5s against the shared ``_RESTORE_START_TIMEOUT_SECONDS``.
    """

    launcher = _GateLauncher(gated="c00")
    managed = ManagedHarnessRuntime(
        launcher,
        start_timeout_seconds=_RESTORE_START_TIMEOUT_SECONDS,
        start_max_workers=2,
        restart_backoff_seconds=0.0,
        desired_state=_StubDesiredState({"fake:c01"}),
    )
    runtimes.append(managed)

    timer = threading.Timer(1.5, launcher.release.set)
    timer.daemon = True
    timer.start()
    try:
        summary = managed.restore(_specs(3))
        assert (
            summary.attempted,
            summary.restored,
            summary.failed,
            summary.deferred,
        ) == (3, 2, 0, 1)
    finally:
        timer.cancel()
        launcher.release.set()


def test_a_batch_of_only_deferred_targets_still_completes() -> None:
    """The all-deferred edge: no admitted start exists to drain the batch.

    Before F1 this emitted no ``HarnessRestoreCompleted`` at all -- the
    deferred loop skipped every key, ``queued`` stayed empty, and the
    pending set never drained.  The batch owes completion however it is
    dispositioned.
    """

    events: list[object] = []
    actor = HarnessRuntimeActor(_GateLauncher(gated="none"), event_sink=events.append, actor_host_fallback=module_actor_host_registry, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    try:
        actor._lifecycle_effect_resources.update({"fake:c00", "fake:c01"})
        assert (
            actor.submit(
                RestoreHarnessesCommand(
                    "restore-all-deferred",
                    tuple(
                        HarnessLaunchProjection("fake", f"c{index:02d}", True)
                        for index in range(2)
                    ),
                )
            )
            is PortAdmission.ACCEPTED
        )

        def completed() -> bool:
            return any(
                isinstance(event, HarnessRestoreCompleted)
                and event.correlation_id == "restore-all-deferred"
                for event in events
            )

        _wait_for(completed, what="all-deferred batch completion")
        (event,) = [
            item
            for item in events
            if isinstance(item, HarnessRestoreCompleted)
            and item.correlation_id == "restore-all-deferred"
        ]
        assert (event.result.attempted, event.result.restored, event.result.failed) == (
            2,
            0,
            0,
        )
        assert event.result.deferred == 2
    finally:
        actor.close_runtime(2.0)


# --------------------------------------------------------------------------- #
# Door 2: the claim lands while the key sits in the batch queue.
# --------------------------------------------------------------------------- #


def test_queued_target_claimed_by_a_lifecycle_effect_settles_deferred(
    runtimes: list[ManagedHarnessRuntime],
) -> None:
    """Width 1: c01 is claimed while it waits in ``batch.queued``.

    ``_begin_start``'s lifecycle guard used to return silently for such a
    key -- out of ``queued``, still in ``pending``, no start, no report, no
    completion.  The claim's own saga owns the target now, so the round
    hands it over as deferred and never starts it here.
    """

    launcher = _GateLauncher(gated="c00")
    managed = ManagedHarnessRuntime(
        launcher,
        start_timeout_seconds=2.0,
        start_max_workers=1,
        restart_backoff_seconds=0.0,
    )
    runtimes.append(managed)

    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["summary"] = managed.restore(_specs(3))
        except BaseException as error:  # noqa: BLE001
            result["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        # c00 is admitted and blocked inside the launcher; c01 and c02 sit
        # in batch.queued.  Claim c01 exactly now -- before any settlement
        # can admit it.
        assert launcher.entered.wait(timeout=5.0), "gated start never began"
        managed._actor._lifecycle_effect_resources.add("fake:c01")
        launcher.release.set()

        thread.join(timeout=5.0)
        assert not thread.is_alive(), (
            "restore() still blocked: the queued-then-claimed target was "
            "stranded in batch.pending by _begin_start's silent return"
        )
        assert "error" not in result
        summary = result["summary"]
        assert (summary.attempted, summary.restored, summary.failed) == (3, 2, 0)
        assert summary.deferred == 1
        assert launcher.contacted == ["c00", "c02"], (
            "the lifecycle-claimed target must not be started by the "
            "restore round; the claiming saga starts it through the "
            "lifecycle path"
        )
        by_source = {
            report.source: report for report in managed.drain_readiness_reports()
        }
        assert by_source["fake:c01"].verdict == "deferred"
    finally:
        launcher.release.set()
        thread.join(timeout=5.0)


# --------------------------------------------------------------------------- #
# The settlement ceiling: derived, not the flat 45s constant U7 removed.
# --------------------------------------------------------------------------- #


def test_settlement_budget_is_derived_from_fleet_width_and_start_timeout(
    runtimes: list[ManagedHarnessRuntime],
) -> None:
    """``(ceil(targets / width) + 1) x 3 x start timeout`` -- and no ceiling when
    start timers are disabled (that is the operator's opt-out; no deadline
    is invented for them).  Seven targets at width four need two rounds plus
    the margin round; an empty restore still owes the margin round."""

    managed = ManagedHarnessRuntime(
        _GateLauncher(gated="none"),
        start_timeout_seconds=2.0,
        start_max_workers=4,
    )
    runtimes.append(managed)
    budget = managed._actor.restore_settlement_budget

    assert budget(7) == 18.0
    assert budget(8) == 18.0
    assert budget(1) == 12.0
    assert budget(0) == 6.0

    untimed = ManagedHarnessRuntime(
        _GateLauncher(gated="none"),
        start_timeout_seconds=0.0,
    )
    runtimes.append(untimed)
    assert untimed._actor.restore_settlement_budget(5) is None


def test_lost_settlement_times_out_within_the_derived_budget(
    runtimes: list[ManagedHarnessRuntime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backstop's whole job: a settlement that never arrives (a bug --
    after F1 every key has a disposition owner) surfaces as a
    ``TimeoutError`` feeding the daemon's degraded-start path, not as a
    gate that stays closed forever.

    The lost settlement is produced by dropping the start-timer command --
    the one signal that would have dispositioned the blocked start -- which
    is exactly the class of loss the backstop exists for.  The derived budget
    is ``(ceil(1/1) + 1) x 3 x 0.2s`` = 1.2s: bounded at all, which replaces
    the ceiling U7 deleted.  It must not end before the start limit either.
    """

    launcher = _GateLauncher(gated="c00")
    managed = ManagedHarnessRuntime(
        launcher,
        start_timeout_seconds=0.2,
        start_max_workers=1,
        restart_backoff_seconds=0.0,
    )
    runtimes.append(managed)

    real_emit = managed._actor._emit_completion

    def drop_start_timers(command: object) -> None:
        from mobe.core.runtime.harness.runtime.ports import HarnessStartTimerElapsedCommand

        if isinstance(command, HarnessStartTimerElapsedCommand):
            return  # the settlement signal is lost
        real_emit(command)

    monkeypatch.setattr(managed._actor, "_emit_completion", drop_start_timers)

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        managed.restore((_specs(1)))
    elapsed = time.monotonic() - started

    assert 1.0 < elapsed < 3.0


def test_restore_wait_is_locally_bounded_when_start_timers_are_disabled(
    runtimes: list[ManagedHarnessRuntime],
) -> None:
    """Disabling effect timers does not permit an unbounded facade wait."""

    launcher = _GateLauncher(gated="c00")
    managed = ManagedHarnessRuntime(
        launcher,
        start_timeout_seconds=0.0,
        start_max_workers=1,
        restart_backoff_seconds=0.0,
    )
    managed._facade._reply_timeout = 0.05
    runtimes.append(managed)
    assert managed._actor.restore_settlement_budget(1) is None

    with pytest.raises(TimeoutError) as raised:
        managed.restore(_specs(1))
    receipt = raised.value.receipt
    assert receipt.targets == ("fake:c00",)

    launcher.release.set()
    deadline = time.monotonic() + 5.0
    while managed._facade.recover_restore(receipt) is None:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert managed._facade.recover_restore(receipt).restored == 1


def test_restore_settles_when_one_target_fails_to_start(
    runtimes: list[ManagedHarnessRuntime],
) -> None:
    """A start failure during restore persists failed status and settles cleanly.

    Uses a launcher that raises synchronously for one target instead of relying
    on a start timeout race, exercising the actor's ``_persist_restore_failure``
    path against ``_StubDesiredState``.
    """

    stub = _StubDesiredState(
        set(),
        rows={
            ("codex", "c00", None): "running",
            ("codex", "c01", None): "running",
            ("codex", "c02", None): "running",
        },
    )
    managed = ManagedHarnessRuntime(
        _FailingLauncher(failing="c01"),
        start_timeout_seconds=1.0,
        start_max_workers=2,
        restart_backoff_seconds=0.0,
        desired_state=stub,
    )
    runtimes.append(managed)

    started = time.monotonic()
    summary = managed.restore(_specs(3, harness="codex"))
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, "restore() must return in bounded time"
    assert summary.attempted == 3
    assert summary.restored == 2
    assert summary.failed == 1
    assert summary.deferred == 0
    reports = managed.drain_readiness_reports()
    by_source = {report.source: report for report in reports}
    assert len(reports) == 3
    assert by_source["codex:c01"].verdict == "failed"
    assert by_source["codex:c01"].phase == "connector-up"
    assert by_source["codex:c00"].verdict == "ready"
    assert by_source["codex:c02"].verdict == "ready"
    running = sum(1 for row in managed.status() if row.get("running"))
    assert running == 2
    assert stub._rows[("codex", "c01", None)] == "failed"
    assert stub._rows[("codex", "c00", None)] == "running"
    assert stub._rows[("codex", "c02", None)] == "running"
    assert stub.mark_harness_failed("codex", "missing") is False
    assert ("codex", "missing", None) not in stub._rows


def test_stub_desired_state_matches_store_contract() -> None:
    """Verify ``_StubDesiredState`` matches ``DesiredStateStore`` and covers restore paths.

    Checks two invariants:

    1. Every public method (not prefixed with ``_``) on ``_StubDesiredState``
       exists on ``DesiredStateStore`` with identical parameter names, kinds,
       defaults, parameter annotations, and return annotation (compared as
       strings under ``from __future__ import annotations`` with canonical type
       names).
    2. ``_StubDesiredState`` implements every method reachable on the restore
       path: the actor constructor's lifecycle readers
       (``incomplete_harness_lifecycle_resources``,
       ``incomplete_harness_lifecycle_receipts``), the post-write snapshot read
       (``load``) invoked by ``DesiredStateIoPort._execute_owned``, and
       ``DesiredStateOperation.MARK_HARNESS_FAILED.value``.

    ``record_harness_restore_settlement`` and ``harness_restore_settlement`` are
    deliberately excluded from both the stub and the required set because
    ``HarnessRuntimeActor`` enables durable restore settlement via ``hasattr``
    checks on those two methods, which would alter the execution path of the
    existing restore settlement tests.
    """

    stub_methods = {
        name: value
        for name, value in inspect.getmembers(_StubDesiredState, predicate=callable)
        if not name.startswith("_")
    }
    assert stub_methods

    for name, stub_method in stub_methods.items():
        assert hasattr(DesiredStateStore, name), (
            f"_StubDesiredState.{name} does not exist on DesiredStateStore"
        )
        prod_method = getattr(DesiredStateStore, name)
        stub_sig = inspect.signature(stub_method)
        prod_sig = inspect.signature(prod_method)
        stub_params = [
            (param.name, param.kind, param.default, param.annotation)
            for param in stub_sig.parameters.values()
        ]
        prod_params = [
            (param.name, param.kind, param.default, param.annotation)
            for param in prod_sig.parameters.values()
        ]
        assert stub_params == prod_params, (
            f"parameter signature mismatch for {name}: stub={stub_sig} prod={prod_sig}"
        )
        assert stub_sig.return_annotation == prod_sig.return_annotation, (
            f"return annotation mismatch for {name}: "
            f"stub={stub_sig.return_annotation!r} prod={prod_sig.return_annotation!r}"
        )

    reachable_methods = {
        "incomplete_harness_lifecycle_resources",
        "incomplete_harness_lifecycle_receipts",
        "load",
        DesiredStateOperation.MARK_HARNESS_FAILED.value,
    }
    missing = reachable_methods - set(stub_methods)
    assert not missing, f"_StubDesiredState is missing restore-reachable methods: {sorted(missing)}"

    excluded_methods = {
        DesiredStateOperation.RECORD_HARNESS_RESTORE_SETTLEMENT.value,
        "harness_restore_settlement",
    }
    unexpected = excluded_methods & set(stub_methods)
    assert not unexpected, (
        f"_StubDesiredState must not expose durable settlement hooks: {sorted(unexpected)}"
    )
