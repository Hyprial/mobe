"""In-process daemon with real boot and cell wiring and an isolated terminal host."""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.actors.cell_admin.service import update_agent_cell
from mobe.core.app.application.wiring import transport
from mobe.core.app.composition.cells.own_member import POLICY_APPLIED_EVENT, POLICY_APPLY_FAILED_EVENT
from mobe.core.app.composition.cells.reconcile import live_member_digest
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import launch_resource_token, live_terminal_digest
from mobe.core.domain.cells.kinds.agent import Agent
from mobe.core.domain.cells.model import Cell, CellMember, thaw_json
from mobe.core.domain.cells.ports import MemberTurnSet
from mobe.core.domain.cells.reconcile import CellReconcileState, ReconcileMemberPhase
from mobe.core.domain.cells.reconcile.policy import policy_digest
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.runtime.ports import HarnessRestoreCompleted
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.core.runtime.ports.harness.worker_channel import WorkerChannel
from mobe.kernel import HarnessLaunchSpec, ProcessLiveness, ProcessLivenessState, daemon_request_once
from tests.daemon.cells.actor.actor_support import wait_until
from tests.support.runtime._tmp import mobe_test_tmp_root
from tests.support.runtime.environment import UNIT_USER_ID

A = "alpha"
B = "beta"
P0 = ("Read",)
P1 = ("Grep",)
OBSERVE_SECONDS = 10.0


def digest(rules: tuple[str, ...]) -> str:
    return policy_digest(harness="claude", headless=False, allow=rules, deny=())


@dataclass(frozen=True)
class Target:
    agent: Agent
    spec: HarnessLaunchSpec

    @property
    def member(self) -> str:
        assert self.spec.member is not None
        return self.spec.member

    @property
    def key(self) -> str:
        return f"claude:{self.member}"

    @property
    def terminal_key(self) -> MemberTerminalKey:
        return MemberTerminalKey(self.agent.agent_id, self.member, "tui")


class Process:
    pid = None

    def __init__(self, host: TerminalHost, target: Target, spec: HarnessLaunchSpec, channel: WorkerChannel):
        self.host = host
        self.spec = spec
        self.session_ref = spec.session_ref
        self.worker_channel = channel
        self.running = False
        self.allow = channel.allowed_tools
        self.policy = policy_digest(
            harness=spec.harness, headless=spec.headless, allow=self.allow, deny=channel.disallowed_tools,
        )
        authority = channel.authority
        assert authority is not None and self.policy == authority.digest
        self.observed = ObservedTerminal(
            target.terminal_key, f"terminal-{uuid4().hex}", TerminalEvidence.LIVE,
            spec_digest=host.config_digest(target, spec, self.policy),
            core_id="test-core", launch_id=uuid4().hex,
        )

    def wait_ready(self, *, timeout: float = 5.0) -> bool:
        return self.running

    def liveness(self) -> ProcessLiveness:
        state = ProcessLivenessState.ALIVE if self.running else ProcessLivenessState.DEAD
        return ProcessLiveness(state, observed=True)

    def drain_results(self, limit: int | None = None) -> tuple[()]:
        return ()

    def stop(self) -> None:
        with self.host.lock:
            self.running = False
            self.host.events.append(("stop", self.spec.name, self.observed.ref))


class TerminalHost:
    def __init__(self, app: DaemonApplication, targets: dict[str, Target], *, hold_alpha: bool):
        self.app = app
        self.targets = targets
        self.hold_alpha = hold_alpha
        self.entered_alpha = threading.Event()
        self.release_alpha = threading.Event()
        self.returned_alpha = threading.Event()
        self.lock = threading.Lock()
        self.launches: list[Process] = []
        self.events: list[tuple[str, str, str]] = []
        self.peak: Counter[str] = Counter()
        self.closed = False

    def config_digest(self, target: Target, spec: HarnessLaunchSpec, policy: str) -> str:
        return live_member_digest(
            self.app, agent_id=target.agent.agent_id, member=target.member,
            env_ref=None, policy_digest=policy, live_spec=spec,
        )

    def start(self, spec: HarnessLaunchSpec, channel: WorkerChannel) -> Process:
        assert not spec.headless
        process = Process(self, self.targets[spec.name], spec, channel)
        with self.lock:
            first_alpha = spec.name == A and not self.entered_alpha.is_set()
            self.launches.append(process)
            self.events.append(("enter", spec.name, process.observed.ref))
            if first_alpha:
                self.entered_alpha.set()
        if first_alpha and self.hold_alpha:
            self.release_alpha.wait()
        with self.lock:
            process.running = True
            self.events.append(("start", spec.name, process.observed.ref))
            self.peak[spec.name] = max(
                self.peak[spec.name], sum(p.running for p in self.launches if p.spec.name == spec.name)
            )
        if first_alpha:
            self.returned_alpha.set()
        return process

    def member_snapshot(self, key: MemberTerminalKey) -> tuple[ObservedTerminal, ...]:
        return self.member_roles_snapshot((key,))

    def member_roles_snapshot(self, keys: tuple[MemberTerminalKey, ...]) -> tuple[ObservedTerminal, ...]:
        with self.lock:
            return tuple(p.observed for p in self.launches if p.running and p.observed.key in keys)

    def turns(self, agent_id: str, member: str) -> MemberTurnSet:
        rows = self.member_snapshot(MemberTerminalKey(agent_id, member, "tui"))
        return MemberTurnSet(launch_id=rows[0].launch_id if len(rows) == 1 else None, complete=True)

    def processes(self, name: str) -> tuple[Process, ...]:
        with self.lock:
            return tuple(p for p in self.launches if p.spec.name == name)

    def history(self, name: str) -> list[tuple[str, str]]:
        with self.lock:
            return [(event, ref) for event, actor, ref in self.events if actor == name]

    def close_for_daemon_shutdown(self) -> None:
        with self.lock:
            self.closed = True
            for process in self.launches:
                process.running = False


class Rig:
    def __init__(self, app: DaemonApplication, host: TerminalHost, patch: pytest.MonkeyPatch):
        self.app = app
        self.host = host
        self.patch = patch
        self.indexed: set[tuple[str, int]] = set()
        self.registered: list[tuple[str, tuple[str, ...]]] = []
        self.settled: list[tuple[str, str, bool | None]] = []
        self.completed: list[HarnessRestoreCompleted] = []
        self.effects: list[tuple[str, bool]] = []
        self.adoptions: list[tuple[str, int]] = []
        self.policy_failures: list[dict[str, object]] = []
        self.startup_errors: list[BaseException] = []

    @property
    def runtime(self) -> Any:
        return self.app.current_cell_runtime()

    @property
    def harnesses(self) -> HarnessPortClient:
        port = self.app._harnesses
        assert isinstance(port, HarnessPortClient)
        return port

    @property
    def coordinator(self) -> Any:
        return getattr(self.app, "_cell_reconcile_coordinator", None)

    @property
    def batch(self) -> str:
        return self.app._restore_settlement_id

    def target(self, name: str) -> Target:
        return self.host.targets[name]

    def boot_runtime(self, start_runtime: Callable[[], None]) -> None:
        start_runtime()
        assert self.runtime is not None
        assert self.coordinator is not None
        assert all(self.snapshot(name) is None for name in self.host.targets)
        self.observe()
        state = self.app.desired_state.load()
        for name, target in self.host.targets.items():
            assert launch_resource_token(state, target.spec)
            address = self.app._canonical_harness_uri(name, target.spec)
            binding = self.app._agent_liveness.binding(address)
            assert binding is not None and binding.runtime == "interactive"
            assert binding.session_id == target.spec.session_ref
            wait_until(lambda: self.runtime.lookup(target.agent.cell_id) is not None, timeout=OBSERVE_SECONDS)
            cell = self.cell(name)
            self.runtime.update(
                cell.cell_id, expect_revision=cell.revision,
                members=(CellMember(target.member, "harness"),),
                params={
                    **thaw_json(cell.params), "cell.entry": target.member,
                    "cell.members": {target.member: {"kind": "claude", "model": "sonnet", "allow": list(P0)}},
                },
            )
        self.runtime.run_once()
        self.app._require_orgfs_runtime().facade.spaces()
        assert not self.runtime.health().source_stale

    def observe(self) -> None:
        port = self.harnesses
        actor = port.actor
        effects = getattr(self.app, "_cell_reconcile_effects")
        register, settle, emit, submit, log = (
            port.register_restore, actor._settle_restore_key, actor._emit_event, effects.submit, self.app._log,
        )

        def registered(batch: str, specs: tuple[HarnessLaunchSpec, ...]) -> tuple[str, ...]:
            assert not self.app._restore_done.is_set()
            keys = register(batch, specs)
            self.registered.append((batch, keys))
            return keys

        batch_addresses: dict[str, str] = {}

        def settled(batch: str, key: str, *, success: bool | None) -> None:
            record = actor._restore_batches.get(batch)
            if record is not None:
                batch_addresses[batch] = record.correlation_id
            self.settled.append((batch_addresses.get(batch, batch), key, success))
            settle(batch, key, success=success)

        def emitted(event: object) -> None:
            if isinstance(event, HarnessRestoreCompleted):
                self.completed.append(event)
            emit(event)

        def submitted(intent: Any) -> None:
            self.effects.append((intent.agent_id, self.host.release_alpha.is_set()))
            submit(intent)

        def logged(level: str, component: str, event: str, **fields: Any) -> None:
            if event == POLICY_APPLIED_EVENT and fields.get("action") == "adopt":
                self.adoptions.append((fields["cell"], fields["revision"]))
            if event == POLICY_APPLY_FAILED_EVENT:
                keys = ("member", "revision", "action", "code", "rolledBack", "rollbackCode", "restarted")
                self.policy_failures.append({key: fields[key] for key in keys if key in fields})
            log(level, component, event, **fields)

        runtime = self.runtime
        assert runtime is not None

        def indexed(generation: int) -> None:
            snapshot = runtime.index()
            if snapshot.generation != generation:
                return
            self.indexed.update(
                (cell.cell_id, cell.revision) for target in self.host.targets.values()
                if (cell := snapshot.get(target.agent.cell_id)) is not None
            )

        self.patch.setattr(port, "register_restore", registered)
        self.patch.setattr(actor, "_settle_restore_key", settled)
        self.patch.setattr(actor, "_emit_event", emitted)
        self.patch.setattr(effects, "submit", submitted)
        self.patch.setattr(self.app, "_log", logged)
        runtime.on_index(indexed)

    def ipc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return daemon_request_once(method, params, socket_path=self.app.socket_path, timeout=2.0)

    def cell(self, name: str) -> Cell:
        cell = self.runtime.lookup(self.target(name).agent.cell_id)
        assert cell is not None, name
        return cell

    def snapshot(self, name: str) -> Any:
        coordinator = self.coordinator
        return None if coordinator is None else coordinator.snapshot(self.target(name).agent.cell_id)

    def update(self, name: str, rules: tuple[str, ...], *, expected: int) -> dict[str, Any]:
        cell = self.cell(name)
        member = self.target(name).member
        members = cell.param("cell.members")
        return update_agent_cell(self.app, {
            "name": name,
            "expectedRevision": expected,
            "params": {**thaw_json(cell.params), "cell.members": {
                **members, member: {**members[member], "allow": list(rules)},
            }},
        })

    def write_policy(self, name: str, rules: tuple[str, ...]) -> int:
        before = self.cell(name)
        receipt = self.update(name, rules, expected=before.revision)
        revision = receipt["revision"]
        assert receipt["ok"] and receipt["cellId"] == before.cell_id and revision > before.revision, receipt
        cell = self.cell(name)
        assert cell.revision == revision
        assert cell.param("cell.members")[self.target(name).member]["allow"] == list(rules)
        self.wait_for(lambda: (cell.cell_id, revision) in self.indexed, f"index notification for {name} r{revision}")
        return revision

    def wait_for(self, predicate: Callable[[], object], what: str) -> None:
        try:
            wait_until(predicate, timeout=OBSERVE_SECONDS)
        except AssertionError as error:
            self.add_diagnostics(error, f"Waiting for {what}")
            raise

    def wait_for_boot(self) -> None:
        self.wait_for(self.host.entered_alpha.is_set, "A entering the launcher")
        self.wait_for(lambda: self.running(B), "B running with its restored launch")
        assert self.app._restore_done.is_set()
        [(batch, keys)] = self.registered
        assert batch == self.batch and batch
        assert len(keys) == 2 and set(keys) == {self.target(A).key, self.target(B).key}, keys
        self.assert_live(B, P0)

    def running(self, name: str) -> bool:
        active = self.harnesses.actor.read_harness(self.target(name).key)
        return active is not None and active.running

    def assert_live(self, name: str, rules: tuple[str, ...]) -> str:
        target = self.target(name)
        assert self.running(name), f"{name} is not running in the harness actor"
        [process] = [p for p in self.host.processes(name) if p.running]
        policy = digest(rules)
        assert (process.allow, process.policy) == (rules, policy), (process.allow, process.policy)
        assert process.spec.session_ref == target.spec.session_ref, f"{name} changed session"
        expected = self.host.config_digest(target, target.spec, policy)
        observed = live_terminal_digest(self.app, target.agent.agent_id, target.member)
        assert observed == expected, f"{name} terminal digest: expected {expected}, observed {observed}"
        return expected

    def assert_applied(self, name: str, revision: int, rules: tuple[str, ...]) -> None:
        def ready() -> bool:
            snapshot = self.snapshot(name)
            return (
                snapshot is not None and snapshot.effective_revision == revision
                and snapshot.state is CellReconcileState.ACTIVE
                and any(
                    m.name == self.target(name).member and m.phase is ReconcileMemberPhase.READY
                    and m.running and m.admitting_work and m.policy_digest == digest(rules)
                    for m in snapshot.members
                )
            )

        try:
            wait_until(ready, timeout=OBSERVE_SECONDS)
            expected = self.assert_live(name, rules)
            [member] = self.snapshot(name).members
            assert member.active_digest == expected
        except Exception as error:
            self.add_diagnostics(error, f"Checking {name} against the policy from r{revision}")
            raise

    def assert_alpha_in_flight(self) -> None:
        assert self.host.entered_alpha.is_set(), "A never entered its launcher"
        assert not self.host.release_alpha.is_set(), "A was released"
        assert not self.host.returned_alpha.is_set(), "A's launcher returned"
        actor = self.harnesses.actor
        assert self.harnesses.restore_result(self.batch) is None, "the restore batch already completed"
        key = self.target(A).key
        assert not any(batch == self.batch and settled == key for batch, settled, _ in self.settled), (
            "A already settled in the restore batch"
        )
        status = actor.read_harness(key)
        assert status is not None and status.starting and not status.running, status
        started_at = self.app._restore_started_at
        assert started_at is not None, "the daemon restore thread did not start"
        now = time.monotonic()
        limit = actor._start_limit("restore")
        assert now < self.app._restore_deadline, "the daemon restore window expired"
        assert limit <= 0 or now < started_at + limit, "A's restore start window expired"

    def note_old_barrier_evidence(self, failure: Exception, revision: int) -> None:
        """Check the original red-point evidence before the fixture releases A."""
        try:
            assert self.runtime is not None and self.coordinator is not None, "cell runtime unavailable"
            cell = self.cell(B)
            assert cell.revision == revision and (cell.cell_id, revision) in self.indexed, (
                f"B's index does not show the CAS revision r{revision}"
            )
            member = self.target(B).member
            assert cell.param("cell.members")[member]["allow"] == list(P1), "B's document does not hold P1"
            processes = self.host.processes(B)
            assert len(processes) == 1, f"expected one B launch, observed {len(processes)}"
            original_ref = processes[0].observed.ref
            assert self.host.history(B) == [("enter", original_ref), ("start", original_ref)], (
                "B's original launch did not stay up without a stop"
            )
            self.assert_live(B, P0)
            assert not self.app._cell_reconcile_barrier.is_open, "the restore barrier is open"
            snapshot = self.snapshot(B)
            assert snapshot is None, f"B already has a reconcile snapshot: {snapshot!r}"
            agent_id = self.target(B).agent.agent_id
            effects = [effect for effect in self.effects if effect[0] == agent_id]
            assert not effects, f"B's reconcile path already submitted effects: {effects!r}"
            self.assert_alpha_in_flight()
        except Exception as evidence_error:
            self.add_diagnostics(
                failure, f"B's r1={revision} did not match the old restore barrier evidence: {evidence_error!r}",
            )
        else:
            failure.add_note(
                f"Old restore barrier evidence for B's r1={revision}: A is still starting within the time limit "
                "and unsettled, the barrier is closed, and B still runs its sole P0 launch without a "
                "reconcile snapshot or submitted effect."
            )

    def assert_settled(self) -> None:
        actor = self.harnesses.actor
        self.wait_for(lambda: actor.restore_result(self.batch), "original batch result")
        thread = self.app._restore_thread
        assert thread is not None
        self.wait_for(lambda: not thread.is_alive(), "background restore exiting")
        result = actor.restore_result(self.batch)
        assert result is not None
        assert (result.attempted, result.restored, result.failed, result.deferred) == (2, 2, 0, 0)
        assert Counter((key, success) for batch, key, success in self.settled if batch == self.batch) == {
            (target.key, True): 1 for target in self.host.targets.values()
        }
        [completed] = [event for event in self.completed if event.correlation_id == self.batch]
        reported = completed.result
        assert (reported.attempted, reported.restored, reported.failed, reported.deferred) == (2, 2, 0, 0)

    def add_diagnostics(self, failure: BaseException, context: str) -> None:
        try:
            detail = self.diagnostics()
        except Exception as error:
            detail = f"diagnostics unavailable ({error!r})"
        failure.add_note(f"{context}; {detail}; {POLICY_APPLY_FAILED_EVENT}={self.policy_failures!r}")

    def diagnostics(self) -> str:
        remaining = self.app._restore_deadline - time.monotonic()
        snapshots = (
            {name: self.snapshot(name) for name in (A, B)}
            if self.runtime is not None else "runtime closed or unavailable"
        )
        return (
            f"batch={self.batch!r}, registered={self.registered!r}, settled={self.settled!r}, "
            f"entered_A={self.host.entered_alpha.is_set()}, released_A={self.host.release_alpha.is_set()}, "
            f"returned_A={self.host.returned_alpha.is_set()}, "
            f"barrier_open={self.app._cell_reconcile_barrier.is_open}, remaining={remaining:.1f}s, "
            f"A={self.host.history(A)!r}, B={self.host.history(B)!r}, effects={self.effects!r}, "
            f"startup_errors={self.startup_errors!r}, snapshots={snapshots!r}"
        )


def _targets(app: DaemonApplication, root: Path) -> dict[str, Target]:
    targets = {}
    for name in (A, B):
        cwd = root / name
        cwd.mkdir()
        agent = app.agents.create(name, cwd=str(cwd), preferred_harness="claude", model="sonnet")
        spec = HarnessLaunchSpec(
            harness="claude", name=name, member=f"{name}-worker", headless=False,
            cwd=str(cwd), command=("/fake/claude",), model="sonnet", session_ref=str(uuid4()), status="running",
        )
        app.desired_state.upsert_harness(spec)
        targets[name] = Target(agent, spec)
    assert targets[A].agent.agent_id != targets[B].agent.agent_id
    assert targets[A].agent.entity_token != targets[B].agent.entity_token
    return targets


@contextmanager
def boot(monkeypatch: pytest.MonkeyPatch, *, hold_alpha: bool) -> Iterator[Rig]:
    with TemporaryDirectory(prefix="mobe-c1-", dir=mobe_test_tmp_root()) as directory, monkeypatch.context() as patch:
        root = Path(directory).resolve()
        home = root / "home"
        home.mkdir(mode=0o700)
        state = home / "state"
        patch.setenv("MOBE_HOME", str(home))
        patch.setenv("MOBE_OWNER", "restore-test")
        patch.setenv("HARNESS_STATE_DIR", str(state))
        app = DaemonApplication(
            state_dir=state, socket_path=root / "daemon.sock", node_id="restore-config",
            mobe_home=home, owner="restore-test", user_id=UNIT_USER_ID,
            zenoh_listen=("tcp/127.0.0.1:0",), **daemon_dependencies(),
        )
        app.network_isolated = True
        try:
            host = TerminalHost(app, _targets(app, root), hold_alpha=hold_alpha)
            rig = Rig(app, host, patch)
            patch.setattr(app, "_member_terminal_supervisor", host, raising=False)
            start_runtime = app._start_runtime
            compose_delivery = transport.compose_headless_cell_delivery

            def compose_cells(application: DaemonApplication) -> Any:
                assert application is app
                assert not app._cell_reconcile_barrier.is_open
                assert app.current_cell_runtime() is None
                return compose_delivery(application)

            def launch(
                launcher: HarnessLauncher, connector: Any, spec: HarnessLaunchSpec, on_created: Any,
            ) -> Process:
                assert connector is getattr(app, "_member_terminal_connector")
                assert launch_resource_token(app.desired_state.load(), spec)
                channel = launcher._worker_channel_for(spec)
                assert channel is not None and channel.session_ref == spec.session_ref
                process = host.start(spec, channel)
                launcher._notify_created(process, on_created)
                return process

            def turns(
                connector: MemberTerminalConnector, agent_id: str, member: str, *, paired: bool = False,
            ) -> MemberTurnSet:
                assert connector.app is app and not paired
                return host.turns(agent_id, member)

            def run() -> None:
                try:
                    app.run()
                except BaseException as error:
                    rig.startup_errors.append(error)

            patch.setattr(HarnessLauncher, "_start_interactive", launch)
            patch.setattr(MemberTerminalConnector, "open_turns", turns)
            patch.setattr(transport, "compose_headless_cell_delivery", compose_cells)
            patch.setattr(app, "_start_runtime", lambda: rig.boot_runtime(start_runtime))
            thread = threading.Thread(target=run, name="test-restore-config-daemon", daemon=True)
            thread.start()
        except BaseException as error:
            try:
                for close_error in app._close():
                    error.add_note(f"Application setup cleanup: {close_error!r}")
            finally:
                app._close_home_lease()
            raise
        failure = None
        try:
            yield rig
        except BaseException as error:
            failure = error
            raise
        finally:
            try:
                try:
                    launch_counts = {name: len(host.processes(name)) for name in (A, B)}
                finally:
                    host.release_alpha.set()
                    app.stop_event.set()
                    thread.join(timeout=15.0)
                assert not thread.is_alive(), "daemon thread survived shutdown"
                restore_thread = app._restore_thread
                assert restore_thread is None or not restore_thread.is_alive(), "restore thread survived shutdown"
                assert not any(worker.is_alive() for worker in app._restore_workers), (
                    "restore workers survived shutdown"
                )
                assert not rig.startup_errors, rig.startup_errors
                assert host.closed and not any(p.running for name in (A, B) for p in host.processes(name)), (
                    "terminal host or process survived shutdown"
                )
                assert {name: len(host.processes(name)) for name in (A, B)} == launch_counts, (
                    "shutdown launched another process"
                )
            except Exception as error:
                if failure is None:
                    rig.add_diagnostics(error, "Shutdown check failed")
                    raise
                rig.add_diagnostics(failure, f"Shutdown check failed: {error!r}")
