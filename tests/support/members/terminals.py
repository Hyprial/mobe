"""A daemon whose member runs in a terminal, over the terminal host stand-in.

``terminal_rig`` and ``boot`` give a ``DaemonApplication`` with the production lifecycle manager, harness runtime,
launcher and member terminal connector; only the terminal host is a stand-in. ``Terminals`` also does what a program
in a real terminal does: it writes its conversation file, without which a restart is refused, and reports itself
idle, without which a restart waits. ``never_ready`` picks the launches that run but never become ready; by default
those with a rule named ``REFUSE_RULE``. A real member terminal is ready as soon as its program runs, so for those
launches the process gets a ``wait_ready`` that says no.

Everything is read and written under the test's temporary directory; ``HOME`` points there too.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.composition.cells import close_cell_runtime
from mobe.core.app.composition.cells.reconcile import member_full_access, member_launch_policy
from mobe.core.app.composition.events import CorrelatedDomainEvents
from mobe.core.app.composition.harness_ports import HarnessPortClient
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.engine.transfer.archive.session_files import claude_project_dir_name
from mobe.core.runtime.agent.desired_state import DesiredStateStore
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.actor import HarnessRuntimeActor
from mobe.core.runtime.harness.worker_channel import WorkerAuthorityPolicy, build_worker_channel
from mobe.kernel import StateDatabase
from tests.support.restore_round import restore_harnesses
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import _TEST_APPLICATIONS, application
from tests.support.members.terminal_host import Supervisor

REFUSE_RULE = "Bash(never-ready:*)"
_LIVE_DIGEST = members.live_terminal_digest


class Terminals:
    """The production launcher and member terminal connector; ``launches`` has one entry per terminal opened."""

    def __init__(self, app: Any, root: Path) -> None:
        self.app, self.root = app, root.resolve()
        self.supervisor = app.test_supervisor = Supervisor()
        self.launches: list[tuple[Any, dict[str, object] | None, Any]] = []
        self.never_ready: Callable[[Any, dict[str, object] | None], bool] = (
            lambda _spec, options: REFUSE_RULE in list((options or {}).get("allowedTools", [])))
        self.connector = MemberTerminalConnector(
            app, inbox=SimpleNamespace(has_pending_work=lambda _: False), drain_member_turns=lambda: None,
            supervisor_for=lambda _: self.supervisor)
        app._member_terminal_connector = self.connector
        self._options: dict[str, object] | None = None
        self._launcher = HarnessLauncher(
            interactive_connectors={"claude": self.connector}, worker_channel_factory=self._channel,
            python_delivery_gate=python_worker_delivery_gate)

    def _channel(self, spec: Any) -> Any:
        launch = member_launch_policy(self.app, spec)
        self._options = None if launch is None else dict(launch.launch_options)
        return build_worker_channel(
            actor=self.app._canonical_harness_uri(spec.name, spec), session_ref=spec.session_ref or str(uuid4()),
            node_id=self.app.node_id, owner=self.app.owner, full_access=member_full_access(self.app, spec),
            mobe_home=self.app.mobe_home, state_dir=self.app.state_dir,
            authority=None if launch is None else WorkerAuthorityPolicy(
                dict(launch.launch_options), launch.version, launch.digest))

    def start(self, spec: Any) -> Any:
        opened = len(self.supervisor.launches)
        process = self._launcher.start(spec)
        if len(self.supervisor.launches) > opened:
            options = self._options
            if self.never_ready(spec, options):
                process.wait_ready = lambda *, timeout=None: False
            self.launches.append((spec, options, process))
            self._save_conversation(spec, process.session_ref)
            self.supervisor.report(self.supervisor.rows[-1].launch_id, "idle")
        return process

    def _save_conversation(self, spec: Any, session_ref: str) -> None:
        directory = Path(self.app.mobe_home).resolve() / "agents" / spec.name / "state"
        assert directory.is_relative_to(self.root), directory
        for part in ("sessions", "claude", claude_project_dir_name(spec.cwd)):
            directory = directory / part
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)
        (directory / f"{session_ref}.jsonl").write_text("{}\n", encoding="utf-8")


def boot(home: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Terminals, Callable[[], None]]:
    """A daemon over ``home`` with a fresh terminal host, as after a restart of the computer."""

    monkeypatch.setattr(members, "live_terminal_digest", _LIVE_DIGEST)
    monkeypatch.setattr(members, "member_supervisor", lambda app: app.test_supervisor)
    monkeypatch.setattr(shutil, "which", lambda name, *, path=None: f"/usr/bin/{name}")
    monkeypatch.setenv("HOME", str(home / "user-home"))
    app = application(home)
    app._expire_previous_generation_lifecycle_state()
    terminals = Terminals(app, home.parent)
    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(
        terminals, event_sink=events, desired_state=app.desired_state,
        automatic_restore_allowed=terminals.connector.automatic_restore_allowed,
        actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort,
        orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    client = HarnessPortClient(actor, events)
    app._harnesses = client  # type: ignore[assignment]
    app._lifecycle_manager = None  # type: ignore[assignment]
    registration = lambda *_args: SimpleNamespace(close=lambda: None)  # noqa: E731
    app._start_lifecycle_manager(
        transport=SimpleNamespace(declare_liveliness=registration, subscribe=registration,
                                  declare_queryable=registration),
        inbox=SimpleNamespace(receive=lambda _: None, has_received=lambda _: False, has_fetched=lambda _: False,
                              discard_retries=lambda **_: None),
        local_delivery=SimpleNamespace(register_actor=registration), harnesses=client)
    app._restore_done.set()

    def close() -> None:
        terminals.connector.close()
        if app in _TEST_APPLICATIONS:
            close_cell_runtime(app)
            _TEST_APPLICATIONS.remove(app)
            app._close()
            app._close_home_lease()
        events.close()

    return app, terminals, close


@pytest.fixture
def terminal_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, Terminals]]:
    app, terminals, close = boot(tmp_path, monkeypatch)
    workspace = tmp_path / "work"
    workspace.mkdir()
    app.test_workspace = str(workspace)
    yield app, terminals
    close()


def durable_rows(app: Any) -> list[Any]:
    state_db = StateDatabase(Path(app.state_dir) / "lifecycle-operations.sqlite3")
    store = DesiredStateStore(Path(app.state_dir) / "desired-state.json", state_db=state_db)
    return [spec for spec in store.load().harnesses if spec.name == "foo"]


def restored(app: Any, terminals: Terminals) -> None:
    """Boot restore starts the member once."""

    launches = len(terminals.launches)
    restore_harnesses(app)

    def running() -> bool:
        rows = [row for row in app._harnesses.actor.read_harnesses() if row.name == "foo"]
        return len(rows) == 1 and rows[0].running

    wait_until(running, timeout=15.0)
    assert len(terminals.launches) == launches + 1


def no_terminal(terminals: Terminals, monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """While on, the host opens no terminal."""

    opens = terminals.supervisor.ensure_running_and_run_terminal
    broken = {"on": True}

    def failing(argv: Any, **kwargs: Any) -> Any:
        if broken["on"]:
            raise RuntimeError("spawn failed")
        return opens(argv, **kwargs)

    monkeypatch.setattr(terminals.supervisor, "ensure_running_and_run_terminal", failing)
    return broken
