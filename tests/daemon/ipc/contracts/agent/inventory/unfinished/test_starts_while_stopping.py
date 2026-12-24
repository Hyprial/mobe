"""What becomes of an Agent start once the daemon has begun to stop (#2580).

Each case runs for two ways of launching a terminal Agent:

* ``terminal``: behind a launcher double.
* ``terminal-connector``: behind the real terminal connector, so that its own
  guard takes part.  Only the terminal host is a double.

``test_the_runtime_that_the_daemon_builds_asks_its_stop_flag`` lets the product
assemble the runtime itself; the other cases build the actor in ``conftest.py``.

The harness actor is real everywhere.  The daemon tells it to stop only in the
``harnesses`` step, after many others.  ``during`` runs inside one of those
earlier steps, ``ipc-clients``; ``_when_told`` marks the moment the actor knows.

A terminal program that already runs is kept for the next daemon.  That is not
at issue here; see ``test_shutdown_custody.py``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.composition import DomainCommandError
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.runtime import harness as harness_runtime
from mobe.core.runtime.agent.desired_state_io import DesiredStateOperation
from mobe.core.runtime.harness.actor import HarnessRuntimeActor, io_port
from mobe.core.runtime.harness.runtime.ports import (
    EnsureHarnessCommand,
    HarnessLaunchProjection,
    RemoveHarnessCommand,
    StopHarnessesCommand,
)
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import LifecycleMutationFailed
from mobe.kernel import (
    DaemonRequestError,
    HarnessLaunchSpec,
    LifecycleMutationCompleted,
    LifecycleMutationRequest,
    ipc_errors,
)
from tests.daemon.application.composition.composition.test_final_composition_lifecycle import (
    _close_application,
    _isolated_application,
)
from tests.daemon.harnesses.actors.authority.support import _Process
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor

_WAIT = 20.0
_BATCH = "restore-while-stopping"


class _Launches:
    """Count launches; each waits for ``release`` and then fails if ``broken``."""

    def __init__(self) -> None:
        self.attempts = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.broken = False
        self.processes: list[_Process] = []

    def enter(self) -> None:
        self.attempts += 1
        self.entered.set()
        if not self.release.wait(_WAIT):
            raise RuntimeError("the test never released this launch")
        if self.broken:
            raise RuntimeError("the program cannot start")

    def start(self, _spec: Any) -> _Process:
        self.enter()
        self.processes.append(_Process())
        return self.processes[-1]


class _Host(Supervisor):
    def __init__(self, launches: _Launches) -> None:
        super().__init__()
        self._attempts = launches

    def ensure_running_and_run_terminal(self, argv: Any, **kwargs: Any) -> Any:
        self._attempts.enter()
        return super().ensure_running_and_run_terminal(argv, **kwargs)


def _connect(app: Any, launches: _Launches, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    host = _Host(launches)
    monkeypatch.setattr(members, "member_supervisor", lambda _app: host)
    connector = MemberTerminalConnector(
        app, inbox=None, drain_member_turns=lambda: None, supervisor_for=lambda _app: host
    )
    app._member_terminal_connector = connector

    def channel(spec: HarnessLaunchSpec) -> Any:
        return build_worker_channel(
            actor=app.agents.require(spec.name).uri,
            session_ref=str(uuid4()),
            mobe_home=app.mobe_home,
            state_dir=app.state_dir,
        )

    def start(spec: HarnessLaunchSpec) -> Any:
        return connector(spec, channel(spec), None, {})

    return start, connector


class _Daemon:
    def __init__(self, app: Any, launches: _Launches, cwd: str, monkeypatch: Any) -> None:
        self.app, self.launches, self.cwd, self.monkeypatch = app, launches, cwd, monkeypatch

    @property
    def actor(self) -> HarnessRuntimeActor:
        return self.app._harnesses.actor

    def start(self) -> Any:
        return self.app.handle(
            "agent.start", {"name": "foo", "harness": "claude", "mode": "interactive", "cwd": self.cwd}
        )

    def restore(self, *names: str) -> None:
        """Begin to restore Agents that ran under the daemon before this one."""

        specs = tuple(
            HarnessLaunchSpec(
                "claude", name, False, member=name, cwd=self.cwd, command=("/fake/bin/claude",)
            )
            for name in names
        )
        for spec in specs:
            self.app.agents.create(spec.name)
            self.app.desired_state.upsert_harness(spec)
        assert self.saved() == dict.fromkeys(names, "running")
        client = self.app._harnesses
        keys = client.register_restore(_BATCH, specs)
        assert len(keys) == len(specs)
        for key, spec in zip(keys, specs, strict=True):
            assert client.decide_restore(_BATCH, key, spec)
        assert self.launches.entered.wait(_WAIT), "the restore never launched anything"

    def restored(self) -> bool:
        return self.app._harnesses.restore_result(_BATCH) is not None

    def ask(self, command: Any) -> Any:
        """Send one lifecycle request to the actor and return how it was settled."""

        name, answers = command.correlation_id, []
        kinds = (LifecycleMutationCompleted, LifecycleMutationFailed)

        def answered(event: Any) -> None:
            if isinstance(event, kinds) and event.correlation_id == name:
                answers.append(event)

        self.actor.subscribe_events(answered)
        self.actor.submit(LifecycleMutationRequest(name, f"{name}:attempt", name, None, command))
        assert _until(lambda: answers), f"the {name} was never answered"
        return answers[0]

    def saved(self) -> dict[str, str]:
        return {row.name: row.status for row in self.app.desired_state.load().harnesses}

    def stop(self, during: Callable[[], object] = lambda: None) -> dict[str, str]:
        """Close the daemon; return the rows as its harness step leaves them."""

        app, client, rows = self.app, self.app._harnesses, {}
        close_clients, stop_harnesses = app._close_ipc_clients, client.stop

        def close_clients_after() -> Any:
            during()
            return close_clients()

        def stop_harnesses_then_read(*args: Any, **kwargs: Any) -> None:
            stop_harnesses(*args, **kwargs)
            rows.update(self.saved())

        with self.monkeypatch.context() as patched:
            patched.setattr(app, "_close_ipc_clients", close_clients_after)
            patched.setattr(client, "stop", stop_harnesses_then_read)
            app.stop_event.set()
            app._close()
        return rows


@pytest.fixture(params=["terminal", "terminal-connector"])
def daemon(request, app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):
    launches = _Launches()
    if request.param == "terminal-connector":
        start, connector = _connect(app, launches, monkeypatch)
        lifecycle_host(start, automatic_restore_allowed=connector.automatic_restore_allowed)
    else:
        lifecycle_host(launches.start)
    yield _Daemon(app, launches, str(tmp_path), monkeypatch)
    launches.release.set()


def _until(predicate: Callable[[], object]) -> bool:
    """Wait for an outcome; the caller's assertions say which one was wanted."""

    deadline = time.monotonic() + _WAIT
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def _when_told(actor: HarnessRuntimeActor, monkeypatch: Any, then: Callable[[], object]) -> None:
    """Run ``then`` once the actor has handled the command to stop."""

    handle = actor._on_stop_all

    def handled(command: Any) -> None:
        handle(command)
        then()

    monkeypatch.setattr(actor, "_on_stop_all", handled)


def test_the_runtime_that_the_daemon_builds_asks_its_stop_flag(tmp_path, monkeypatch) -> None:
    """Only the launcher is a double; the first start shows that it is in use."""

    launches = _Launches()
    launches.release.set()
    monkeypatch.setattr(harness_runtime, "HarnessLauncher", lambda *_args, **_kwargs: launches)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    app = _isolated_application(
        state_dir=tmp_path / "state", socket_path=tmp_path / "daemon.sock",
        node_id="node-1", owner="owner", network_isolated=True, mobe_home=home,
    )

    def start(name: str) -> bool:
        return app._harnesses.start(HarnessLaunchSpec("claude", name, False, member=name, cwd=str(tmp_path)))

    try:
        app._start_runtime()
        for name in ("first", "second"):
            app.agents.create(name)
        assert start("first")
        assert launches.attempts == 1

        app.stop_event.set()
        with pytest.raises(DomainCommandError) as refused:
            start("second")

        assert refused.value.code == ipc_errors.HARNESS_RUNTIME_CLOSING
        assert launches.attempts == 1
    finally:
        _close_application(app)


def test_a_new_start_is_refused(daemon) -> None:
    daemon.launches.release.set()
    refusals: list[DaemonRequestError] = []

    def start() -> None:
        try:
            daemon.start()
        except DaemonRequestError as error:
            refusals.append(error)

    rows = daemon.stop(start)

    assert rows == {}
    assert daemon.launches.attempts == 0
    assert [error.code for error in refusals] == [ipc_errors.HARNESS_RUNTIME_CLOSING]


@pytest.mark.parametrize("daemon", ["terminal"], indirect=True)
def test_a_refused_restart_leaves_the_agent_for_the_next_daemon(daemon) -> None:
    """The stop half of a restart is done; undoing the start half must not drop the row."""

    daemon.launches.release.set()
    daemon.restore("foo")
    assert _until(daemon.restored)
    outcomes: list[Any] = []

    def restart() -> None:
        outcomes.append(daemon.ask(RemoveHarnessCommand("stop", "claude", "foo", member="foo", keep_intent=True)))
        launch = HarnessLaunchProjection("claude", "foo", False, member="foo", cwd=daemon.cwd)
        outcomes.append(daemon.ask(EnsureHarnessCommand("start", launch)))

    rows = daemon.stop(restart)

    assert daemon.launches.attempts == 1
    assert isinstance(outcomes[0], LifecycleMutationCompleted)
    assert outcomes[1].code == ipc_errors.HARNESS_RUNTIME_CLOSING
    assert rows == {"foo": "running"}


@pytest.mark.parametrize("daemon", ["terminal"], indirect=True)
def test_a_requested_stop_that_fails_is_tried_again(daemon) -> None:
    """Only starts are refused; a program somebody stopped must not run on."""

    daemon.launches.release.set()
    daemon.restore("foo")
    assert _until(daemon.restored)
    program = daemon.launches.processes[0]
    end, attempts, outcomes = program.stop, [], []

    def fail_once() -> None:
        attempts.append(program.running)
        if len(attempts) == 1:
            raise RuntimeError("the program did not stop")
        end()

    program.stop = fail_once

    rows = daemon.stop(
        lambda: outcomes.append(daemon.ask(RemoveHarnessCommand("stop", "claude", "foo", member="foo")))
    )

    assert attempts == [True, True]
    assert not program.running
    assert isinstance(outcomes[0], LifecycleMutationCompleted)
    assert rows == {}


@pytest.mark.parametrize("daemon", ["terminal"], indirect=True)
def test_a_start_whose_folder_check_takes_long_is_not_launched(daemon, monkeypatch) -> None:
    """The stop begins while the working folder is looked at, for example on a slow disk."""

    daemon.app.agents.create("foo")
    daemon.launches.release.set()
    looking, may_go_on = threading.Event(), threading.Event()
    check = io_port.validate_harness_cwd

    def check_when_allowed(spec: HarnessLaunchSpec) -> None:
        looking.set()
        assert may_go_on.wait(_WAIT)
        check(spec)

    monkeypatch.setattr(io_port, "validate_harness_cwd", check_when_allowed)
    launch = HarnessLaunchProjection("claude", "foo", False, member="foo", cwd=daemon.cwd)
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(daemon.ask, EnsureHarnessCommand("start", launch))
        try:
            assert looking.wait(_WAIT), "the folder was never looked at"

            def finish_the_check() -> None:
                may_go_on.set()
                started.result(_WAIT)

            daemon.stop(finish_the_check)
        finally:
            may_go_on.set()
        outcome = started.result(_WAIT)

    assert daemon.launches.attempts == 0
    assert isinstance(outcome, LifecycleMutationFailed)
    assert outcome.code == ipc_errors.HARNESS_RUNTIME_CLOSING


@pytest.mark.parametrize("failures_allowed", [3, 1])
@pytest.mark.parametrize("daemon", ["terminal"], indirect=True)
def test_a_replacement_that_waits_for_the_old_program_is_not_launched(
    daemon, monkeypatch, failures_allowed
) -> None:
    """The stop begins while the old program ends; the Agent stays saved as running."""

    monkeypatch.setattr(daemon.actor, "_failure_budget", failures_allowed)
    daemon.launches.release.set()
    daemon.restore("foo")
    assert _until(daemon.restored)
    marked, persist = [], daemon.actor._persist_desired

    def noted(operation: Any, *args: Any, **kwargs: Any) -> Any:
        if operation is DesiredStateOperation.MARK_HARNESS_FAILED:
            marked.append(args)
        return persist(operation, *args, **kwargs)

    monkeypatch.setattr(daemon.actor, "_persist_desired", noted)
    program = daemon.launches.processes[0]
    end, ending, may_end = program.stop, threading.Event(), threading.Event()

    def end_when_allowed() -> None:
        ending.set()
        assert may_end.wait(_WAIT)
        end()

    program.stop = end_when_allowed
    launch = HarnessLaunchProjection("claude", "foo", False, member="foo", cwd=daemon.cwd, model="other")
    with ThreadPoolExecutor(1) as pool:
        replaced = pool.submit(daemon.ask, EnsureHarnessCommand("replace", launch))
        try:
            assert ending.wait(_WAIT), "the old program was never asked to end"

            def let_the_old_program_end() -> None:
                may_end.set()
                replaced.result(_WAIT)

            rows = daemon.stop(let_the_old_program_end)
        finally:
            may_end.set()
        outcome = replaced.result(_WAIT)

    assert daemon.launches.attempts == 1
    assert not program.running
    assert isinstance(outcome, LifecycleMutationFailed)
    assert outcome.code == ipc_errors.HARNESS_RUNTIME_CLOSING
    assert "previous process of claude:foo has ended and no new one was started" in outcome.detail
    assert marked == []
    assert rows == {"foo": "running"}


@pytest.mark.parametrize("daemon", ["terminal"], indirect=True)
def test_a_program_that_ends_during_the_stop_is_not_started_again(daemon) -> None:
    daemon.launches.release.set()
    daemon.restore("foo")
    assert _until(daemon.restored)
    client = daemon.app._harnesses

    def noticed() -> bool:
        client.reconcile()
        row = daemon.actor.read_harness("claude:foo")
        return daemon.launches.attempts > 1 or row is None or not row.running

    def end_the_program() -> None:
        daemon.launches.processes[0].running = False
        assert _until(noticed)
        for _ in range(5):
            client.reconcile()
            time.sleep(0.02)

    rows = daemon.stop(end_the_program)

    assert daemon.launches.attempts == 1
    assert rows == {"foo": "running"}


def test_a_queued_restore_is_not_launched(daemon) -> None:
    daemon.monkeypatch.setattr(daemon.actor, "_start_admission_width", 1)
    daemon.restore("first", "second")
    assert daemon.launches.attempts == 1

    def finish_the_first() -> None:
        daemon.launches.release.set()
        assert _until(lambda: daemon.launches.attempts > 1 or daemon.restored())

    rows = daemon.stop(finish_the_first)

    assert daemon.launches.attempts == 1
    assert rows == {"first": "running", "second": "running"}


def test_a_start_that_waits_for_its_next_attempt_is_not_tried_again(daemon) -> None:
    """The retry is due before the stop and arrives after its beginning."""

    emit = daemon.actor._emit_completion
    due, stopping = threading.Event(), threading.Event()

    def hold_the_retry(completion: Any) -> Any:
        if isinstance(completion, LifecycleMutationRequest):
            due.set()
            stopping.wait(_WAIT)
        return emit(completion)

    daemon.monkeypatch.setattr(daemon.actor, "_emit_completion", hold_the_retry)
    daemon.launches.broken = True
    daemon.launches.release.set()
    with ThreadPoolExecutor(1) as pool:
        started = pool.submit(daemon.start)
        try:
            assert due.wait(_WAIT), "the failed start was never due again"
            assert daemon.launches.attempts == 1

            def let_the_retry_arrive() -> None:
                stopping.set()
                assert _until(lambda: daemon.launches.attempts > 1 or started.done())

            daemon.stop(let_the_retry_arrive)
        finally:
            stopping.set()

        assert daemon.launches.attempts == 1
        with pytest.raises(DaemonRequestError):
            started.result(_WAIT)


@pytest.mark.parametrize("fails", ["before-the-actor-is-told", "after-the-actor-is-told"])
def test_a_restore_that_fails_during_the_stop_stays_saved_as_running(daemon, fails) -> None:
    """The row must stay ``running``, or the next daemon does not restore the Agent."""

    daemon.launches.broken = True
    daemon.restore("foo")

    def fail_now() -> None:
        daemon.launches.release.set()
        assert _until(daemon.restored)

    if fails == "before-the-actor-is-told":
        rows = daemon.stop(fail_now)
    else:
        _when_told(daemon.actor, daemon.monkeypatch, daemon.launches.release.set)
        rows = daemon.stop()

    assert daemon.launches.attempts == 1
    assert rows == {"foo": "running"}


def test_a_start_that_waits_for_a_thread_is_not_launched_after_the_actor_is_told(monkeypatch) -> None:
    launches = _Launches()
    actor = HarnessRuntimeActor(
        SimpleNamespace(start=launches.start),
        start_max_workers=1,
        actor_host_fallback=standalone_actor_host_registry,
        orphan_processes_factory=OrphanProcessAuthority,
        process_owner_factory=own_process,
    )
    told = threading.Event()
    _when_told(actor, monkeypatch, told.set)
    try:
        for name in ("first", "second"):
            actor.submit(EnsureHarnessCommand(name, HarnessLaunchProjection("claude", name, False)))
        assert _until(lambda: len(actor._start_threads) == 2) and launches.entered.wait(_WAIT)
        assert launches.attempts == 1

        actor.submit(StopHarnessesCommand("stop", int((time.monotonic() + _WAIT) * 1000)))
        assert told.wait(_WAIT)
        launches.release.set()
        assert _until(lambda: actor._io.in_flight == 0)

        assert launches.attempts == 1
    finally:
        launches.release.set()
        assert actor.close_runtime(_WAIT)
