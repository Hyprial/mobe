"""Headless worker session persistence: record -> restart -> resume.

The daemon persists each managed worker's native session/thread ref into
desired state (``sessionRef``) so a daemon restart resumes the conversation
instead of cold-starting every connector. Claude refuses a dead resume target;
the legacy Pi and Codex recovery contracts below remain separate.

Reduced fake-worker environments preserve an ambient SYSTEMROOT when present;
all session and failure-injection variables retain their existing meanings.

Decision (S9 layer C/E, 2026-12-09): the sibling-preserving compensation case
pinned ``_compensate_replace`` of the deleted ``replaceInteractive`` switch and
is deleted with it.
"""

from __future__ import annotations

from tests.support.runtime.cell_delivery import AdmittingCellDelivery

import os
import time
from pathlib import Path

import pytest

from mobe.core.app import (
    DaemonEventBridge,
    DesiredStateStore,
    HarnessLaunchSpec,
    ManagedHarnessRuntime,
)



# --------------------------------------------------------------------------- #
# Desired-state store: the dedicated session-ref write path
# --------------------------------------------------------------------------- #


def _pi_spec(name: str = "worker", **kwargs: object) -> HarnessLaunchSpec:
    return HarnessLaunchSpec(harness="pi", name=name, headless=True, **kwargs)  # type: ignore[arg-type]


def test_sync_session_refs_updates_only_the_ref(tmp_path: Path) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(
        _pi_spec(args=("--model", "gpt-5.5"), cwd="/work", nickname="brick")
    )

    store.sync_harness_session_refs({("pi", "worker", "worker"): "session-1"})

    spec = store.load().harnesses[0]
    assert spec.session_ref == "session-1"
    # Every operator-owned field survives the runtime write-back untouched.
    assert spec.args == ("--model", "gpt-5.5")
    assert spec.cwd == "/work"
    assert spec.nickname == "brick"


def test_sync_session_refs_ignores_harnesses_absent_from_desired_state(
    tmp_path: Path,
) -> None:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(_pi_spec())

    store.sync_harness_session_refs({("codex", "ghost", "ghost"): "thread-9"})

    assert store.load().harnesses[0].session_ref is None


def test_sync_session_refs_skips_the_write_when_nothing_changed(
    tmp_path: Path,
) -> None:
    from mobe.core.runtime.agent.desired_state.sqlite import DesiredStateSqliteShadow

    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(_pi_spec())
    store.sync_harness_session_refs({("pi", "worker", "worker"): "session-1"})

    # "Nothing changed => nothing written": the store's only write path is
    # the SQLite transaction, so a no-op sync must never reach it.
    def _boom(document: object) -> None:
        raise AssertionError("a no-op sync must not write")

    original = DesiredStateSqliteShadow.write_document
    DesiredStateSqliteShadow.write_document = _boom  # type: ignore[method-assign]
    try:
        store.sync_harness_session_refs({("pi", "worker", "worker"): "session-1"})
    finally:
        DesiredStateSqliteShadow.write_document = original  # type: ignore[method-assign]
    assert store.load().harnesses[0].session_ref == "session-1"


def test_operator_restart_clears_the_persisted_ref(tmp_path: Path) -> None:
    """`mobe agent start` replaces the whole spec (ref absent) -- the operator's
    escape hatch to a deliberately fresh session must keep working."""

    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(_pi_spec())
    store.sync_harness_session_refs({("pi", "worker", "worker"): "session-1"})
    assert store.load().harnesses[0].session_ref == "session-1"

    store.upsert_harness(_pi_spec(args=("--model", "fresh")))

    spec = store.load().harnesses[0]
    assert spec.session_ref is None
    assert spec.args == ("--model", "fresh")


# --------------------------------------------------------------------------- #
# Runtime: learned refs are persisted, and a restart restores with the ref
# --------------------------------------------------------------------------- #


class _FakeTransport:
    def declare_liveliness(self, key: str) -> object:
        raise AssertionError("no mailbox expected")

    def close(self) -> None:
        pass


class _FakeInbox:
    def retry_due(self) -> list[object]:
        return []

    def prune_inbox(self) -> list[object]:
        return []

    def pending_messages(self, actor: str) -> list[object]:
        return []

    def close(self) -> None:
        pass


class _SessionProcess:
    """Minimal managed process exposing a runtime-learned session ref."""

    def __init__(self, session_ref: str | None) -> None:
        self.running = True
        self.session_ref = session_ref
        self.last_error = None

    def stop(self) -> None:
        self.running = False


class _SessionLauncher:
    def __init__(self, session_ref: str | None) -> None:
        self.session_ref = session_ref
        self.specs: list[HarnessLaunchSpec] = []
        self.processes: list[_SessionProcess] = []

    def start(self, spec: HarnessLaunchSpec) -> _SessionProcess:
        self.specs.append(spec)
        process = _SessionProcess(self.session_ref)
        self.processes.append(process)
        return process


def _runtime(
    tmp_path: Path, launcher: _SessionLauncher, *, actor_host
) -> tuple[DaemonEventBridge, DesiredStateStore]:
    store = DesiredStateStore(tmp_path / "desired-state.json")
    harnesses = ManagedHarnessRuntime(launcher, desired_state=store)
    runtime = DaemonEventBridge(
        state_dir=tmp_path,
        node_id="node-1",
        desired_state=store,
        transport=_FakeTransport(),  # type: ignore[arg-type]
        inbox=_FakeInbox(),  # type: ignore[arg-type]
        harnesses=harnesses, actor_host=actor_host,
        cell_delivery=AdmittingCellDelivery(),
    )
    return runtime, store


def test_learned_session_ref_is_persisted_and_resumed_after_restart(
    tmp_path: Path, *, actor_host
) -> None:
    launcher = _SessionLauncher(session_ref=None)
    runtime, store = _runtime(tmp_path, launcher, actor_host=actor_host)
    store.upsert_harness(_pi_spec())
    runtime.harnesses.restore(store.load().harnesses)
    runtime.start()
    try:
        # The connector learns its session id only once it is up.
        launcher.processes[0].session_ref = "learned-session-1"
        runtime.on_timer()

        persisted = store.load().harnesses[0]
        assert persisted.session_ref == "learned-session-1"
    finally:
        runtime.stop()

    # Simulated daemon restart: a fresh runtime over the same state dir
    # restores the harness WITH the persisted ref on the launch spec.
    restart_launcher = _SessionLauncher(session_ref="learned-session-1")
    restarted, _store = _runtime(tmp_path, restart_launcher, actor_host=actor_host)
    restarted.harnesses.restore(_store.load().harnesses)
    restarted.start()
    try:
        [restored_spec] = restart_launcher.specs
        assert restored_spec.session_ref == "learned-session-1"
    finally:
        restarted.stop()


@pytest.mark.parametrize("members", [("helper",), ("worker", "helper"), ("helper", "lead")])
def test_learned_sessions_stay_with_each_member_after_restart(
    tmp_path: Path, members: tuple[str, ...], actor_host
) -> None:
    expected = {member: f"session-{member}" for member in members}

    class Launcher(_SessionLauncher):
        def start(self, spec: HarnessLaunchSpec) -> _SessionProcess:
            process = super().start(spec)
            process.session_ref = expected[spec.member or spec.name]
            return process

    runtime, store = _runtime(tmp_path, Launcher(None), actor_host=actor_host)
    for member in members:
        store.upsert_harness(_pi_spec(member=member))
    runtime.harnesses.restore(store.load().harnesses)
    runtime.start()
    try:
        observed = runtime.harnesses.reconcile_session_refs()
        assert observed == {("pi", "worker", member): ref for member, ref in expected.items()}
        runtime.on_timer()
    finally:
        runtime.stop()

    after = Launcher(None)
    restarted, reopened = _runtime(tmp_path, after, actor_host=actor_host)
    restarted.harnesses.restore(reopened.load().harnesses)
    restarted.start()
    try:
        assert len(after.specs) == len(members)
        assert {spec.member or spec.name: spec.session_ref for spec in after.specs} == expected
    finally:
        restarted.stop()


def test_session_ref_persist_failure_does_not_break_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, actor_host
) -> None:
    events: list[tuple[object, ...]] = []
    runtime, store = _runtime(tmp_path, _SessionLauncher(session_ref="s-1"), actor_host=actor_host)
    runtime._logger = lambda *args, **fields: events.append(args)
    store.upsert_harness(_pi_spec())
    runtime.harnesses.restore(store.load().harnesses)
    runtime.start()
    try:
        # Force the save to fail (a chmod-based approach is root-proof
        # neither in CI containers nor locally).
        def _boom(state: object) -> None:
            raise OSError("read-only state dir")

        monkeypatch.setattr(store, "save", _boom)
        runtime.on_timer()  # must not raise
        assert any("harness.session_ref.persist_failed" in args for args in events)
    finally:
        runtime.stop()


def test_an_unchanged_ref_is_not_sent_to_the_state_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, actor_host
) -> None:
    # Production 2026-10-05: once any worker held a ref, every reconcile pass
    # (~0.6/s) sent SyncHarnessSessionRefs to the single state writer, which
    # loaded the whole desired state twice to find nothing changed -- ~10% of
    # the writer.  A ref already persisted must not reach the writer at all.
    launcher = _SessionLauncher(session_ref="s-1")
    runtime, store = _runtime(tmp_path, launcher, actor_host=actor_host)
    store.upsert_harness(_pi_spec())
    runtime.harnesses.restore(store.load().harnesses)
    runtime.start()
    try:
        runtime.on_timer()
        assert store.load().harnesses[0].session_ref == "s-1"

        syncs: list[object] = []
        original = store.sync_harness_session_refs
        monkeypatch.setattr(
            store,
            "sync_harness_session_refs",
            lambda refs: syncs.append(refs) or original(refs),
        )
        runtime.on_timer()
        runtime.on_timer()
        assert syncs == []

        # A ref the connector re-learns still reaches the writer.
        launcher.processes[0].session_ref = "s-2"
        runtime.on_timer()
        assert len(syncs) == 1
        assert store.load().harnesses[0].session_ref == "s-2"
    finally:
        runtime.stop()


# --------------------------------------------------------------------------- #
# pi: --session-id is create-or-resume; a stored ref that pi cannot open
# falls back to a fresh id exactly once
# --------------------------------------------------------------------------- #


def _with_system_root(env: dict[str, str]) -> dict[str, str]:
    if "SYSTEMROOT" in os.environ:
        env.setdefault("SYSTEMROOT", os.environ["SYSTEMROOT"])
    return env


def _wait_for(predicate, description: str, timeout: float = 10.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {description}")


def test_desired_state_keeps_a_colon_session_ref_byte_for_byte(
    tmp_path: Path,
) -> None:
    """The stored ref is OUR key: pi's charset rule never back-pollutes
    desired state (the other jaw of #192's no-back-pollution clamp)."""

    store = DesiredStateStore(tmp_path / "desired-state.json")
    store.upsert_harness(_pi_spec())
    store.sync_harness_session_refs({("pi", "worker", "worker"): "squire:alw:usrb"})

    assert store.load().harnesses[0].session_ref == "squire:alw:usrb"


# --------------------------------------------------------------------------- #
# codex: thread/resume on restart; a definitively-missing thread cold-starts
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# claude: session_id pins fresh sessions, resume continues stored ones, and
# a dead resume target falls back to a fresh session inside the worker
# --------------------------------------------------------------------------- #
