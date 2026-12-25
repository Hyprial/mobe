"""What a restart of a member added beside an Agent's own leaves behind (#2465).

The whole production path over a stand-in for the terminal host: ``agent start``, the member added with
``agent.cell.update`` and, when that alone opens no terminal, ``agent start --member``. A setting then changes,
either ``rules`` or ``model``. ``idle``: the program is idle, so the daemon ends it itself. ``ended-first``: the
program is working, ends by itself while the restart is held, and the liveness pass sees that before the restart
runs. Then a message arrives for the member, and then the daemon starts again over the same terminal host.
Every fact is printed before anything is asserted, so a red case still shows all of them.

The later cases hold one call of the harness port for the added member (``_Gate``), and change or remove the member
while it is held: the order of the two effects is fixed by the gate, not by a sleep.

This one file runs unchanged on this branch, on ``dev`` and on ``v0.5.6.2``: it carries its own stand-in, passes a
call only the arguments its signature has, and takes a name from wherever that version keeps it. A version that
types no notice line into a terminal gets no message step, and says so. There the program reports its turns over a
relay that no stand-in program connects to, so "idle" and "working" are answered for the connector instead.

The harness runtime, launcher, connector and port client get what ``application/wiring/transport.py`` gives them,
and the one-second maintenance pass is run by the case. Left out: the child environment and the runtime context (they
prepare the home of a program, and no program runs), the turn observers (no program reports a turn), and the orphan
record on disk (the stand-in's program is this test process, which a next daemon must never find to clean up).
"""

from __future__ import annotations

import importlib
import inspect
import os
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from tests.support.restore_round import restore_harnesses
from tests.daemon.cells.actor.actor_support import wait_until
from tests.identity.agents.registry.entity.support import _TEST_APPLICATIONS, application
from tests.identity.agents.registry.entity.support import _close_test_applications as _close_test_applications

_HELPER = "helper"


def _find(name: str, *modules: str) -> Any:
    for module in modules:
        try:
            return getattr(importlib.import_module(module), name)
        except (ImportError, AttributeError):
            continue
    return None


def _fit(callee: Any, /, *args: Any, **kwargs: Any) -> Any:
    known = inspect.signature(callee).parameters
    if not any(item.kind is inspect.Parameter.VAR_KEYWORD for item in known.values()):
        kwargs = {key: value for key, value in kwargs.items() if key in known}
    return callee(*args, **kwargs)


members = importlib.import_module("mobe.core.app.terminals.members")
_LIVE_DIGEST = members.live_terminal_digest
_CHANNEL = ("mobe.core.runtime.harness.worker_channel",
            "mobe.core.runtime.harness.turn_delivery.channel.worker_channel")
build_worker_channel = _find("build_worker_channel", *_CHANNEL)
WorkerAuthorityPolicy = _find("WorkerAuthorityPolicy", *_CHANNEL)
MemberTerminalConnector = _find("MemberTerminalConnector", "mobe.core.app.terminals.connector")
HarnessLauncher = _find("HarnessLauncher", "mobe.core.runtime.harness")
HarnessRuntimeActor = _find("HarnessRuntimeActor", "mobe.core.runtime.harness.actor")
HarnessPortClient = _find("HarnessPortClient", "mobe.core.app.composition.harness_ports")
CorrelatedDomainEvents = _find("CorrelatedDomainEvents", "mobe.core.app.composition.events")
cell_runtime = _find("cell_runtime", "mobe.core.app.composition.cells", "mobe.core.app.composition.cells.wiring")
close_cell_runtime = _find("close_cell_runtime", "mobe.core.app.composition.cells",
                           "mobe.core.app.composition.cells.wiring")
member_launch_policy = _find("member_launch_policy", "mobe.core.app.composition.cells.reconcile")
member_full_access = _find("member_full_access", "mobe.core.app.composition.cells.reconcile")
claude_project_dir_name = _find("claude_project_dir_name", "mobe.core.engine.transfer.archive.session_files")
StoredLifecycleReceipt = _find("StoredLifecycleReceipt", "mobe.core.runtime.ports.lifecycle.receipts")
MutationProvenance = _find("MutationProvenance", "mobe.kernel")
DesiredStateStore = _find("DesiredStateStore", "mobe.core.runtime.agent.desired_state")
StateDatabase = _find("StateDatabase", "mobe.kernel", "mobe.core.app.state_db")
MemberTurnSet = _find("MemberTurnSet", "mobe.core.domain.cells.ports")
ReconcileMemberPhase = _find("ReconcileMemberPhase", "mobe.core.domain.cells.reconcile")
ports = importlib.import_module("mobe.core.runtime.ports")


class _Host:
    """The terminal host: the terminals there are, the state each program reported and the lines typed into it."""

    def __init__(self) -> None:
        self.rows: tuple[Any, ...] = ()
        self.launches: list[tuple[Any, dict[str, Any]]] = []
        self.status: dict[str, tuple[str, str | None, int]] = {}
        self.watchers: list[Any] = []
        self.sent: list[tuple[str, str]] = []

    def member_status(self, observed: Any) -> Any:
        return self.status.get(observed.launch_id)

    def member_records(self) -> dict[Any, Any]:
        status = _find("TerminalStatus", "mobe.core.app.terminals.client")
        records = {}
        for row in self.rows:
            if row.evidence is ports.TerminalEvidence.LIVE:
                state, kind, since = self.status.get(row.launch_id, (None, None, None))
                records[row.key] = SimpleNamespace(address=row.ref, state="live", status_ms=since,
                                                   status=status(state, kind) if state else None)
        return records

    def watch(self, changed: Any) -> Any:
        self.watchers.append(changed)
        return lambda: self.watchers.remove(changed)

    def report(self, launch_id: str, state: str) -> None:
        self.status[launch_id] = (state, None, 1)
        for changed in tuple(self.watchers):
            changed(None)

    def require_client(self) -> "_Host":
        return self

    def terminal_send(self, address: str, text: str) -> None:
        self.sent.append((address, text))

    def observe_existing_member(self, observed: Any) -> None:
        assert observed in self.rows

    def ensure_running(self) -> "_Host":
        return self

    def member_snapshot(self, key: Any) -> Any:
        return self.member_roles_snapshot((key,))

    def member_roles_snapshot(self, keys: Any) -> tuple[Any, ...]:
        return tuple(row for row in self.rows if row.key in keys)

    def ensure_running_and_run_terminal(self, argv: Any, **kwargs: Any) -> Any:
        self.launches.append((argv, kwargs))
        key = ports.MemberTerminalKey(kwargs["agent_id"], kwargs["member"], kwargs["role"])
        row = ports.ObservedTerminal(key, str(len(self.launches)), ports.TerminalEvidence.LIVE,
                                     kwargs["spec_digest"], "core", kwargs["launch_id"].hex, process_pid=os.getpid())
        self.rows = (*self.rows, row)
        return SimpleNamespace(address=row.ref)

    def core_absent(self) -> bool:
        return False

    def close_for_daemon_shutdown(self, *_: Any, **__: Any) -> None:
        """The terminals stay: the host outlives the daemon."""

    def stop_member_terminal(self, row: Any, *, ended_only: bool = False) -> None:
        self.rows = tuple(item for item in self.rows if (item.ref, item.launch_id) != (row.ref, row.launch_id))


class _Daemon:
    """One daemon over ``home``: the production lifecycle manager, harness runtime, launcher and connector."""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch, host: _Host) -> None:
        monkeypatch.setattr(members, "live_terminal_digest", _LIVE_DIGEST)
        monkeypatch.setattr(members, "member_supervisor", lambda app: host)
        monkeypatch.setattr(shutil, "which", lambda name, *_, **__: f"/usr/bin/{name}")
        monkeypatch.setenv("HOME", str(home / "user-home"))
        self.home, self.root, self.host, self.pending = home, home.parent.resolve(), host, []
        self.app = app = application(home)
        app._member_terminal_supervisor = host
        app._expire_previous_generation_lifecycle_state()
        socket_path = _find("hc_core_socket_path", "mobe.kernel")
        socket_path(app.mobe_home).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        runtime_host = app._agent_session_domains.actor_hosts.host_for("daemon-runtime")
        self.connector = _fit(
            MemberTerminalConnector, app, actor_host=runtime_host, inbox=SimpleNamespace(has_pending_work=lambda _: bool(self.pending)),
            drain_member_turns=lambda: None, supervisor_for=lambda _: host)
        app._member_terminal_connector = self.connector
        self.notices = getattr(self.connector, "notices", None)
        self.held = False
        if self.notices is None:
            self.connector.open_turns = self._turns
        gate = _find("python_worker_delivery_gate", "mobe.core.app.application.wiring.delivery_hooks")
        self._launcher = _fit(
            HarnessLauncher, interactive_connectors={"claude": self.connector}, worker_channel_factory=self._channel,
            python_delivery_gate=gate, actor_host=runtime_host,
            recorded_codex_versions=_find("recorded_codex_versions", "mobe.core.app.application.wiring.delivery_hooks"), state_dir=app.state_dir, daemon_epoch=app.epoch,
            last_session_id_reader=lambda spec: app.agents.require(spec.name).last_session_id,
            runtime_launch_custody=app._agent_runtime_launch_custody,
            process_observer=getattr(getattr(app, "_cell_member_policies", None), "record_launch_process", None))
        self.events = CorrelatedDomainEvents()
        identity = _find("AgentIdentityProjectionView", "mobe.core.app.composition.views")
        persistence = getattr(app, "_state_persistence", None)
        reporting = _find("reporting_own_process", "mobe.core.app.processes.process_owner")
        actor = _fit(
            HarnessRuntimeActor, self, restart_backoff_seconds=1.0, actor_host=runtime_host,
            automatic_restore_allowed=self.connector.automatic_restore_allowed, orphan_logger=app._log,
            event_sink=self.events, desired_state=getattr(persistence, "settled_desired", app.desired_state),
            desired_state_io_factory=_find(
                "DesiredStateIoPort", "mobe.core.app.state_persistence.impl.desired_state_io"),
            orphan_processes_factory=_find("OrphanProcessAuthority", "mobe.core.app.processes.orphan_processes"),
            process_owner_factory=reporting(app) if reporting else _find(
                "own_process", "mobe.core.app.processes.process_owner"),
            persistence_late_result=getattr(persistence, "result", None),
            agent_identity=identity(app._agent_session_domains))
        client = _fit(HarnessPortClient, actor, self.events, actor_host=runtime_host)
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

    def _turns(self, agent_id: str, member: str, **_: Any) -> Any:
        key = ports.MemberTerminalKey(agent_id, member, "tui")
        live = next((row.launch_id for row in self.host.member_snapshot(key)), None)
        ended = not any(row.evidence is ports.TerminalEvidence.LIVE for row in self.host.member_snapshot(key))
        return MemberTurnSet(launch_id=live, complete=ended or not self.held)

    def _channel(self, spec: Any) -> Any:
        launch = None if member_launch_policy is None else member_launch_policy(self.app, spec)
        authority = None if launch is None else WorkerAuthorityPolicy(
            dict(launch.launch_options), launch.version, launch.digest)
        return _fit(
            build_worker_channel, actor=self.app._canonical_harness_uri(spec.name, spec),
            session_ref=spec.session_ref or str(uuid4()), node_id=self.app.node_id, owner=self.app.owner,
            full_access=None if member_full_access is None else member_full_access(self.app, spec),
            mobe_home=self.app.mobe_home, state_dir=self.app.state_dir, authority=authority)

    def start(self, spec: Any) -> Any:
        opened = len(self.host.launches)
        process = self._launcher.start(spec)
        if len(self.host.launches) > opened:
            self._save_conversation(spec, process.session_ref)
            self.host.report(self.host.rows[-1].launch_id, "idle")
        return process

    def _save_conversation(self, spec: Any, session_ref: str) -> None:
        directory = Path(self.app.mobe_home).resolve() / "agents" / spec.name / "state"
        assert directory.is_relative_to(self.root), directory
        for part in ("sessions", "claude", claude_project_dir_name(spec.cwd or self.app.test_workspace)):
            directory = directory / part
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)
        (directory / f"{session_ref}.jsonl").write_text("{}\n", encoding="utf-8")

    def close(self) -> None:
        self.connector.close()
        if self.app in _TEST_APPLICATIONS:
            close_cell_runtime(self.app)
            _TEST_APPLICATIONS.remove(self.app)
            self.app._close()
            self.app._close_home_lease()
        self.events.close()


def _copy_state(app: Any, home: Path) -> None:
    """What a daemon killed now would leave on disk, copied into the home of the next one."""

    database = StateDatabase(Path(app.state_dir) / "lifecycle-operations.sqlite3").path
    skipped = {database.name, f"{database.name}-wal", f"{database.name}-shm"}
    ephemeral = shutil.ignore_patterns("*.sock", "*.lock", "*.lease", "hc*", "m-*")

    def ignore(directory: str, names: list[str]) -> set[str]:
        found = ephemeral(directory, names)
        return found | skipped.intersection(names) if Path(directory) == database.parent else found

    shutil.copytree(database.parent, home, dirs_exist_ok=True, ignore=ignore)
    with closing(sqlite3.connect(database)) as reader, closing(sqlite3.connect(home / database.name)) as writer:
        reader.backup(writer)


def _call(app: Any, method: str, params: dict[str, Any]) -> Any:
    answer = app.handle(method, params)
    assert answer.get("ok", True), (method, answer)
    return answer


def _member(app: Any) -> Any:
    snapshot = app._cell_reconcile_coordinator.snapshot(app.agents.require("foo").cell_id)
    return next((item for item in snapshot.members if item.name == _HELPER), None) if snapshot else None


def _row(app: Any) -> Any:
    state_db = StateDatabase(Path(app.state_dir) / "lifecycle-operations.sqlite3")
    store = DesiredStateStore(Path(app.state_dir) / "desired-state.json", state_db=state_db)
    return next((row for row in store.load().harnesses if row.name == "foo" and row.member == _HELPER), None)


def _change(app: Any, fields: dict[str, Any]) -> None:
    cell = _call(app, "agent.cell.get", {"name": "foo"})["cell"]
    wanted = dict(cell["params"].get("cell.members") or {})
    wanted[_HELPER] = {**wanted.get(_HELPER, {"kind": "claude", "cwd": app.test_workspace}), **fields}
    refs = list(cell["members"])
    if _HELPER not in [item["ref"] for item in refs]:
        refs.append({"ref": _HELPER, "role": "harness"})
    _call(app, "agent.cell.update", {
        "name": "foo", "expectedRevision": cell["revision"], "members": refs,
        "params": {**cell["params"], "cell.members": wanted}})


def _terminals(host: _Host) -> list[Any]:
    return [row for row in host.rows if row.key.member == _HELPER]


def _opened(host: _Host) -> int:
    return sum(1 for _, options in host.launches if options["member"] == _HELPER)


def _facts(daemon: _Daemon, tag: str) -> None:
    app, host = daemon.app, daemon.host
    row = _row(app)
    live = {item.launch_id for item in _terminals(host)}
    print("MEASURED", tag, {
        "row": None if row is None else row.status,
        "token": None if row is None else str(members.launch_resource_token(app.desired_state.load(), row))[:8],
        "processes(token,current)": [
            (process.token[:8], process._launch_current()) for process in tuple(daemon.connector._processes)
            if process.observed.launch_id in live],
        "terminals": [item.evidence.name for item in _terminals(host)],
        "opened": _opened(host), "typed": len(host.sent)})


def _maintain(daemon: _Daemon, seconds: int) -> None:
    """Wait while the maintenance pass runs once a second, as ``runtime/bridge.py`` runs it."""

    for _ in range(seconds):
        daemon.app._harnesses.reconcile()
        time.sleep(1.0)


def _until(daemon: _Daemon, condition: Any, seconds: float = 15.0) -> bool:
    """Run the maintenance pass until ``condition`` holds, at most ``seconds``; the caller asserts afterwards."""

    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        daemon.app._harnesses.reconcile()
        time.sleep(0.1)
    return True


def _add_helper(daemon: _Daemon) -> None:
    app, host = daemon.app, daemon.host
    _call(app, "agent.start", {"name": "foo", "harness": "claude", "cwd": app.test_workspace})
    wait_until(lambda: app.agents.require("foo").cell_id, timeout=15.0)
    _change(app, {})
    _maintain(daemon, 3)
    declared = _member(app)
    print("MEASURED declared only:", None if declared is None else (declared.phase.name, declared.last_error),
          "terminals", len(_terminals(host)))
    if not _terminals(host):
        _call(app, "agent.start", {"name": "foo", "harness": "claude", "member": _HELPER, "cwd": app.test_workspace})
    wait_until(lambda: (member := _member(app)) is not None and member.phase is ReconcileMemberPhase.READY,
               timeout=30.0)
    assert len(_terminals(host)) == 1 and _row(app).status == "running"


def _boot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: _Host) -> tuple[_Daemon, Path]:
    daemon = _Daemon(tmp_path, monkeypatch, host)
    workspace = tmp_path / "work"
    workspace.mkdir()
    daemon.app.test_workspace = str(workspace)
    assert cell_runtime(daemon.app) is not None
    return daemon, workspace


def test_the_added_member_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The set-up of the cases below, alone: run it first; when it fails they measure nothing."""

    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    try:
        _add_helper(daemon)
        _facts(daemon, "before")
    finally:
        daemon.close()


def _restart(daemon: _Daemon, monkeypatch: pytest.MonkeyPatch, old: Any, how: str, fields: dict[str, Any]) -> None:
    """Change a setting of the added member: while it is idle, or so that its program is seen to end first."""

    app, host = daemon.app, daemon.host
    if how == "idle":
        _change(app, fields)
    else:
        daemon.held = True
        host.report(old.launch_id, "working")
        _change(app, fields)
        wait_until(lambda: _member(app).waiting_for_restart_turn, timeout=15.0)
        with monkeypatch.context() as held:
            held.setattr(daemon.connector, "open_turns",
                         lambda *_, **__: MemberTurnSet(launch_id=old.launch_id, complete=False))
            host.rows = tuple(replace(row, evidence=ports.TerminalEvidence.PROGRAM_ENDED) if row == old else row
                              for row in host.rows)
            assert _until(daemon, lambda: _row(app).status == "stopped")
            _facts(daemon, "ended, restart still held")
        daemon.held = False


def _next_daemon(
    daemon: _Daemon, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, workspace: Path,
    between: Callable[[Path], None] = lambda _home: None,
) -> _Daemon:
    """Kill ``daemon`` and start another one over what it left on disk, at the same path.

    The Agent home receipts name absolute paths, so the copy takes the place of the home it was taken from.
    """

    saved = tmp_path_factory.mktemp("next")
    assert Path(daemon.app.state_dir).resolve() == daemon.home.resolve()
    _copy_state(daemon.app, saved)
    daemon.close()
    shutil.rmtree(daemon.home)
    saved.rename(daemon.home)
    between(daemon.home)
    later = _Daemon(daemon.home, monkeypatch, daemon.host)
    later.app.test_workspace = str(workspace)
    restore_harnesses(later.app)
    assert cell_runtime(later.app) is not None
    return later


@pytest.mark.parametrize(("how", "setting"), [("idle", "rules"), ("idle", "model"), ("ended-first", "model")])
def test_an_added_member_after_a_restart(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, how: str, setting: str
) -> None:
    host = _Host()
    daemon, workspace = _boot(tmp_path, monkeypatch, host)
    later = None
    try:
        app = daemon.app
        _add_helper(daemon)
        _facts(daemon, "before")
        old, = _terminals(host)
        opened = _opened(host)
        fields = {"model": "claude-other-model"} if setting == "model" else {"deny": ["Bash(rm:*)"]}

        _restart(daemon, monkeypatch, old, how, fields)

        wait_until(lambda: _opened(host) == opened + 1 and _member(app).phase is ReconcileMemberPhase.READY,
                   timeout=30.0)
        _maintain(daemon, 2)
        _facts(daemon, "after the restart")
        after_restart = (_row(app).status, len(_terminals(host)))

        after_message = None
        if daemon.notices is None:
            print("MEASURED message step: not set up, this version types no notice line into a terminal")
        else:
            launches, typed = _opened(host), len(host.sent)
            daemon.pending.append(1)
            app._notify_member_terminal(app._canonical_harness_uri("foo", _row(app)))
            _until(daemon, lambda: len(host.sent) > typed)
            _maintain(daemon, 1)
            daemon.pending.clear()
            _facts(daemon, "after a message")
            refs = {row.ref for row in _terminals(host)}
            lines = [address for address, _ in host.sent[typed:]]
            after_message = (_opened(host) - launches, len(lines), set(lines) <= refs)

        launches = _opened(host)
        running = {row.launch_id for row in _terminals(host)}
        daemon, later = None, _next_daemon(daemon, tmp_path_factory, monkeypatch, workspace)
        _until(later, lambda: any(
            process.observed.launch_id in running for process in tuple(later.connector._processes)))
        _maintain(later, 2)
        _facts(later, "after the daemon started again")
        after_daemon = (
            _opened(host) - launches, {row.launch_id for row in _terminals(host)} == running,
            any(process.observed.launch_id in running for process in tuple(later.connector._processes)))

        assert after_restart == ("running", 1)
        assert after_message in (None, (0, 1, True))
        assert after_daemon == (0, True, True)
    finally:
        for item in (daemon, later):
            if item is not None:
                item.close()


@pytest.mark.parametrize("status", ["running", "stopped"])
def test_an_unfinished_receipt_of_the_last_daemon_does_not_stop_the_first_start(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """A running row is started by the next daemon; a stopped one is held until the user starts the member."""

    host = _Host()
    daemon, workspace = _boot(tmp_path, monkeypatch, host)
    later = None
    try:
        _add_helper(daemon)
        opened = _opened(host)
        host.rows = ()

        def left_behind(home: Path) -> None:
            store = DesiredStateStore(
                home / "desired-state.json", state_db=StateDatabase(home / "lifecycle-operations.sqlite3"))
            state = store.load()
            receipt = StoredLifecycleReceipt(
                domain="harness", attempt_token="attempt", operation_id="operation",
                resource_key=f"harness:claude:{_HELPER}", expected_resource_token=None,
                provenance=MutationProvenance(False, False, "a-token"), completed=False)
            store.save(replace(
                state,
                harnesses=tuple(replace(row, status=status) if row.member == _HELPER else row
                                for row in state.harnesses),
                lifecycle_resources=tuple(item for item in state.lifecycle_resources
                                          if item.resource_key != receipt.resource_key),
                lifecycle_receipts=(*state.lifecycle_receipts, receipt)))
            print("MEASURED left for the next daemon:", [item.operation_id for item in store.load().lifecycle_receipts])

        daemon, later = None, _next_daemon(daemon, tmp_path_factory, monkeypatch, workspace, left_behind)
        assert "operation" not in [item.operation_id for item in later.app.desired_state.load().lifecycle_receipts]
        if status == "stopped":
            _maintain(later, 3)
            held = _member(later.app)
            print("MEASURED before the user's start:", held.phase.name, held.last_error, "opened", _opened(host) - opened)
            assert (held.last_error, _opened(host) - opened) == ("member-held", 0)
            _call(later.app, "agent.start",
                  {"name": "foo", "harness": "claude", "member": _HELPER, "cwd": str(workspace)})
        _until(later, lambda: _opened(host) == opened + 1
               and (member := _member(later.app)) is not None and member.phase is ReconcileMemberPhase.READY, 30.0)
        _maintain(later, 2)
        _facts(later, "after the daemon started again")

        assert (_opened(host) - opened, len(_terminals(host)), _row(later.app).status) == (1, 1, "running")
    finally:
        for item in (daemon, later):
            if item is not None:
                item.close()


def _token(app: Any) -> Any:
    return members.launch_resource_token(app.desired_state.load(), _row(app))


def test_the_row_is_replaced_only_while_unmoved_and_goes_back_with_its_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon, _ = _boot(tmp_path, monkeypatch, _Host())
    try:
        _add_helper(daemon)
        app = daemon.app
        row, token = _row(app), _token(app)
        wanted = replace(row, model="claude-other-model")
        write = app.desired_state.replace_harness_if_unchanged
        assert write(row, "stale-token", wanted) is None
        assert write(wanted, token, row) is None
        assert (_row(app), _token(app)) == (row, token)

        written = write(row, token, wanted)
        assert (_row(app), _token(app)) == (wanted, written.resource_token) and written.resource_token != token

        write(wanted, written.resource_token, row, written)
        assert (_row(app), _token(app)) == (row, token)
    finally:
        daemon.close()


def _record(app: Any) -> Any:
    token = _token(app)
    return next(item for item in app.desired_state.load().lifecycle_resources if item.resource_token == token)


def test_the_mark_of_an_end_not_yet_confirmed_goes_with_the_write_and_comes_back_with_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon, _ = _boot(tmp_path, monkeypatch, _Host())
    try:
        _add_helper(daemon)
        app = daemon.app
        assert app.desired_state.shelve_terminal_launch(_row(app), _token(app))
        stopped, token = _row(app), _token(app)
        assert _record(app).payload["unconfirmedEnd"] is True

        written = app.desired_state.replace_harness_if_unchanged(stopped, token, replace(stopped, status="running"))
        assert "unconfirmedEnd" not in _record(app).payload
        assert not app.desired_state.confirm_terminal_end(token)

        app.desired_state.replace_harness_if_unchanged(
            _row(app), written.resource_token, stopped, written)
        assert (_row(app), _token(app)) == (stopped, token)
        assert _record(app).payload["unconfirmedEnd"] is True
        assert app.desired_state.confirm_terminal_end(token)
    finally:
        daemon.close()


@pytest.mark.parametrize("meanwhile", ["nothing", "user-stop"])
def test_a_restart_that_fails_leaves_the_row_as_it_was_or_as_the_user_left_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    try:
        _add_helper(daemon)
        app = daemon.app
        row, token = _row(app), _token(app)
        seen: list[tuple[str, str | None]] = []

        def refuse(*_: Any, **__: Any) -> Any:
            current = _row(app)
            if current is not None:
                seen.append((current.status, current.model))
                if meanwhile == "user-stop":
                    app.desired_state.remove_harness(current.harness, current.name, current.member)
            raise OSError("the terminal host refused")

        monkeypatch.setattr(host, "ensure_running_and_run_terminal", refuse)
        _change(app, {"model": "claude-other-model"})
        wait_until(lambda: _member(app).last_error is not None, timeout=60.0)

        assert seen[0] == ("running", "claude-other-model")
        if meanwhile == "user-stop":
            assert _row(app) is None
        else:
            assert (_row(app), _token(app)) == (row, token)
    finally:
        daemon.close()


def test_a_rules_change_while_the_member_works(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A change of rules alone restarts at once, also while the program reports it is working (#2955).

    Such a change is applied by ``POLICY_APPLY``, which does not ask for the terminal's turn.
    """

    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    try:
        _add_helper(daemon)
        app = daemon.app
        old, = _terminals(host)
        opened = _opened(host)
        daemon.held = True
        host.report(old.launch_id, "working")
        agent_id = app.agents.require("foo").agent_id
        turns = daemon.connector.open_turns(agent_id, _HELPER)
        assert not turns.complete or turns.open_report_ids
        _change(app, {"deny": ["Bash(rm:*)"]})
        assert _until(daemon, lambda: old not in _terminals(host) and _opened(host) == opened + 1, 10.0)
    finally:
        daemon.close()


class _Gate:
    """Holds the first call of one method of the harness port that is for the added member.

    ``entered`` says the call was made; it goes on at ``release``, and ``fails`` makes it raise instead.
    """

    def __init__(self, daemon: _Daemon, monkeypatch: pytest.MonkeyPatch, method: str, *, fails: bool = False) -> None:
        self.entered, self.release, self.returned = threading.Event(), threading.Event(), threading.Event()
        real = getattr(daemon.app._harnesses, method)

        def held(*args: Any, **kwargs: Any) -> Any:
            member = kwargs.get("member") or getattr(args[0], "member", None)
            if member != _HELPER or self.entered.is_set():
                return real(*args, **kwargs)
            self.entered.set()
            assert self.release.wait(30.0)
            try:
                if fails:
                    raise RuntimeError("the start failed late")
                return real(*args, **kwargs)
            finally:
                self.returned.set()

        monkeypatch.setattr(daemon.app._harnesses, method, held)


def _receipts(daemon: _Daemon, monkeypatch: pytest.MonkeyPatch, gate: _Gate) -> list[tuple[Any, ...]]:
    """(action, succeeded, held start had returned) of every effect the reconciler is told about."""

    seen: list[tuple[Any, ...]] = []
    coordinator = daemon.app._cell_reconcile_coordinator
    complete = coordinator.complete_effect

    def record(completion: Any) -> Any:
        seen.append((completion.action.name, completion.succeeded, gate.returned.is_set()))
        return complete(completion)

    monkeypatch.setattr(coordinator, "complete_effect", record)
    return seen


def _runs_only(daemon: _Daemon, model: str) -> None:
    app, host = daemon.app, daemon.host

    def one_program_with_the_model() -> bool:
        live = _terminals(host)
        member = _member(app)
        return (len(live) == 1 and member is not None and member.phase is ReconcileMemberPhase.READY
                and any(model in argv for argv, options in host.launches
                        if options["launch_id"].hex == live[0].launch_id))

    reached = _until(daemon, one_program_with_the_model)
    _maintain(daemon, 2)
    _facts(daemon, "at the end")
    assert reached and one_program_with_the_model()
    assert (_row(app).status, _row(app).model) == ("running", model)
    live, = _terminals(host)
    process, = [item for item in daemon.connector._processes if item.observed.launch_id == live.launch_id]
    assert process._launch_current()


@pytest.mark.parametrize("fails", [True, False], ids=["the-old-start-fails", "the-old-start-goes-on"])
def test_a_second_model_change_while_the_first_start_is_about_to_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """The first start is held after its last look and before the launch; then the model changes again."""

    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    gate = None
    try:
        _add_helper(daemon)
        app = daemon.app
        gate = _Gate(daemon, monkeypatch, "start", fails=fails)
        _change(app, {"model": "claude-second-model"})
        assert _until(daemon, gate.entered.is_set)
        opened = _opened(host)
        _change(app, {"model": "claude-third-model"})
        _until(daemon, lambda: _opened(host) > opened, 5.0)
        gate.release.set()
        assert gate.returned.wait(30.0)
        _runs_only(daemon, "claude-third-model")
    finally:
        if gate is not None:
            gate.release.set()
        daemon.close()


@pytest.mark.parametrize("second", ["model", "rules"])
def test_a_start_overtaken_while_it_waits_for_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    """The first program is up and its start waits for readiness; then a setting changes again."""

    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    gate = None
    try:
        _add_helper(daemon)
        app = daemon.app
        gate = _Gate(daemon, monkeypatch, "wait_ready")
        _change(app, {"model": "claude-second-model"})
        assert _until(daemon, gate.entered.is_set)
        opened = _opened(host)
        _change(app, {"model": "claude-third-model"} if second == "model" else {"deny": ["Bash(rm:*)"]})
        _until(daemon, lambda: _opened(host) > opened, 5.0)
        gate.release.set()
        assert gate.returned.wait(30.0)
        _runs_only(daemon, "claude-third-model" if second == "model" else "claude-second-model")
    finally:
        if gate is not None:
            gate.release.set()
        daemon.close()


def test_a_member_removed_while_its_start_is_about_to_run_stays_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old program ended first, so the row is stopped. The removal's stop is done before the held start launches.

    Its receipt comes after that start has ended what it launched.
    """

    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    gate = None
    try:
        _add_helper(daemon)
        app = daemon.app
        old, = _terminals(host)
        gate = _Gate(daemon, monkeypatch, "start")
        receipts = _receipts(daemon, monkeypatch, gate)
        _restart(daemon, monkeypatch, old, "ended-first", {"model": "claude-second-model"})
        assert _until(daemon, gate.entered.is_set)
        removed = threading.Event()
        remove = app._harnesses.remove

        def observed_remove(*args: Any, **kwargs: Any) -> Any:
            answer = remove(*args, **kwargs)
            removed.set()
            return answer

        monkeypatch.setattr(app._harnesses, "remove", observed_remove)
        opened, before = _opened(host), len(receipts)
        cell = _call(app, "agent.cell.get", {"name": "foo"})["cell"]
        _call(app, "agent.cell.update", {
            "name": "foo", "expectedRevision": cell["revision"],
            "members": [item for item in cell["members"] if item["ref"] != _HELPER],
            "params": {**cell["params"], "cell.members": {
                name: value for name, value in (cell["params"].get("cell.members") or {}).items() if name != _HELPER}}})
        assert removed.wait(30.0)
        _maintain(daemon, 1)
        early = [item for item in receipts[before:] if item[0] == "STOP"]
        gate.release.set()
        assert gate.returned.wait(30.0)
        assert _until(daemon, lambda: any(item[0] == "STOP" for item in receipts[before:]))
        _maintain(daemon, 3)
        _facts(daemon, "after the removal")
        print("MEASURED receipts", receipts, "stop receipts before the start launched", early)

        assert early == []
        assert [item for item in receipts[before:] if item[0] == "STOP"] == [("STOP", True, True)]
        assert _opened(host) == opened + 1 and _terminals(host) == []
        assert _row(app) is None or _row(app).status == "stopped"
    finally:
        if gate is not None:
            gate.release.set()
        daemon.close()


def test_a_user_stop_while_the_start_waits_is_not_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    gate = None
    try:
        _add_helper(daemon)
        app = daemon.app
        gate = _Gate(daemon, monkeypatch, "wait_ready")
        receipts = _receipts(daemon, monkeypatch, gate)
        _change(app, {"model": "claude-second-model"})
        assert _until(daemon, gate.entered.is_set)
        _call(app, "agent.stop", {"name": "foo"})
        opened = _opened(host)
        gate.release.set()
        assert gate.returned.wait(30.0)
        _maintain(daemon, 5)
        _facts(daemon, "after the user stop")
        print("MEASURED receipts", receipts, None if _member(app) is None else _member(app).last_error)

        assert _opened(host) == opened and _terminals(host) == []
        assert _row(app) is None
    finally:
        if gate is not None:
            gate.release.set()
        daemon.close()


def test_a_daemon_closing_while_a_start_waits_leaves_no_unfinished_record(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start lets go without touching its program; the next daemon takes it back."""

    from mobe.core.app.composition.cells.member_rows.order import MemberEffectOrder

    host = _Host()
    daemon, workspace = _boot(tmp_path, monkeypatch, host)
    gate, later = None, None
    try:
        _add_helper(daemon)
        app = daemon.app
        gate = _Gate(daemon, monkeypatch, "wait_ready")
        _change(app, {"model": "claude-second-model"})
        assert _until(daemon, gate.entered.is_set)
        running = {row.launch_id for row in _terminals(host)}
        database = StateDatabase(Path(app.state_dir) / "lifecycle-operations.sqlite3").path
        closed, close = threading.Event(), MemberEffectOrder.close

        def observed_close(order: Any) -> None:
            close(order)
            closed.set()
            gate.release.set()

        monkeypatch.setattr(MemberEffectOrder, "close", observed_close)
        opened = _opened(host)
        saved = tmp_path_factory.mktemp("closed")
        daemon.close()
        assert closed.is_set() and gate.returned.is_set()
        with closing(sqlite3.connect(database)) as reader:
            unfinished = reader.execute(
                "SELECT operation_id, state FROM lifecycle_operations WHERE state IN ('running','compensating')"
            ).fetchall()
        print("MEASURED unfinished records after close", unfinished)
        assert unfinished == []
        assert {row.launch_id for row in _terminals(host)} == running
        _copy_state(app, saved)
        daemon = None
        shutil.rmtree(tmp_path)
        saved.rename(tmp_path)
        later = _Daemon(tmp_path, monkeypatch, host)
        later.app.test_workspace = str(workspace)
        restore_harnesses(later.app)
        assert cell_runtime(later.app) is not None
        _until(later, lambda: any(
            process.observed.launch_id in running for process in tuple(later.connector._processes)))
        _maintain(later, 2)
        _facts(later, "after the daemon started again")
        assert _opened(host) == opened and {row.launch_id for row in _terminals(host)} == running
    finally:
        if gate is not None:
            gate.release.set()
        for item in (daemon, later):
            if item is not None:
                item.close()


@pytest.mark.parametrize("meanwhile", ["program-ended", "user-stop"])
def test_a_row_that_moved_before_the_write_starts_the_member_unless_the_user_stopped_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    try:
        _add_helper(daemon)
        app = daemon.app
        opened = _opened(host)
        write = app.desired_state.replace_harness_if_unchanged
        calls: list[Any] = []

        def moved_first(row: Any, token: str, *rest: Any) -> Any:
            if not calls:
                if meanwhile == "program-ended":
                    assert app.desired_state.shelve_terminal_launch(row, token)
                else:
                    app.desired_state.remove_harness(row.harness, row.name, row.member)
            calls.append(row)
            return write(row, token, *rest)

        monkeypatch.setattr(app.desired_state, "replace_harness_if_unchanged", moved_first)
        _change(app, {"model": "claude-other-model"})
        if meanwhile == "program-ended":
            wait_until(lambda: _opened(host) == opened + 1 and _member(app).phase is ReconcileMemberPhase.READY,
                       timeout=30.0)
            assert [row.status for row in calls] == ["running", "stopped"]
            assert (_row(app).status, _row(app).model) == ("running", "claude-other-model")
        else:
            wait_until(lambda: _member(app).last_error is not None, timeout=30.0)
            assert _row(app) is None and _opened(host) == opened
    finally:
        daemon.close()


@pytest.mark.parametrize("ends", [True, False])
def test_a_member_that_is_not_ready_is_ended_before_its_row_goes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ends: bool
) -> None:
    host = _Host()
    daemon, _ = _boot(tmp_path, monkeypatch, host)
    try:
        _add_helper(daemon)
        app = daemon.app
        row, token = _row(app), _token(app)
        opened = _opened(host)

        def not_ready(*_: Any, **__: Any) -> bool:
            if not ends:
                def refuse(*_: Any, **__: Any) -> None:
                    raise OSError("the terminal host refused")

                monkeypatch.setattr(host, "stop_member_terminal", refuse)
            return False

        monkeypatch.setattr(app._harnesses, "wait_ready", not_ready)
        _change(app, {"model": "claude-other-model"})
        wait_until(lambda: _member(app).last_error is not None, timeout=60.0)

        assert _opened(host) == opened + 1
        if ends:
            assert not _terminals(host)
            assert (_row(app), _token(app)) == (row, token)
        else:
            assert len(_terminals(host)) == 1
            assert (_row(app).status, _row(app).model) == ("running", "claude-other-model")
    finally:
        daemon.close()
