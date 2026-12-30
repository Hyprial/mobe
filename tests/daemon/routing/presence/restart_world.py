"""A daemon, its stored rows and a stand-in terminal host, for tests of a daemon restart.

The daemon, its stored rows, its routes, the harness runtime, the restore round
and the maintenance timer are the real ones.  Only the terminal host is a
stand-in: it speaks hc's protocol, can stay silent, and every "program" in it is
a real idle process, because the daemon checks the process of a terminal.
Nothing runs Claude, Pi or Codex; the host only records the command it was asked
to start.

- The real processes of a host are ``processes``: the stand-in host keeps its screens in ``programs``.
- A silent host closes each connection without an answer, like a core that hangs
  or is just being replaced.  ``host.silent = False`` lets it answer.
- The Agents are made with ``agent.create``, as a user's are.  Only that gives them
  the settings folder from which a restore builds the environment of Pi and Codex.
  A daemon answers it only with its runtime (inbox, harnesses, presence), so an
  earlier daemon over the same home makes them and ends before the case begins.
- A World whose set-up fails closes what it opened.
- Without a saved conversation a restore begins a new one.  Claude and Pi get the same id for
  it, Codex names it itself; so the conversation of a Codex Agent is saved from the start.
- ``World.reopen`` ends the daemon and builds a new one over the same home.  The
  terminal host stays as it is, as at a real daemon restart.
- ``WAIT_SECONDS`` is how long a case waits for an Agent before it says "never".
  It is the shorter one of the restore round's limit and 20 seconds.
- ``host_can_start = False`` makes a start of the host have no effect: its program
  is asked for and nothing ever answers.
- ``host_is_installed`` is an event: while it is clear, the installation of the host
  is under way.  ``host_install_error`` ends it with that error, and
  ``host_exit_code`` is what the start command of the host ends with.
  ``starts_before_serving`` counts host starts before the daemon serves.
- A message to a member that is not the entry of its cell is refused, so the member of a
  World is the entry.  Only that fact is a stand-in: the cell settles its entry at a time
  of its own.  ``entry_member`` names another one, and ``entry_is_known = False`` leaves
  it open.  The refusal and the way of the mail are the real ones.
- ``host.kills`` says what an asked end of a terminal does: "nothing" to the program, as
  most cases need no more (the default), "ends" it, or "refused" when hc answers with an error.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
import traceback
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Event, Timer
from types import SimpleNamespace
from uuid import uuid4

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.initialization.restore_round import RESTORE_ROUND_SECONDS
from mobe.core.app.composition.cell_delivery import headless
from mobe.core.app.composition.cells import cell_runtime
from mobe.core.app.composition.cells.wiring import _detach_cell_reconcile
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.app.lifecycle.primitives import require_resumable_session
from mobe.core.app.terminals import members
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.connector.prepare import has_saved_session
from mobe.core.app.terminals.supervisor.naming import member_terminal_labels, member_terminal_name
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.engine.transfer.archive.session_files import claude_session_target, claude_session_target_in_session_root
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, hc_core_socket_path, write_private_file_atomic
from tests.daemon.ipc.contracts.agent.inventory.restoring.test_missing_session import _write
from tests.daemon.terminals.fake_hc.server import FakeHcServer, _FakeError
from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _lock
from tests.support.members.model_binding import MODEL, Provider, bind_launch
from tests.support.runtime.environment import UNIT_USER_ID

RESTORE_SECONDS = 80
LATER_SECONDS = 15
SETTLE_SECONDS = 2
STARTING_SECONDS = 4
IDLE_MS = 400 * 24 * 60 * 60 * 1000
WAIT_SECONDS = min(RESTORE_ROUND_SECONDS, 20.0)


class Host(FakeHcServer):
    def __init__(self, endpoint: Path, programs: list[subprocess.Popen]) -> None:
        self.silent = False
        self.kills = "nothing"
        self.processes = programs
        super().__init__(endpoint)

    def _client_loop(self, stream) -> None:
        if self.silent:
            stream.close()
            return
        super()._client_loop(stream)

    def _spawn_program(self, params):
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])

    def _terminal_run(self, params):
        program = self._spawn_program(params)
        self.processes.append(program)
        self._next_pid = program.pid
        return super()._terminal_run(params)

    def _finish(self, address, exit_code, signal, reason):
        if reason == "killed" and self.kills == "refused":
            raise _FakeError("internal", "the program could not be ended")
        if reason == "killed" and self.kills == "ends":
            pid = self._require_terminal(address).pid
            for program in self.processes:
                if program.pid == pid:
                    program.kill()
                    program.wait()
        super()._finish(address, exit_code, signal, reason)


_real_entry = headless.admitted_entry_member
_open_worlds: list[World] = []


def _entry_of_a_world(cell_id, snapshot):
    for world in _open_worlds:
        agent = world.app.agents.get("writer") if world.app is not None else None
        if agent is not None and agent.cell_id == cell_id:
            if not world.entry_is_known:
                return None
            return agent.uri if world.entry_member == agent.actor else world.entry_member
    return _real_entry(cell_id, snapshot)


class World:
    def __init__(
        self, home: Path, member: str = "editor", harness: str = "claude", others: tuple[str, ...] = (),
        *, host_type: type[Host] | None = None, save_models: bool = False,
    ) -> None:
        self.home = home
        self.host_type = Host if host_type is None else host_type
        self.save_models = save_models
        self.member = member
        self.harness = harness
        self.session = str(uuid4())
        self.conversation: Path | None = None
        self.programs: list[subprocess.Popen] = []
        self.hosts: list[Host] = []
        self.host_starts = 0
        self.host_can_start = True
        self.host_is_installed = Event()
        self.host_is_installed.set()
        self.host_install_error: Exception | None = None
        self.host_exit_code: int | None = None
        self.starts_before_serving = 0
        self.known_launches: set[str] = set()
        self.terminal: str | None = None
        self.seconds: float | str | None = None
        self.events: list[tuple[str, dict]] = []
        self.answers: list[dict] = []
        self.timers: list[Timer] = []
        self.endpoint = hc_core_socket_path(home)
        self.app: DaemonApplication | None = None
        self.entry_member = member
        self.entry_is_known = True
        _open_worlds.append(self)
        headless.admitted_entry_member = _entry_of_a_world
        try:
            self._create_agents(("writer", *others))
            self._declare_writer()
        except BaseException:
            self.close()
            raise

    def _create_agents(self, names: tuple[str, ...]) -> None:
        self.app = self._daemon()
        self.app._start_runtime()
        for name in names:
            self.app.handle("agent.create", {"name": name})
        self.reopen()

    def _declare_writer(self) -> None:
        self.agent = self.app.agents.require("writer")
        command, args, work = self._program()
        self.row = HarnessLaunchSpec(
            self.harness, "writer", False, member=self.member, session_ref=self.session, cwd=str(work),
            command=(str(command),), args=args,
        )
        if self.save_models:
            self.row = self.with_model(self.row)
        self.app.desired_state.upsert_harness(self.row)
        self.address = self.app._canonical_harness_uri("writer", self.row)
        if self.harness == "codex":
            self.save_the_conversation()

    def add_agent(self, name: str, *, background: bool = False) -> str:
        """A row for one of ``others``, with the same program or as a Jev worker; returns the id of its status row."""
        self.app.agents.require(name)
        row = HarnessLaunchSpec("jev", name) if background else replace(
            self.row, name=name, member=name, session_ref=str(uuid4()))
        if self.save_models and not background:
            row = self.with_model(row)
        self.app.desired_state.upsert_harness(row)
        return f"{row.harness}:{name}"

    def with_model(self, row, model=MODEL):
        return bind_launch(self.app, row, model)

    def running_rows(self) -> set[str]:
        return {row["id"] for row in self.app._harnesses.status() if row["running"]}

    def _program(self) -> tuple[Path, tuple[str, ...], Path]:
        """The program file, its arguments and its folder; Pi asks for a git folder."""
        work = self.home / "work"
        work.mkdir()
        args: tuple[str, ...] = ()
        if self.harness == "pi":
            subprocess.run(["git", "init", "-q", str(work)], check=True)
            args = ("--approve", "--offline")
        return self.add_program(self.harness), args, work

    def add_program(self, harness: str) -> Path:
        """A program file that is never run; Pi asks for a package beside it."""
        folder = self.home / "program"
        folder.mkdir(exist_ok=True)
        if harness == "pi":
            (folder / "package.json").write_text('{"name":"@earendil-works/pi-coding-agent"}')
        command = folder / harness
        command.write_text("#!/bin/sh\nexit 1\n")
        command.chmod(0o755)
        return command

    def _daemon(self) -> DaemonApplication:
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            listen = f"tcp/127.0.0.1:{reservation.getsockname()[1]}"
        app = DaemonApplication(
            state_dir=self.home / "state", socket_path=self.home / "state" / "daemon.sock", node_id="node-1",
            owner="owner", user_id=UNIT_USER_ID, mobe_home=self.home, zenoh_listen=(listen,), zenoh_connect=(),
            **daemon_dependencies(),
        )
        app.network_isolated = True
        write_log = app._log
        self.events = events = []

        def log(level, component, event, **fields):
            events.append((event, fields))
            write_log(level, component, event, **fields)

        app._log = log
        app._member_terminal_supervisor = PrivateCoreSupervisor(
            self.home, lock=_lock(), acquirer=self._installed_host, launcher=lambda *_: self._launch_host(),
            active_launch_rows_source=lambda: members._active_members(app),
            preserved_terminals_source=lambda: members._preserved_unknown_terminals(app),
        )
        return app

    @property
    def host(self) -> Host | None:
        return self.hosts[-1] if self.hosts else None

    def _installed_host(self) -> Path:
        self.host_is_installed.wait(RESTORE_SECONDS)
        if self.host_install_error is not None:
            raise self.host_install_error
        return self.home / "hc"

    def _launch_host(self) -> SimpleNamespace:
        self.host_starts += 1
        self.starts_before_serving += not self.app._restore_done.is_set()
        if self.host_can_start and self.host_exit_code is None:
            self.start_host()
        return SimpleNamespace(poll=lambda: self.host_exit_code)

    def start_host(self) -> None:
        if self.host is None or not self.host.socket_alive:
            self.endpoint.unlink(missing_ok=True)
            self.hosts.append(self.host_type(self.endpoint, self.programs))

    def _end_host(self) -> None:
        if self.host is not None:
            self.host.close()
            self.endpoint.unlink(missing_ok=True)

    def leave_only_the_socket_file(self) -> None:
        """The host is gone without its clean-up, as after a power cut."""
        if self.host.socket_alive:
            self.host.close()
        assert self.endpoint.exists()
        self.host_starts = 0

    def put_host_in_state(self, state: str) -> None:
        """``absent``: none runs.  ``starting``: it answers after some seconds.  ``empty``: it has no terminal."""
        self._end_host()
        self.host_starts = 0
        if state == "absent":
            return
        self.start_host()
        if state == "starting":
            self.silence_host_until_after_the_restart()

    def silence_host_until_after_the_restart(self) -> None:
        """The host answers again some seconds after the next restart of the daemon."""
        self.host.silent = True
        timer = Timer(STARTING_SECONDS, setattr, (self.host, "silent", False))
        timer.daemon = True
        self.timers.append(timer)

    def run_program_before_the_restart(self) -> None:
        """Put the running program into the host, as the daemon before this one left it; not for Codex."""
        launch = uuid4().hex
        directory = self.app.state_dir / f"{self.harness}-member-{launch}"
        write_private_file_atomic(directory / "session-ref", self.session.encode(), exclusive=True)
        write_private_file_atomic(directory / "member-report.sha256", bytes(32), exclusive=True)
        identity = self.agent.agent_id, self.member, "tui"
        labels = {**member_terminal_labels(*identity, "digest"), "mobe.launch_id": launch}
        self.known_launches.add(launch)
        self.terminal = HcClient(self.endpoint).terminal_run(
            [self.harness], labels=labels, name=member_terminal_name(*identity)).address

    def save_the_conversation(self) -> None:
        """The file a program writes in its first turn, where the daemon looks for it before it resumes one."""
        spec = next(
            row for row in self.app.desired_state.load().harnesses
            if (row.name, row.harness, row.member or row.name) == ("writer", self.harness, self.member)
        )
        assert spec.cwd is not None
        cwd = str(Path(spec.cwd).resolve())
        context = None
        agent_home = None
        if spec.model_binding is None:
            context = self.app._agent_session_domains.agent.prepare_runtime_context(
                spec.name, spec.harness, spec.cwd, None, legacy_reporter=self.app._report_legacy_agent_home)
            root = context.roots.session_root
            claude_file = claude_session_target_in_session_root(root, spec.cwd, self.session)
        else:
            agent_home = self.app._agent_registry.home_receipt(spec.name).path
            binding_root = binding_directory(spec, agent_home)
            root = binding_root / "sessions"
            claude_file = claude_session_target(binding_root / "claude", spec.cwd, self.session)
        file, text = {
            "claude": (claude_file, {}),
            "codex": (root / f"rollout-1-{self.session}.jsonl", {
                "type": "session_meta", "payload": {"id": self.session, "cwd": cwd, "source": "cli"}}),
            "pi": (root / f"1_{self.session}.jsonl", {
                "type": "session", "version": 3, "id": self.session, "cwd": cwd}),
        }[spec.harness]
        _write(file, json.dumps(text) + "\n")
        if agent_home is None:
            assert require_resumable_session(
                harness=spec.harness, name=spec.name, cwd=cwd, session_ref=self.session,
                home=self.home, runtime_context=context,
            ) == file
        else:
            assert has_saved_session(
                self.app, spec, self.session, context=None,
                environment={"HOME": str(self.home), "MOBE_AGENT_DIR": str(agent_home)}, cwd=cwd,
            ), file
        self.conversation = file

    def lose_the_conversation(self) -> None:
        """The file of the saved conversation is gone; for Claude and Pi there is none unless the case saved it."""
        if self.conversation is not None:
            self.conversation.unlink()
            self.conversation = None

    def run_another_member(self, member: str) -> None:
        """Another member of the Agent has this conversation open in its live terminal."""
        self.app.desired_state.upsert_harness(replace(self.row, member=member))
        identity = self.agent.agent_id, member, "tui"
        labels = {**member_terminal_labels(*identity, "digest"), "mobe.launch_id": uuid4().hex}
        HcClient(self.endpoint).terminal_run([self.harness], labels=labels, name=member_terminal_name(*identity))

    def end_program(self) -> None:
        """The program of the member ends by itself."""
        live = [row for row in HcClient(self.endpoint).terminal_list(all=True) if row.state == "live"]
        assert len(live) == 1, live
        self.host.finish_terminal(live[0].address)
        self.programs[-1].kill()

    def end_programs(self, record: str = "ended") -> None:
        """Every program ends.  hc saw it end, or *record* is "lost"."""
        live = [row for row in HcClient(self.endpoint).terminal_list(all=True) if row.state == "live"]
        assert live, "nothing runs in the host"
        for row in live:
            (self.host.lose_holder if record == "lost" else self.host.finish_terminal)(row.address)
        for program in self.programs:
            program.kill()

    def records(self) -> list[str]:
        """The state of every terminal the host still knows of this member."""
        return [row.state for row in HcClient(self.endpoint).terminal_list(all=True)
                if row.labels.get("mobe.member") == self.member]

    def restart_daemon(self, *, watch: bool = False) -> None:
        """Start the runtime over the stored rows and let the restore round end.

        With *watch* it first notes after how many seconds the Agent ran.
        """
        begun = self.begin_restart()
        if watch:
            ran = self.wait(self.running, WAIT_SECONDS)
            self.seconds = round(time.monotonic() - begun, 1) if ran else "never"
        self.end_restart()

    def begin_restart(self) -> float:
        """Start the runtime, unless the case did, and the restore round, and return at once."""
        if self.app._inbox is None:
            self.app._start_runtime()
        for timer in self.timers:
            if not timer.is_alive() and not timer.finished.is_set():
                timer.start()
        begun = time.monotonic()
        self.app._start_restore_thread(self.app._startup_step)
        return begun

    def end_restart(self, seconds: float = RESTORE_SECONDS) -> None:
        self.app._restore_thread.join(seconds)
        assert not self.app._restore_thread.is_alive(), self.events[-20:]
        assert self.app._restore_error is None and self.app._restore_done.is_set()

    @contextmanager
    def stop_while_a_terminal_waits(self, *, closed: bool = False):
        """What the case starts gets past every earlier check and waits for the host; then the daemon begins to stop.

        With *closed* the stop has already closed the supervisor when the start goes on.
        """
        supervisor = self.app._member_terminal_supervisor
        with supervisor._lifecycle_lock:
            yield
            assert self.wait(lambda: supervisor._pending_launches == 1), self.measure("no terminal waits for the host")
            self.app.stop_event.set()
            if closed:
                supervisor.close_for_daemon_shutdown()
        self.wait_until_the_start_is_settled()

    def wait_until_the_start_is_settled(self) -> None:
        """The start has returned, so its clean-up is over, and the runtime has saved what became of a restore.

        A start that timed out is settled before it returns; the runtime keeps its thread in ``_start_threads`` until then.
        """
        runtime = self.app._harnesses.actor
        assert self.wait(lambda: not runtime._start_threads and not runtime._restore_batches), \
            self.measure("the start is not settled")

    def prepared_folders(self) -> list[Path]:
        """What a start put on the disk for its program."""
        state = self.app.state_dir
        return [*state.glob("*-member-*"), *state.glob("hc/codex/*/*/*")]

    def reopen(self) -> None:
        """End this daemon and build the next one; the terminal host is left alone."""
        self.known_launches.update(self._launches())
        self.app._close()
        self.app._close_home_lease()
        self.app = self._reopened_daemon()

    def _reopened_daemon(self) -> DaemonApplication:
        app = self._daemon()
        if self.save_models:
            app.model_provider = Provider()
            assert cell_runtime(app) is not None
            _detach_cell_reconcile(app)
        return app

    def send(self, text: str, *, to: str | None = None) -> dict:
        """A message of the user to the member, or to address *to*, on the path a client uses; a refused one ends the case."""
        answer = self._answer("message.send", {
            "from": "user:owner", "to": [to or self.address], "message": text, "summary": text, "idempotencyKey": uuid4().hex,
        })
        assert answer["ok"], self.measure(f"the message {text!r} was refused", answer=answer)
        return answer

    def start_by_hand(self, **more) -> dict:
        """What ``mobe agent start <program> --name writer --member <member>`` asks the daemon."""
        return self._answer("agent.start", {
            "name": "writer", "harness": self.harness, "member": self.member, **more})

    def leave_the_agent_idle(self) -> None:
        """Now is so late that the daemon would leave the Agent alone after a restart."""
        later = time.time_ns() // 1_000_000 + IDLE_MS
        self.app._restore_now_ms = lambda: later

    def _answer(self, method: str, params: dict) -> dict:
        try:
            answer = self.app.handle(method, params, _trusted_message_origin="ipc")
        except DaemonRequestError as error:
            answer = {"ok": False, "code": error.code, "error": str(error), "cause": repr(error.__cause__)}
        self.answers.append({"method": method, "answer": answer})
        return answer

    def tries(self) -> dict:
        """The refused restores, the tries under way, and where a try stands."""
        frames = sys._current_frames()
        return {
            "refused": sorted(self.app.__dict__.get("_not_restored", {})),
            "underWay": dict(self.app.__dict__.get("_restoring_on_message", {})),
            "standing": [traceback.format_stack(frames[thread.ident])[-6:] for thread in threading.enumerate()
                         if thread.name == "mobe-restore-on-message" and thread.ident in frames],
        }

    def published(self) -> bool:
        return self.address in self.app._routes.registered()

    def status(self) -> dict | None:
        key = f"{self.harness}:{self.member}"
        return next((row for row in self.app._harnesses.status() if row["id"] == key), None)

    def running(self) -> bool:
        return bool((self.status() or {}).get("running"))

    def stored(self) -> str | None:
        return next((row.status for row in self.app.desired_state.load().harnesses
                     if (row.name, row.member) == ("writer", self.member)), None)

    def _launches(self) -> dict[str, str]:
        """The command of each launch the host was asked for."""
        launches: dict[str, str] = {}
        for host in self.hosts:
            for frame in tuple(host.frames):
                if frame["method"] != "terminal.run" or frame["params"]["labels"].get("mobe.member") != self.member:
                    continue
                launch = frame["params"]["labels"]["mobe.launch_id"]
                launches[launch] = "\n".join((launches.get(launch, ""), *frame["params"]["argv"]))
        return launches

    def starts(self) -> list[str]:
        return [argv for launch, argv in self._launches().items() if launch not in self.known_launches]

    def wait(self, condition, seconds: float = LATER_SECONDS) -> bool:
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.05)
        return condition()

    def measure(self, moment: str, **more) -> dict:
        names = {"writer", self.agent.uri}
        seen = {
            "moment": moment, "harness": self.harness, "member": self.member,
            "secondsUntilRunning": self.seconds, "waitLimit": WAIT_SECONDS,
            "published": self.published(), "running": self.running(), "stored": self.stored(),
            "starts": len(self.starts()), "hostStarts": self.host_starts, "status": self.status(),
            "address": self.address, "answers": self.answers, "tries": self.tries(),
            "agentList": [row for row in self.app.handle("agent.list", {})["agents"]
                          if names & {row.get("actor"), row.get("name"), row.get("uri")}],
            "log": [event for event in self.events
                    if event[0].startswith(("harness.", "member.", "cell.reconcile", "daemon.restore"))],
            **more,
        }
        print("MEASURED", json.dumps(seen, default=str))
        return seen

    def _forget_the_entry(self) -> None:
        if self in _open_worlds:
            _open_worlds.remove(self)
        if not _open_worlds:
            headless.admitted_entry_member = _real_entry

    def close(self) -> None:
        with ExitStack() as stack:
            stack.callback(self._forget_the_entry)
            for program in self.programs:
                stack.callback(program.wait)
                stack.callback(program.kill)
            for host in self.hosts:
                stack.callback(host.close)
            for timer in self.timers:
                stack.callback(timer.cancel)
            if self.app is not None:
                stack.callback(self.app._close_home_lease)
                stack.callback(self.app._close)
            stack.callback(self.host_is_installed.set)
