"""Stop and delete a terminal Agent whose terminal service is gone (#2522).

The supervisor, the member terminal connector and the lifecycle manager are the
product ones. The terminal service is the wire-compatible fake; "gone" leaves
its socket file behind and nothing listening. The program of a member is a real
child process, so no pid named here belongs to anything else.

Not covered: after that refused stop of a Codex pair, a deletion goes through
while the app-server still runs (#2795).
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.members import _active_members
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.edge.adapters.harness.codex import interface
from mobe.core.edge.api.mcp.channel import ownership
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import DaemonRequestError, ProcessLivenessState, hc_core_socket_path
from tests.daemon.terminals.fake_hc.server import FakeHcServer
from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _lock
from tests.identity.agents.registry.entity.support import enable_routines


class _Host(FakeHcServer):
    """The fake service, whose kill also ends the real program it names."""

    programs: list[subprocess.Popen] = []
    exit_delay = 0.0

    def _finish(self, address, *args, **kwargs):
        pid = self._require_terminal(address).pid
        for program in self.programs:
            if program.pid == pid:
                if self.exit_delay:
                    threading.Timer(self.exit_delay, program.kill).start()
                else:
                    program.kill()
        return super()._finish(address, *args, **kwargs)


class _Service:
    def __init__(self, endpoint, program_pid):
        self.endpoint = endpoint
        self.program_pid = program_pid
        self.servers = []
        self.restart = "keeps"
        self.starts = 0

    def start(self, argv, env):
        assert argv[1:] == ("server", "start")
        self.starts += 1
        if self.servers and self.restart == "broken":
            raise OSError("injected terminal service start failure")
        time.sleep(0.2)
        self.endpoint.unlink(missing_ok=True)
        server = _Host(self.endpoint)
        server._next_pid = self.program_pid
        if self.servers and self.restart == "keeps":
            server._terminals = dict(self.servers[-1]._terminals)
            server._next_address = self.servers[-1]._next_address
        self.servers.append(server)

    def die(self):
        kept = self.endpoint.with_name("kept")
        kept.hardlink_to(self.endpoint)
        self.servers[-1].close()
        kept.replace(self.endpoint)

    def methods(self):
        return [frame["method"] for frame in self.servers[-1].frames]


@pytest.fixture
def terminals(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):
    program = subprocess.Popen(["sleep", "600"])
    monkeypatch.setattr(_Host, "programs", [program])
    service = _Service(hc_core_socket_path(app.mobe_home), program.pid)
    supervisor = PrivateCoreSupervisor(
        app.mobe_home, lock=_lock(), cleanup=lambda _: (), acquirer=lambda: tmp_path / "hc",
        launcher=service.start, active_launch_rows_source=lambda: _active_members(app),
    )
    app._member_terminal_supervisor = supervisor
    enable_routines(app, app.state_dir)
    connector = MemberTerminalConnector(app, inbox=None, drain_member_turns=lambda: None)

    def channel(spec):
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir)

    launcher = HarnessLauncher(
        interactive_connectors={"claude": connector, "codex": connector}, worker_channel_factory=channel,
        actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)
    app._inbox.pending_messages = lambda actor: ()
    service.program = program

    def start(name, harness="claude"):
        if service.servers:
            service.servers[-1]._next_pid = program.pid
        request = {"name": name, "harness": harness, "mode": "interactive", "cwd": str(tmp_path)}
        assert app.handle("agent.start", request)["running"]

    try:
        yield app, service, start
    finally:
        connector.close()
        supervisor.close_for_daemon_shutdown()
        for server in service.servers:
            server.close()
        program.kill()
        program.wait()


def _names(app):
    return sorted(row.name for row in app.desired_state.load().harnesses)


def _member_process(app, harness):
    """The member terminal process itself, not the owner that calls it from its own thread."""
    return app._harnesses.actor._records[f"{harness}:worker"].process._process


def _delete(app, name):
    preview = app.handle("agent.destroy.preview", {"name": name}, _trusted_message_origin="ipc")
    return app.handle("agent.destroy", {"operationId": preview["operationId"]}, _trusted_message_origin="ipc")


def test_stop_starts_the_service_once_and_asks_again(terminals):
    app, service, start = terminals
    start("worker")
    service.die()

    assert app.handle("agent.stop", {"name": "worker"})["ok"]

    assert service.starts == 2 and _names(app) == []
    assert service.methods().count("terminal.kill") == service.methods().count("terminal.rm") == 1


def test_an_unlisted_program_that_still_runs_is_not_stopped(terminals):
    app, service, start = terminals
    start("worker")
    service.restart = "lost"
    service.die()
    app._member_terminal_supervisor.ensure_running()
    app._harnesses.actor._records["claude:worker"].process.observe_facts()
    app._harnesses.reconcile()

    assert app._harnesses.actor.read_harness("claude:worker").running
    for _ in range(2):
        with pytest.raises(DaemonRequestError, match=f"End process {service.program.pid}, then stop it again"):
            app.handle("agent.stop", {"name": "worker"})
        assert _names(app) == ["worker"]

    service.program.kill()
    service.program.wait()
    assert app.handle("agent.stop", {"name": "worker"})["ok"]
    assert _names(app) == [] and "terminal.kill" not in service.methods()


def test_deleting_an_unlisted_program_names_its_process(terminals):
    app, service, start = terminals
    start("worker")
    service.restart = "lost"
    service.die()

    with pytest.raises(DaemonRequestError, match=f"End process {service.program.pid}, then delete the Agent again"):
        _delete(app, "worker")
    assert app.agents.get("worker") is not None and _names(app) == ["worker"]

    service.program.kill()
    service.program.wait()
    assert _delete(app, "worker")["destroyed"] and app.agents.get("worker") is None


def test_a_refused_deletion_works_with_a_new_preview(terminals):
    app, service, start = terminals
    start("worker")
    service.restart = "broken"
    service.die()

    with pytest.raises(DaemonRequestError, match="terminal service cannot be checked"):
        _delete(app, "worker")
    assert app.agents.get("worker") is not None and _names(app) == ["worker"]

    service.restart = "keeps"
    assert _delete(app, "worker")["destroyed"] and app.agents.get("worker") is None


@pytest.fixture
def codex_worker(terminals, monkeypatch):
    app, service, start = terminals
    session = "codex-thread"
    client = SimpleNamespace(member_thread=lambda expected=None: session, connect=lambda: None, disconnect=lambda: None)
    prepared = SimpleNamespace(server_argv=("codex", "app-server"), tui_argv=("codex", "--remote"),
                               environment={}, client=client)
    carrier = SimpleNamespace(start=lambda: None, stop=lambda *, disconnect: disconnect())
    monkeypatch.setattr(interface, "preflight_member_credential", lambda *_: None)
    monkeypatch.setattr(interface, "prepare_codex_terminals", lambda spec, **_: prepared)
    monkeypatch.setattr(interface, "create_member_carrier", lambda *args, **kwargs: carrier)
    programs = {role: subprocess.Popen(["sleep", "600"]) for role in ("app-server", "tui")}
    monkeypatch.setattr(_Host, "programs", list(programs.values()))
    supervisor = app._member_terminal_supervisor
    run = supervisor.ensure_running_and_run_terminal

    def run_role(argv, **kwargs):
        service.servers[-1]._next_pid = programs[kwargs["role"]].pid
        return run(argv, **kwargs)

    try:
        supervisor.ensure_running()
        monkeypatch.setattr(supervisor, "ensure_running_and_run_terminal", run_role)
        start("worker", "codex")
        yield app, service, programs
    finally:
        for process in programs.values():
            process.kill()
            process.wait()


def test_an_unlisted_codex_app_server_refuses_the_stop(codex_worker):
    app, service, programs = codex_worker
    programs["tui"].kill()
    programs["tui"].wait()
    service.restart = "lost"
    service.die()

    with pytest.raises(DaemonRequestError):
        app.handle("agent.stop", {"name": "worker"})
    assert app.agents.get("worker") is not None and programs["app-server"].poll() is None

    programs["app-server"].kill()
    programs["app-server"].wait()
    assert _delete(app, "worker")["destroyed"] and app.agents.get("worker") is None


def test_a_codex_member_with_one_listed_role_left_still_stops(codex_worker):
    app, service, programs = codex_worker
    process = _member_process(app, "codex")
    programs["app-server"].kill()
    programs["app-server"].wait()
    terminals = service.servers[-1]._terminals
    ended, = [name for name, row in terminals.items() if row.pid == programs["app-server"].pid]
    del terminals[ended]

    process.stop()

    assert service.methods().count("terminal.kill") == 1


def test_a_list_that_fills_between_two_reads_does_not_end_the_program(terminals, monkeypatch):
    app, service, start = terminals
    start("worker")
    process = _member_process(app, "claude")
    supervisor = app._member_terminal_supervisor
    read, caller, empty = supervisor.member_roles_snapshot, threading.current_thread(), []

    def first_read_empty(keys):
        if threading.current_thread() is caller and empty:
            empty.pop()
            return ()
        return read(keys)

    monkeypatch.setattr(supervisor, "member_roles_snapshot", first_read_empty)
    empty.append(True)
    assert process.liveness().state is not ProcessLivenessState.DEAD
    empty.append(True)
    with pytest.raises(RuntimeError, match="Cannot verify.*then stop it again.*restart the computer"):
        process.stop()
    assert "terminal.kill" not in service.methods()


def test_an_unconfirmed_process_is_not_offered_for_ending(terminals, monkeypatch):
    app, service, start = terminals
    start("worker")
    service.restart = "lost"
    service.die()
    monkeypatch.setattr(ownership, "_owner_process_status", lambda *_: ownership._OwnerProcessStatus.UNKNOWN)

    for reason, next_step, request in (
            ("Not stopped", "then stop it again", lambda: app.handle("agent.stop", {"name": "worker"})),
            ("was not deleted", "then delete the Agent again", lambda: _delete(app, "worker"))):
        way_out = f"close it, {next_step}. If that is still refused, restart the computer"
        with pytest.raises(DaemonRequestError, match=f"{reason}.*cannot be confirmed.*{way_out}") as refused:
            request()
        assert str(service.program.pid) not in str(refused.value) and "End process" not in str(refused.value)


def test_a_codex_pair_read_as_another_launch_does_not_end_a_live_program(codex_worker, monkeypatch):
    app, service, programs = codex_worker
    process = _member_process(app, "codex")
    supervisor = app._member_terminal_supervisor
    read, caller, reads, other = supervisor.member_roles_snapshot, threading.current_thread(), [], uuid4().hex

    def later_reads_show_another_launch(keys):
        rows = read(keys)
        if threading.current_thread() is caller:
            reads.append(True)
        if threading.current_thread() is not caller or len(reads) == 1:
            return rows
        return tuple(replace(row, launch_id=other) for row in rows)

    monkeypatch.setattr(supervisor, "member_roles_snapshot", later_reads_show_another_launch)
    with pytest.raises(RuntimeError, match="Cannot verify.*restart the computer"):
        process.stop()
    assert not process._closed and process.directory.exists() and "terminal.kill" not in service.methods()

    for program in programs.values():
        program.kill()
        program.wait()
    process.stop()
    assert process._closed


def _finish_terminal(service, pid):
    address, = [address for address, row in service.servers[-1]._terminals.items() if row.pid == pid]
    service.servers[-1].finish_terminal(address)


def _statuses(app):
    return [row.status for row in app.desired_state.load().harnesses]


def _wait_for_end(process):
    deadline = time.monotonic() + 5
    while process.liveness().state is not ProcessLivenessState.DEAD:
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_a_program_listed_as_ended_but_running_is_not_written_as_stopped(terminals):
    app, service, start = terminals
    start("worker")
    process = _member_process(app, "claude")
    binding = app._agent_liveness.binding(process.binding.actor)
    _finish_terminal(service, service.program.pid)

    assert process.liveness().state is ProcessLivenessState.UNKNOWN
    assert _statuses(app) == ["running"] and not process._closed
    assert app._agent_liveness.binding(process.binding.actor) == binding

    service.program.kill()
    service.program.wait()
    _wait_for_end(process)
    assert _statuses(app) == ["stopped"] and process._closed


def test_a_codex_app_server_is_ended_before_its_closed_viewer_is_written_as_stopped(codex_worker, monkeypatch):
    app, service, programs = codex_worker
    process = _member_process(app, "codex")
    monkeypatch.setattr(_Host, "exit_delay", 0.5)
    programs["tui"].kill()
    programs["tui"].wait()
    _finish_terminal(service, programs["tui"].pid)

    assert process.liveness().state is ProcessLivenessState.UNKNOWN
    assert "terminal.kill" in service.methods()
    assert _statuses(app) == ["running"] and not process._closed

    programs["app-server"].wait(5)
    _wait_for_end(process)
    assert _statuses(app) == ["stopped"] and not service.servers[-1]._terminals


def test_a_codex_app_server_that_cannot_be_ended_writes_nothing(codex_worker, monkeypatch):
    app, service, programs = codex_worker
    process = _member_process(app, "codex")
    supervisor = app._member_terminal_supervisor

    def refuse(*args, **kwargs):
        raise RuntimeError("Terminal stop was refused")

    with monkeypatch.context() as patch:
        patch.setattr(supervisor, "stop_member_terminal", refuse)
        programs["tui"].kill()
        programs["tui"].wait()
        _finish_terminal(service, programs["tui"].pid)
        assert process.liveness().state is ProcessLivenessState.UNKNOWN
        assert _statuses(app) == ["running"] and not process._closed

    _wait_for_end(process)
    assert _statuses(app) == ["stopped"] and programs["app-server"].wait(5) is not None


@pytest.mark.parametrize("other", ["launch", "pid"])
def test_a_codex_app_server_of_another_identity_is_left_alone(codex_worker, monkeypatch, other):
    app, service, programs = codex_worker
    process = _member_process(app, "codex")
    with process._lock:
        server, = [row for row in service.servers[-1]._terminals.values() if row.pid == programs["app-server"].pid]
        if other == "launch":
            server.labels = {**server.labels, "mobe.launch_id": uuid4().hex}
        else:
            server.pid = os.getpid()
        programs["tui"].kill()
        programs["tui"].wait()
        _finish_terminal(service, programs["tui"].pid)

    assert process.liveness().state is ProcessLivenessState.UNKNOWN
    assert "terminal.kill" not in service.methods() and programs["app-server"].poll() is None
    assert _statuses(app) == ["running"] and not process._closed


def test_a_stop_waits_a_moment_for_a_killed_program(terminals, monkeypatch):
    app, service, start = terminals
    start("worker")
    monkeypatch.setattr(_Host, "exit_delay", 0.3)

    assert app.handle("agent.stop", {"name": "worker"})["ok"]

    assert service.program.poll() is not None and _names(app) == []


def test_stop_starts_the_service_once_and_the_program_is_gone(terminals):
    app, service, start = terminals
    start("worker")
    service.restart = "lost"
    service.die()
    service.program.kill()
    service.program.wait()

    assert app.handle("agent.stop", {"name": "worker"})["ok"]
    assert service.starts == 2 and _names(app) == []


def test_an_ended_program_beside_a_new_one_still_stops_without_a_start(terminals, monkeypatch):
    app, service, start = terminals
    start("worker")
    server = service.servers[-1]
    (old,) = server._terminals.values()
    service.program.kill()
    service.program.wait()
    server._terminals["newer"] = replace(old, address="newer", pid=os.getpid(),
                                          labels={**old.labels, "mobe.launch_id": uuid4().hex})
    old.state, old.reason = "finished", "exited"
    calls = []
    monkeypatch.setattr(app._member_terminal_supervisor, "ensure_running", lambda: calls.append("ensure"))

    assert app.handle("agent.stop", {"name": "worker"})["ok"]

    assert not calls and service.starts == 1 and _names(app) == []
    assert "terminal.kill" not in service.methods()


def test_stop_is_refused_while_the_service_cannot_start_and_works_later(terminals):
    app, service, start = terminals
    start("worker")
    service.restart = "broken"
    service.die()
    directories = sorted(app.state_dir.glob("claude-member-*"))

    with pytest.raises(DaemonRequestError, match="terminal"):
        app.handle("agent.stop", {"name": "worker"})

    assert service.starts == 2 and _names(app) == ["worker"]
    assert directories and sorted(app.state_dir.glob("claude-member-*")) == directories
    service.restart = "keeps"
    assert app.handle("agent.stop", {"name": "worker"})["ok"]
    assert service.starts == 3 and _names(app) == []
    assert service.methods().count("terminal.kill") == 1


def test_delete_starts_the_service_for_a_running_member(terminals):
    app, service, start = terminals
    start("worker")
    service.die()

    assert _delete(app, "worker")["destroyed"] and app.agents.get("worker") is None
    assert service.starts == 2 and service.methods().count("terminal.kill") == 1


def test_two_stops_at_once_start_the_service_once(terminals):
    app, service, start = terminals
    start("worker")
    start("editor")
    service.die()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(app.handle, "agent.stop", {"name": name}) for name in ("worker", "editor")]
        assert all(result.result(timeout=60)["ok"] for result in results)

    assert service.starts == 2 and _names(app) == []
    assert service.methods().count("terminal.kill") == 2
