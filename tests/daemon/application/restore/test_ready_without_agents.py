"""A daemon answers requests while one Agent's start never returns.

Owner ruling (2026-12-24): daemon startup and Agent startup are decoupled; an
Agent's restore is background work and never a condition for serving. Before
that ruling the restore thread waited for every declared Agent to settle before
it opened the request gate, so one stuck start turned every request into
``DAEMON_RESTORING`` until the start timer expired.

The stuck Agent is an event the test controls, not a sleep. The proof is order:
every answer arrives before the test releases that start. ``_ANSWER_TIMEOUT``
only bounds a hang and is far below the 60 second start timeout.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application import DaemonApplication, restore
from mobe.core.app.application.initialization import restore_round
from mobe.core.app.composition import DomainCommandError
from mobe.core.app.terminals import members
from mobe.core.app.daemon_wiring import daemon_dependencies as _app_injections
from mobe.core.app.processes.supervisor import ManagedHarnessRuntime
from mobe.core.domain.messaging.inbox import (
    DeliveryCustodyCoordinator,
    DeliveryCustodyFacade,
    MemoryDeliveryTransport,
)
from mobe.core.runtime.ports.adapter_spec import AdapterSpec
from mobe.kernel import HarnessLaunchSpec, ipc_errors
from tests.daemon.application.restore.test_daemon_harness_recovery import (
    _provider,
    _write_desired,
)
from tests.daemon.application.restore.test_daemon_restore_gate import (
    _FakePresence,
    _IdleRuntime,
    _InboxEvents,
    _ipc_call,
)
from tests.support.actor_hosts import new_actor_host
from tests.support.runtime._tmp import mobe_test_tmp_root
from tests.support.runtime.environment import UNIT_USER_ID

_ANSWER_TIMEOUT = 10.0


class _Process:
    running = True
    pid = None

    def stop(self) -> None:
        return None


class _StuckLauncher:
    def __init__(self, *stuck: str) -> None:
        self.entered = {name: threading.Event() for name in stuck}
        self.release = threading.Event()

    def start(self, spec: HarnessLaunchSpec) -> _Process:
        if spec.name in self.entered:
            self.entered[spec.name].set()
            self.release.wait()
        return _Process()


@pytest.fixture
def root() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="mobe-ready-", dir=mobe_test_tmp_root()))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@contextmanager
def _idle_app(root: Path, *agents: str) -> Iterator[DaemonApplication]:
    """An application that is composed and closed, but never runs."""

    home = root / "home"
    home.mkdir(mode=0o700)
    if agents:
        _write_desired(home / "state", [_provider("pi", name) for name in agents])
    app = DaemonApplication(
        state_dir=home / "state", socket_path=home / "state" / "daemon.sock",
        node_id="ready-test", mobe_home=home, owner="tester", user_id=UNIT_USER_ID,
        **_app_injections(),
    )
    try:
        yield app
    finally:
        app._close()


@dataclass
class _Daemon:
    app: DaemonApplication
    harnesses: ManagedHarnessRuntime
    launcher: _StuckLauncher

    def refused(self) -> list[str]:
        methods = ("ps", "agent.list", "message.send")
        answers = {
            method: _ipc_call(self.app.socket_path, method, timeout=_ANSWER_TIMEOUT)
            for method in methods
        }
        return [
            method
            for method, answer in answers.items()
            if (answer.get("error") or {}).get("code") == ipc_errors.DAEMON_RESTORING
        ]

    def running(self, name: str) -> bool:
        return any(row["name"] == name and row["running"] for row in self.harnesses.status())


def _eventually(predicate: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + _ANSWER_TIMEOUT
    while not predicate():
        assert time.monotonic() < deadline, f"{what} never happened"
        time.sleep(0.02)


@contextmanager
def _daemon(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    healthy: tuple[str, ...],
    stuck: tuple[str, ...] = (),
    harness: str = "jev",
    adapters: Callable[[], None] = lambda: None,
    prepare: Callable[[DaemonApplication, ManagedHarnessRuntime], None] = lambda _app, _runtime: None,
) -> Iterator[_Daemon]:
    home = root / "home"
    home.mkdir(mode=0o700)
    state = home / "state"
    _write_desired(state, [_provider(harness, name) for name in (*stuck, *healthy)])
    app = DaemonApplication(
        state_dir=state,
        socket_path=state / "daemon.sock",
        node_id="ready-test",
        mobe_home=home,
        owner="tester",
        user_id=UNIT_USER_ID,
        **_app_injections(),
    )
    database = root / "inbox.sqlite3"
    coordinator = DeliveryCustodyCoordinator(
        database, MemoryDeliveryTransport(), _InboxEvents(), actor_host=new_actor_host()
    )
    launcher = _StuckLauncher(*stuck)
    harnesses = ManagedHarnessRuntime(launcher, start_timeout_seconds=60.0)
    app._inbox_coordinator = coordinator
    app._inbox = DeliveryCustodyFacade(coordinator, database)
    app._harnesses = harnesses
    app._presence = _FakePresence()
    monkeypatch.setattr(
        app, "_start_runtime", lambda: setattr(app, "_runtime", _IdleRuntime())
    )
    monkeypatch.setattr(app, "_restore_adapters", adapters)
    prepare(app, harnesses)
    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()
    try:
        yield _Daemon(app, harnesses, launcher)
    finally:
        launcher.release.set()
        app.stop_event.set()
        thread.join(timeout=10.0)
    assert not thread.is_alive()


@pytest.mark.parametrize("count", [1, 4])
def test_requests_are_answered_while_agent_starts_never_return(
    monkeypatch: pytest.MonkeyPatch, root: Path, count: int
) -> None:
    """Four stuck starts take every start thread; later Agents then queue."""

    stuck = tuple(f"stuck-{index}" for index in range(count))
    with _daemon(monkeypatch, root, stuck=stuck, healthy=("healthy",)) as daemon:
        for name in stuck:
            assert daemon.launcher.entered[name].wait(_ANSWER_TIMEOUT), f"{name} never began"
        refused = daemon.refused()
        assert not daemon.launcher.release.is_set()
        assert refused == [], f"refused while {count} Agents were starting: {refused}"
        if count == 1:
            _eventually(lambda: daemon.running("healthy"), "the healthy Agent's return")
        assert daemon.harnesses.remove("jev", "healthy")
        assert not daemon.running("healthy")
        assert not daemon.launcher.release.is_set()


def test_a_stuck_adapter_holds_up_neither_requests_nor_agents(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    entered, release = threading.Event(), threading.Event()

    def stuck_adapter() -> None:
        entered.set()
        release.wait()

    with _daemon(monkeypatch, root, healthy=("healthy",), adapters=stuck_adapter) as daemon:
        try:
            assert entered.wait(_ANSWER_TIMEOUT), "the adapter restore never began"
            assert daemon.refused() == []
            _eventually(lambda: daemon.running("healthy"), "the healthy Agent's return")
            assert not release.is_set()
        finally:
            release.set()


def test_an_agent_whose_terminal_host_does_not_answer_holds_up_nothing_else(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    """The decision stage: ``asking`` waits for the terminal host, nothing else does."""

    asked, release, adapters = threading.Event(), threading.Event(), threading.Event()

    def terminal_host(_app: object, _state: object, row: HarnessLaunchSpec) -> bool:
        if row.name == "asking":
            asked.set()
            release.wait()
        return True

    def interactive(app: DaemonApplication, _runtime: ManagedHarnessRuntime) -> None:
        load = app.desired_state.load

        def loaded() -> object:
            state = load()
            return replace(
                state,
                harnesses=tuple(
                    replace(row, headless=row.name == "zulu") for row in state.harnesses
                ),
            )

        monkeypatch.setattr(app.desired_state, "load", loaded)

    monkeypatch.setattr(members, "restore_member", terminal_host)
    monkeypatch.setattr(restore, "RESTORE_ROUND_SECONDS", 2.0, raising=False)
    with _daemon(
        monkeypatch, root, healthy=("asking", "other", "zulu"), harness="pi",
        adapters=adapters.set, prepare=interactive,
    ) as daemon:
        try:
            assert asked.wait(_ANSWER_TIMEOUT), "the terminal host was never asked"
            assert daemon.refused() == []
            _eventually(lambda: daemon.running("zulu"), "the headless Agent's return")
            _eventually(lambda: daemon.running("other"), "the other interactive Agent's return")
            assert adapters.wait(_ANSWER_TIMEOUT), "the adapters were never restored"
            _eventually(lambda: daemon.app._cell_reconcile_barrier.is_open, "the round's end")
            assert not release.is_set() and not daemon.running("asking")
            release.set()
            _eventually(lambda: daemon.running("asking"), "the late Agent's return")
        finally:
            release.set()


@pytest.mark.parametrize(
    "refusal",
    [DomainCommandError("PORT_OVERLOADED", "the actor is busy"), TimeoutError("no answer in time")],
    ids=["refused", "timed-out"],
)
def test_a_decision_that_cannot_be_delivered_holds_up_nothing_else(
    monkeypatch: pytest.MonkeyPatch, root: Path, refusal: Exception
) -> None:
    refused, accept, adapters = threading.Event(), threading.Event(), threading.Event()

    def overloaded(_app: DaemonApplication, runtime: ManagedHarnessRuntime) -> None:
        deliver = runtime.decide_restore

        def decide(settlement: str, key: str, *args: object, **kwargs: object) -> bool:
            if key == "jev:alpha" and not accept.is_set():
                refused.set()
                raise refusal
            return deliver(settlement, key, *args, **kwargs)

        monkeypatch.setattr(runtime, "decide_restore", decide)

    with _daemon(
        monkeypatch, root, healthy=("alpha", "beta"), adapters=adapters.set, prepare=overloaded
    ) as daemon:
        assert refused.wait(_ANSWER_TIMEOUT)
        _eventually(lambda: daemon.running("beta"), "the next Agent's return")
        assert adapters.wait(_ANSWER_TIMEOUT), "the adapters were never restored"
        assert not daemon.running("alpha")
        accept.set()
        _eventually(lambda: daemon.running("alpha"), "the delayed Agent's return")


def test_an_adapter_stopped_while_restore_starts_it_stays_stopped(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    """The stop takes effect last, whichever moment of the start it meets."""

    starting, release = threading.Event(), threading.Event()
    calls: list[str] = []

    class _Adapters:
        def start(self, name: str) -> None:
            starting.set()
            release.wait()
            calls.append(f"start {name}")

        def stop(self, name: str) -> SimpleNamespace:
            calls.append(f"stop {name}")
            return SimpleNamespace(changed=True)

        def read_adapter(self, _name: str) -> SimpleNamespace:
            return SimpleNamespace(to_payload=lambda: {})

    with _idle_app(root) as app, monkeypatch.context() as patch:
        state = app.desired_state.load()
        declared = (AdapterSpec("lark", "chat"), AdapterSpec("lark", "news"))
        patch.setattr(app.desired_state, "load", lambda: replace(state, adapters=declared))
        app._register_restore_targets()
        patch.setattr(app, "_lark_client", _Adapters())
        with ThreadPoolExecutor(2) as pool:
            restored = pool.submit(app._restore_adapters)
            try:
                assert starting.wait(_ANSWER_TIMEOUT)
                app.adapter_stop({"name": "news"})
                stopped = pool.submit(app.adapter_stop, {"name": "chat"})
                time.sleep(0.2)
            finally:
                release.set()
            restored.result(_ANSWER_TIMEOUT)
            stopped.result(_ANSWER_TIMEOUT)

    assert calls == ["stop news", "start chat", "stop chat"]


def test_a_begun_deletion_goes_on_after_the_restore_round(monkeypatch, root) -> None:
    begun = SimpleNamespace(name="begun", last_error=None)
    refused = SimpleNamespace(name="refused", last_error="the folder is in use")
    order: list[object] = []
    with _idle_app(root) as app, monkeypatch.context() as patch:
        patch.setattr(app.agents, "list_destroy_plans", lambda: ((begun, 1), (refused, 1)))
        patch.setattr(app, "_announce_ready", lambda: order.append(app._restore_done.is_set()))
        patch.setattr(app, "_restore_adapters", lambda: None)
        patch.setattr(app, "_restore_harnesses", lambda: order.append("restored"))
        patch.setattr(app, "_restore_provider_auth", lambda: None)
        patch.setattr(app, "_start_held_reminder", lambda: None)
        patch.setattr(app, "_resume_agent_destroy_plans", order.append)

        app._open_gate_then_restore(lambda operation, _phase: operation())

    assert order == [True, "restored", (begun,)]


@pytest.mark.parametrize("announced", ["before-the-round", "during-the-round"])
def test_steps_that_need_no_agent_do_not_wait_for_the_round(monkeypatch, root, announced) -> None:
    """Organization discovery, the login check and the held reminder; a deletion and cell changes do wait."""

    release = threading.Event()
    done = {name: threading.Event() for name in ("discovery", "login", "reminder", "deletion")}
    begun = SimpleNamespace(name="begun", last_error=None)
    with _idle_app(root) as app, monkeypatch.context() as patch:
        app._cell_reconcile_barrier.close()
        patch.setattr(app.agents, "list_destroy_plans", lambda: ((begun, 1),))
        patch.setattr(app, "_announce_ready", lambda: None)
        patch.setattr(app, "_restore_adapters", lambda: None)
        patch.setattr(app, "_restore_harnesses", release.wait)
        patch.setattr(app, "_restore_provider_auth", done["login"].set)
        patch.setattr(app, "_start_held_reminder", done["reminder"].set)
        patch.setattr(app, "_resume_agent_destroy_plans", lambda _plans: done["deletion"].set())
        if announced == "before-the-round":
            app._organization_discovery_after_restore = done["discovery"].set
        with ThreadPoolExecutor(1) as pool:
            opened = pool.submit(app._open_gate_then_restore, lambda operation, _phase: operation())
            try:
                assert done["login"].wait(_ANSWER_TIMEOUT), "login waited for the Agents"
                if announced == "during-the-round":
                    app._organization_discovery_after_restore = done["discovery"].set
                for name in ("discovery", "reminder"):
                    assert done[name].wait(_ANSWER_TIMEOUT), f"{name} waited for the Agents"
                assert not done["deletion"].is_set() and not app._cell_reconcile_barrier.is_open
            finally:
                release.set()
            opened.result(_ANSWER_TIMEOUT)
        assert done["deletion"].is_set() and app._cell_reconcile_barrier.is_open


@pytest.mark.parametrize(
    ("failure", "kept"),
    [
        (DomainCommandError("PORT_OVERLOADED", "the actor is busy"), []),
        (DomainCommandError(ipc_errors.DOMAIN_COMMAND_TIMEOUT, "no answer in time"), ["alpha"]),
        (TimeoutError("no answer in time"), ["alpha"]),
    ],
    ids=["refused", "timed-out", "facade-timed-out"],
)
def test_a_refused_registration_leaves_nothing_to_wait_for(
    monkeypatch: pytest.MonkeyPatch, root: Path, failure: Exception, kept: list[str]
) -> None:
    def register(*_args: object) -> tuple[str, ...]:
        raise failure

    with _idle_app(root, "alpha") as app, monkeypatch.context() as patch:
        patch.setattr(app, "_harnesses", SimpleNamespace(register_restore=register))
        app._register_restore_targets()

        assert [spec.name for spec in app._restore_targets] == kept
        assert app._readiness_expected == {f"pi:{name}" for name in kept}


def test_the_daemon_can_stop_while_a_restore_thread_is_being_started(
    monkeypatch: pytest.MonkeyPatch, root: Path
) -> None:
    ran = threading.Event()
    with _idle_app(root) as app, monkeypatch.context() as patch:

        class _Starting(threading.Thread):
            def start(self) -> None:
                app._join_restore_thread()
                super().start()

        patch.setattr(
            restore_round, "threading",
            SimpleNamespace(Thread=_Starting, current_thread=threading.current_thread),
        )
        app._restore_worker("alpha", ran.set)
        app._join_restore_thread()

        assert ran.is_set()
        assert not any(worker.is_alive() for worker in app._restore_workers)
