"""A Codex that the version before the update left in its two terminals (#2473).

It ran as ``app-server`` and ``tui`` with one launch id and kept its files in
``hc/codex/<agent>/<member>/<launch>``.  No code reads them any more, so the first
daemon after the update ends such a program, whatever the stored row says, and no new
Codex starts for that member before the old one is surely gone.

The daemon and the idle child processes are real. The fake hc lets tests change terminal
records, drop a core listener or lose a stop reply while the children keep running. The
legacy children carry the old command-line endpoint, and the fake hc samples the old
children just before spawning a replacement. No model or real harness is started.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from importlib.util import find_spec
from uuid import uuid4

import pytest

from mobe.cli.output.status import render_agent_list
from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.supervisor.naming import member_terminal_labels, member_terminal_name
from mobe.kernel import write_private_file_atomic
from tests.daemon.restore.test_old_member_relay import _assert_running_member_survives_list_failure
from tests.daemon.routing.presence.restart_world import SETTLE_SECONDS, Host, World
from tests.daemon.terminals.fake_hc.server import _FakeError

BOTH = ("app-server", "tui")
OLD_CODEX = "mobe.core.app.terminals.old_codex"
STOP_REFUSAL = (
    "The program from before the update could not be confirmed as ended, so no new one was started. "
    "The messages are kept. Try again; if that does not help, restart the computer."
)
MACOS_PS_COMMAND = rb"sh -c sleep 20; : sh unix:///tmp/M-eM-<\240M-dM-8M^I/a b/app.sock"
LINUX_PS_COMMAND = b"sh -c sleep 20; : sh unix:///tmp/??????/a b/app.sock"
POSIX_PS = pytest.mark.skipif(os.name != "posix", reason="exercises the POSIX ps output")


class LegacyHost(Host):
    def __init__(self, endpoint, programs):
        self.on_kill = None
        super().__init__(endpoint, programs)
        self._core = {**self._core, "id": uuid4().hex}

    def _spawn_program(self, params):
        argv = params["argv"]
        if "--listen" in argv or "--remote" in argv:
            return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", *argv])
        return super()._spawn_program(params)

    def _finish(self, address, exit_code, signal, reason):
        if reason == "killed" and self.on_kill is not None:
            self.on_kill(address)
        super()._finish(address, exit_code, signal, reason)

    def reuse_terminal_pid(self, address, pid):
        """Give the fake terminal the numeric PID now belonging to another real child."""
        with self._lock:
            self._require_terminal(address).pid = pid


@pytest.fixture
def world(tmp_path_factory, monkeypatch, request):
    if find_spec(OLD_CODEX) is not None:
        monkeypatch.setattr(f"{OLD_CODEX}.GONE_SECONDS", 0.5)
    prefix = getattr(request, "param", "hc")
    built = World(tmp_path_factory.mktemp(prefix), harness="codex", host_type=LegacyHost, save_models=True)
    try:
        credential = built.home / "agents" / built.agent.actor / "secrets" / "native" / "codex" / "auth.json"
        write_private_file_atomic(credential, b'{"OPENAI_API_KEY":"test-only"}', exclusive=True)
        find = shutil.which
        monkeypatch.setattr(shutil, "which", lambda name, *more, **options: (
            built.row.command[0] if name == "codex" else find(name, *more, **options)))
        built.start_host()
        built.host.kills = "ends"
        yield built
    finally:
        built.close()


def _launch_folder(world: World, launch: str, *, agent_id: str | None = None, member: str | None = None):
    return world.app.state_dir / "hc" / "codex" / (agent_id or world.agent.agent_id) / (member or world.member) / launch


def _saved(world: World, launch: str, *, member: str | None = None) -> None:
    folder = _launch_folder(world, launch, member=member)
    write_private_file_atomic(folder / "session-ref", world.session.encode(), exclusive=True)


def _run(
    world: World, role: str, launch: str, *, agent_id: str | None = None, member: str | None = None,
    legacy: bool = True,
):
    """The real idle process of a fake terminal, with the old launch endpoint when applicable."""
    identity = agent_id or world.agent.agent_id, member or world.member, role
    endpoint = f"unix://{_launch_folder(world, launch, agent_id=agent_id, member=member) / 'app.sock'}"
    argv = ["codex"]
    if legacy:
        argv += ["--no-daemon", "app-server", "--listen", endpoint] if role == "app-server" else ["--remote", endpoint]
    world.known_launches.add(launch)
    HcClient(world.endpoint).terminal_run(
        argv, labels={**member_terminal_labels(*identity, "digest"), "mobe.launch_id": launch},
        name=member_terminal_name(*identity))
    return world.programs[-1]


def _old_codex(world: World, roles=BOTH):
    launch = uuid4().hex
    _saved(world, launch)
    return [_run(world, role, launch) for role in roles]


def _attach_by_hand(world: World, socket):
    host = world.host
    assert host is not None
    argv = ["codex", "--remote", f"unix://{socket}"]
    program = host._spawn_program({"argv": argv})
    world.programs.append(program)
    return program


def _wrap_ps(world: World, monkeypatch, *, extra_line: bytes = b"", mask_pid: int | None = None):
    real_ps = shutil.which("ps", path="/bin:/usr/bin")
    assert real_ps is not None
    wrapper = world.home / "program" / "ps"
    called = wrapper.with_suffix(".called")
    code = f"""import subprocess
import sys
from pathlib import Path

real_ps, *args = sys.argv[1:]
listing = subprocess.run([real_ps, *args], stdout=subprocess.PIPE, check=False)
output = listing.stdout
options = ' '.join(args)
if listing.returncode == 0 and 'uid=' in options and 'pid=' in options:
    Path({str(called)!r}).touch()
    masked_pid = {str(mask_pid).encode() if mask_pid is not None else None!r}
    if masked_pid is not None:
        rows = output.splitlines(keepends=True)
        for index, row in enumerate(rows):
            if row.split(None, 2)[1:2] == [masked_pid]:
                for spelling in ('张三'.encode(), {MACOS_PS_COMMAND.split(b'/tmp/')[1].split(b'/')[0]!r}):
                    row = row.replace(spelling, b'??????')
                rows[index] = row
                if b'/??????' in row:
                    Path({str(called.with_suffix('.masked'))!r}).touch()
        output = b''.join(rows)
    if {extra_line!r}:
        output += b'\\n' + {extra_line!r} + b'\\n'
sys.stdout.buffer.write(output)
sys.exit(listing.returncode)
"""
    wrapper.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -c {shlex.quote(code)} {shlex.quote(real_ps)} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", str(wrapper.parent), prepend=os.pathsep)
    return called


def _store_status(world: World, status: str) -> None:
    world.app._close()
    world.app._close_home_lease()
    with closing(sqlite3.connect(world.home / "state" / "lifecycle-operations.sqlite3")) as db, db:
        assert db.execute("UPDATE harnesses SET status=? WHERE name='writer'", (status,)).rowcount == 1
    world.app = world._reopened_daemon()
    assert world.stored() == status


def _alive(programs) -> list[bool]:
    return [program.poll() is None for program in programs]


def _listed(world: World) -> dict:
    return next(row for row in world.app.handle("agent.list", {})["agents"] if row["actor"] == "writer")


def _result(world: World):
    """What the list says of the member, or None."""
    found = [item["result"] for item in _listed(world).get("oldPrograms", ()) if item["member"] == world.member]
    return found[0] if found else None


def _records(world: World):
    return HcClient(world.endpoint).terminal_list(all=True)


def _asked(world: World) -> list[str]:
    return [frame["method"] for frame in tuple(world.host.frames)
            if frame["method"] in ("terminal.kill", "terminal.run")]


@pytest.mark.parametrize("roles", [BOTH, ("app-server",), ("tui",)])
def test_the_old_codex_ends_before_a_new_one_starts(world, roles, monkeypatch) -> None:
    old = _old_codex(world, roles)
    files = {path: path.read_bytes() for path in (world.app.state_dir / "hc" / "codex").rglob("session-ref")}
    alive_at_spawn = []
    spawn = LegacyHost._spawn_program

    def measure_spawn(host, params):
        alive_at_spawn.append(_alive(old))
        return spawn(host, params)

    monkeypatch.setattr(LegacyHost, "_spawn_program", measure_spawn)
    world.restart_daemon()
    seen = world.measure("after the restart", alive=_alive(old), alive_at_spawn=alive_at_spawn)
    assert world.running() and len(world.starts()) == 1, seen
    assert alive_at_spawn == [[False] * len(roles)] and _alive(old) == [False] * len(roles), seen
    assert _result(world) == "ended", seen
    assert "restoreStatus" not in _listed(world), seen
    assert {path: path.read_bytes() for path in files} == files


def test_manual_start_preserves_the_replacement_when_hc_cannot_list_terminals(world, monkeypatch):
    old = _old_codex(world)
    world.restart_daemon()
    assert world.wait(world.running), world.measure("Codex did not come back after the update")
    assert _alive(old) == [False, False] and _result(world) == "ended"
    replacement, = (row for row in _records(world) if row.state == "live")
    program = world.host.programs[replacement.address]
    program.look = "codex"
    program.draws_cursor = False
    _assert_running_member_survives_list_failure(world, replacement, monkeypatch)


@pytest.mark.parametrize("status", ["failed", "stopped"])
def test_it_ends_whatever_the_stored_row_says(world, status) -> None:
    _store_status(world, status)
    old = _old_codex(world)
    world.restart_daemon()
    seen = world.measure("after the restart", alive=_alive(old))
    assert _alive(old) == [False, False], seen
    assert (world.starts(), world.stored()) == ([], status), seen
    assert _result(world) == "ended", seen


@POSIX_PS
@pytest.mark.skipif(os.name == "posix" and os.geteuid() == 0, reason="root can list a directory with mode 000")
def test_an_unreadable_legacy_directory_only_blocks_its_own_member(world, monkeypatch) -> None:
    from mobe.core.app.terminals import old_codex

    app = world.app
    assert app is not None
    reader = "reader"
    app.desired_state.upsert_harness(world.with_model(replace(world.row, member=reader, session_ref=None)))
    blocked_launch, readable_launch = uuid4().hex, uuid4().hex
    _saved(world, blocked_launch)
    _saved(world, readable_launch, member=reader)
    blocked = _launch_folder(world, blocked_launch).parent
    assert blocked < _launch_folder(world, readable_launch, member=reader).parent
    programs = [_run(world, "tui", blocked_launch), _run(world, "tui", readable_launch, member=reader)]
    assert _alive(programs) == [True, True]
    alive_after_sweep = []
    sweep = old_codex.end_all

    def observe_sweep(app):
        world.send("Keep this message for editor")
        try:
            sweep(app)
        finally:
            alive_after_sweep.extend(_alive(programs))

    monkeypatch.setattr(old_codex, "end_all", observe_sweep)
    mode = stat.S_IMODE(blocked.stat().st_mode)
    try:
        blocked.chmod(0o000)
        with pytest.raises(PermissionError):
            list(blocked.iterdir())
        world.restart_daemon()
        running = world.running_rows()
        seen = world.measure("after a member's directory could not be read", alive_after_sweep=alive_after_sweep,
                             running_rows=sorted(running))
        assert alive_after_sweep == [True, False], seen
        assert running == {f"codex:{reader}"}, seen
        assert _alive(programs) == [True, False] and world.starts() == [] and _result(world) == "not-ended", seen
        assert app._inbox.has_pending_work(world.address), seen
    finally:
        blocked.chmod(mode)


def test_each_terminal_counts_by_its_own_launch(world) -> None:
    old = [*_old_codex(world, ("app-server",)), *_old_codex(world, ("tui",))]
    world.restart_daemon(watch=True)
    seen = world.measure("after the restart", alive=_alive(old))
    assert _alive(old) == [False, False] and world.running() and len(world.starts()) == 1, seen


def test_a_terminal_without_its_saved_folder_or_of_another_agent_is_left_alone(world) -> None:
    _store_status(world, "stopped")
    launch, saved = uuid4().hex, uuid4().hex
    _saved(world, saved)
    others = [_run(world, "tui", launch), _run(world, "tui", saved, agent_id="a.another")]
    world.restart_daemon()
    seen = world.measure("after the restart", alive=_alive(others))
    assert _alive(others) == [True, True] and "terminal.kill" not in _asked(world), seen
    assert _result(world) is None, seen


def test_a_file_named_after_a_launch_does_not_make_the_program_legacy(world) -> None:
    _store_status(world, "stopped")
    launch = uuid4().hex
    write_private_file_atomic(_launch_folder(world, launch), b"not a launch folder", exclusive=True)
    program = _run(world, "tui", launch, legacy=False)
    world.restart_daemon()
    seen = world.measure("the launch ID matches a regular file", alive=_alive([program]))
    assert _alive([program]) == [True] and world.starts() == [], seen


def test_a_codex_of_this_version_is_taken_over(world) -> None:
    world.restart_daemon(watch=True)
    assert world.running(), world.measure("before the case")
    program = world.programs[-1]
    _saved(world, uuid4().hex)
    world.reopen()
    world.restart_daemon(watch=True)
    seen = world.measure("after the restart", alive=_alive([program]))
    assert _alive([program]) == [True] and world.running() and world.starts() == [], seen
    assert _result(world) is None, seen


def test_the_host_is_not_started_for_this(world) -> None:
    _store_status(world, "stopped")
    _saved(world, uuid4().hex)
    world.put_host_in_state("absent")
    world.restart_daemon()
    seen = world.measure("after the restart")
    assert world.host_starts == 0 and _result(world) is None, seen


@pytest.mark.parametrize("again", ["by hand", "message", "next daemon"])
@pytest.mark.parametrize("status", ["running", "stopped"])
def test_nothing_starts_while_the_old_codex_cannot_be_ended(world, status, again) -> None:
    if status != "running":
        _store_status(world, status)
    old = _old_codex(world)
    world.host.kills = "refused"
    world.restart_daemon()
    seen = world.measure("while hc refuses", alive=_alive(old))
    assert _alive(old) == [True, True] and world.starts() == [], seen
    assert (world.stored(), _result(world)) == (status, "not-ended"), seen
    if status == "running":
        assert "mobe agent start codex" in _listed(world)["startupFailure"]["message"], seen
        world.send("still here?")
        assert not world.wait(lambda: bool(world.starts()), SETTLE_SECONDS), world.measure("after a message")
        assert world.app._inbox.has_pending_work(world.address)
    else:
        assert world.starts() == []
    refused = world.start_by_hand()
    assert not refused["ok"] and refused["error"] == STOP_REFUSAL, refused
    assert world.starts() == [] and _alive(old) == [True, True]

    world.host.kills = "ends"
    if again == "by hand":
        assert world.start_by_hand()["ok"], world.measure("the start by hand")
    elif again == "message":
        world.send("and now?")
    else:
        world.reopen()
        world.restart_daemon()
    started = 0 if (status, again) == ("stopped", "next daemon") else 1
    assert world.wait(lambda: _alive(old) == [False, False]), world.measure("after the next try")
    assert world.wait(lambda: len(world.starts()) == started and world.running() == bool(started)), \
        world.measure("after the next try")
    assert _result(world) == "ended"


def test_a_program_that_outlives_its_terminal_still_counts(world) -> None:
    old = _old_codex(world)
    world.host.kills = "nothing"
    world.restart_daemon()
    seen = world.measure("the terminals are gone, the programs are not", alive=_alive(old))
    assert (world.records(), _alive(old), world.starts()) == ([], [True, True], []), seen
    assert _result(world) == "not-ended", seen
    assert not world.start_by_hand()["ok"] and world.starts() == [], world.measure("the start by hand")
    world.reopen()
    world.restart_daemon()
    seen = world.measure("a fresh daemon can no longer see either terminal", alive=_alive(old))
    assert (world.starts(), _result(world), _alive(old)) == ([], "not-ended", [True, True]), seen
    for program in old:
        program.kill()
        program.wait()
    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("after the programs ended")
    assert len(world.starts()) == 1 and _result(world) == "ended"


@pytest.mark.parametrize("role", BOTH)
def test_no_core_or_holder_does_not_prove_the_old_program_ended(world, role) -> None:
    _store_status(world, "stopped")
    old = _old_codex(world, (role,))
    world.put_host_in_state("absent")
    assert _alive(old) == [True]
    world.restart_daemon()
    answer = world.start_by_hand()
    seen = world.measure("the terminal host is gone but its former child is alive", answer=answer, alive=_alive(old))
    assert not answer["ok"] and answer["error"] == STOP_REFUSAL, seen
    assert (world.starts(), _result(world), _alive(old)) == ([], "not-ended", [True]), seen
    old[0].kill()
    old[0].wait()
    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("after the old child exited")
    assert len(world.starts()) == 1


@pytest.mark.parametrize("difference", ["other-home", "suffix", "other-member"])
def test_only_the_exact_legacy_endpoint_counts(world, difference) -> None:
    launch = uuid4().hex
    _saved(world, launch)
    old = _run(world, "tui", launch)
    folder = _launch_folder(world, launch)
    similar_socket = {
        "other-home": world.home / "another-home" / folder.relative_to(world.home) / "app.sock",
        "suffix": folder / "app.sock2",
        "other-member": folder.parent.parent / "another-member" / launch / "app.sock",
    }[difference]
    other = _attach_by_hand(world, similar_socket)

    world.restart_daemon()

    seen = world.measure(difference, alive=_alive([old, other]))
    assert _alive([old, other]) == [False, True], seen
    assert world.running() and len(world.starts()) == 1 and _result(world) == "ended", seen


@pytest.mark.skipif(os.name != "posix", reason="injects a POSIX ps command on PATH")
@pytest.mark.parametrize("fault", ["failure", "timeout"])
def test_unavailable_process_list_keeps_the_old_program_and_allows_a_retry(world, monkeypatch, fault) -> None:
    _store_status(world, "stopped")
    old = _old_codex(world, ("tui",))
    fake_ps = world.home / "program" / "ps"
    command = "exit 42" if fault == "failure" else "exec /bin/sleep 120"
    fake_ps.write_text(f'#!/bin/sh\n: > "$0.called"\n{command}\n')
    fake_ps.chmod(0o755)
    with monkeypatch.context() as process_list:
        process_list.setenv("PATH", str(fake_ps.parent), prepend=os.pathsep)
        world.restart_daemon()
        answer = world.start_by_hand()
        seen = world.measure(f"ps {fault}", answer=answer, alive=_alive(old))
        assert not answer["ok"] and answer["error"] == STOP_REFUSAL, seen
        assert (world.starts(), _result(world), _alive(old)) == ([], "not-ended", [True]), seen
        assert fake_ps.with_suffix(".called").exists(), seen

    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("ps works again")
    assert len(world.starts()) == 1 and _alive(old) == [False]


def test_a_manual_attachment_to_the_legacy_endpoint_also_blocks_a_new_codex(world) -> None:
    _store_status(world, "stopped")
    launch = uuid4().hex
    _saved(world, launch)
    attached = _attach_by_hand(world, _launch_folder(world, launch) / "app.sock")
    assert not _records(world)
    world.restart_daemon()
    answer = world.start_by_hand()
    seen = world.measure("a user process is still attached", answer=answer, alive=_alive([attached]))
    assert not answer["ok"] and answer["error"] == STOP_REFUSAL, seen
    assert (world.starts(), _result(world), _alive([attached])) == ([], "not-ended", [True]), seen

    attached.kill()
    attached.wait()
    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("the user closed the attachment")
    assert len(world.starts()) == 1


@POSIX_PS
@pytest.mark.parametrize("old_present", [True, False], ids=["old-running", "old-absent"])
@pytest.mark.parametrize("row_kind", ["negative-uid", "non-utf8"])
def test_unrelated_ps_rows_do_not_hold_back_the_start(world, monkeypatch, old_present, row_kind) -> None:
    launch = uuid4().hex
    _saved(world, launch)
    old = [_run(world, "tui", launch)] if old_present else []
    extra_line = {
        "negative-uid": b"   -2 42 " + MACOS_PS_COMMAND,
        "non-utf8": f"{os.getuid()} 42 ".encode() + LINUX_PS_COMMAND + b" \xff",
    }[row_kind]
    called = _wrap_ps(world, monkeypatch, extra_line=extra_line)

    world.restart_daemon()

    seen = world.measure(row_kind, alive=_alive(old))
    assert called.exists(), seen
    assert _alive(old) == [False] * len(old) and world.running() and len(world.starts()) == 1, seen
    assert _result(world) == ("ended" if old_present else None), seen


@POSIX_PS
@pytest.mark.parametrize("world", ["张三"], indirect=True)
@pytest.mark.parametrize("masked", [False, True], ids=["complete-path", "masked-path"])
def test_legacy_endpoint_in_a_non_ascii_home(world, monkeypatch, masked) -> None:
    monkeypatch.setenv("LC_ALL", "C")
    old, = _old_codex(world, ("tui",))
    if masked:
        world.host.kills = "nothing"
    called = _wrap_ps(world, monkeypatch, mask_pid=old.pid if masked else None)

    world.restart_daemon()

    seen = world.measure("ps masked the path" if masked else "non-ASCII path", alive=_alive([old]))
    assert called.exists(), seen
    if masked:
        assert called.with_suffix(".masked").exists(), seen
        assert (_alive([old]), world.starts(), _result(world)) == ([True], [], "not-ended"), seen
    else:
        assert _alive([old]) == [False] and world.running() and len(world.starts()) == 1, seen
        assert _result(world) == "ended", seen


@POSIX_PS
def test_ps_row_without_a_pid_cannot_prove_the_old_program_is_gone(world, monkeypatch) -> None:
    _saved(world, uuid4().hex)
    called = _wrap_ps(world, monkeypatch, extra_line=f"{os.getuid()} no-pid".encode())

    world.restart_daemon()

    seen = world.measure("ps returned a row without a process number")
    assert called.exists(), seen
    assert world.starts() == [] and _result(world) == "not-ended", seen


def test_a_rejected_stop_cannot_report_ended_when_the_terminal_process_changed(world) -> None:
    _store_status(world, "stopped")
    old, = _old_codex(world, ("tui",))
    assert isinstance(old.args, list)
    argv = old.args[3:]
    replacement = []

    def replace_and_refuse(address):
        if not replacement:
            old.kill()
            old.wait()
            program = world.host._spawn_program({"argv": argv})
            world.programs.append(program)
            replacement.append(program)
            world.host.reuse_terminal_pid(address, program.pid)
        raise _FakeError("internal", "the current program could not be ended")

    world.host.on_kill = replace_and_refuse
    world.restart_daemon()
    seen = world.measure("the old terminal now has a different live process", alive=_alive(replacement))
    assert _alive([old]) == [False] and _alive(replacement) == [True], seen
    assert (world.starts(), _result(world)) == ([], "not-ended"), seen
    world.host.on_kill = None
    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("after retrying the stop")
    assert _alive(replacement) == [False] and len(world.starts()) == 1


def test_a_later_check_clears_the_stale_refusal_when_the_legacy_folder_is_gone(world) -> None:
    _store_status(world, "stopped")
    launch = uuid4().hex
    _saved(world, launch)
    program = _run(world, "tui", launch)
    world.host.kills = "nothing"
    world.restart_daemon()
    assert _result(world) == "not-ended" and _alive([program]) == [True]
    program.kill()
    program.wait()
    _launch_folder(world, launch).rename(world.home / "archived-launch")
    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("after the folder was archived")
    assert len(world.starts()) == 1 and _result(world) != "not-ended", world.measure("after the start")


def test_the_same_manual_start_survives_hc_stopping_after_the_last_old_terminal(world) -> None:
    world.app._start_runtime()
    old = _old_codex(world, ("tui",))
    world.app._member_terminal_supervisor.ensure_running()
    answer = world.start_by_hand()
    seen = world.measure("a single manual start after cleanup of the last terminal", alive=_alive(old), answer=answer)
    assert _alive(old) == [False], seen
    assert answer["ok"] and world.wait(world.running) and len(world.starts()) == 1, seen


def test_restore_decides_again_after_removing_an_old_terminal(world, monkeypatch) -> None:
    monkeypatch.setattr(f"{OLD_CODEX}._ALL_SECONDS", 0)
    pending = _run(world, "tui", uuid4().hex, legacy=False)
    address = _records(world)[0].address
    world.host.finish_terminal(address, reason="spawn_pending")
    pending.kill()
    pending.wait()
    old = _old_codex(world, ("tui",))
    world.host.on_kill = lambda _: HcClient(world.endpoint).terminal_rm(address)
    world.restart_daemon()
    seen = world.measure("the pending row and old terminal are gone in this round", alive=_alive(old))
    assert _alive(old) == [False], seen
    assert world.running() and len(world.starts()) == 1, seen


@pytest.mark.parametrize("start", ["daemon", "by hand", "message"])
def test_after_a_restart_of_the_computer_nothing_is_held_back(world, start) -> None:
    """The folder of the old launch is still there, and so is the socket file of an hc that is gone."""
    if start != "daemon":
        _store_status(world, "stopped")
    _saved(world, uuid4().hex)
    world.leave_only_the_socket_file()
    world.restart_daemon()
    if start == "by hand":
        assert world.start_by_hand()["ok"], world.measure("the start by hand")
    elif start == "message":
        world.send("hello")
    assert world.wait(world.running), world.measure("after the start")
    assert len(world.starts()) == 1 and _result(world) is None, world.measure("after the start")


def test_a_silent_hc_holds_the_start_back(world) -> None:
    _store_status(world, "stopped")
    old = _old_codex(world)
    world.host.silent = True
    world.restart_daemon()
    seen = world.measure("while hc is silent", alive=_alive(old))
    assert _result(world) == "not-ended" and _alive(old) == [True, True], seen
    refused = world.start_by_hand()
    assert refused["error"] == STOP_REFUSAL and world.starts() == [], refused
    world.host.silent = False
    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("hc answers again")
    assert _alive(old) == [False, False] and _result(world) == "ended"


def _record_unknown(world: World) -> None:
    for record in _records(world):
        world.host.finish_terminal(record.address, reason="spawn_pending")


@pytest.mark.parametrize("roles", [BOTH, ("app-server",)])
def test_an_unknown_state_never_counts_as_ended(world, roles) -> None:
    old = _old_codex(world, roles)
    _record_unknown(world)
    world.restart_daemon()
    seen = world.measure("hc does not know", alive=_alive(old))
    assert (world.starts(), world.stored(), _result(world)) == ([], "running", "not-ended"), seen
    assert all(_alive(old)) and "terminal.kill" not in _asked(world), seen


def test_a_lost_terminal_counts_until_its_program_is_gone(world) -> None:
    old = _old_codex(world)
    for record in _records(world):
        world.host.lose_holder(record.address)
    world.restart_daemon()
    seen = world.measure("the holders died", alive=_alive(old))
    assert (world.starts(), _result(world)) == ([], "not-ended") and _alive(old) == [True, True], seen
    for program in old:
        program.kill()
        program.wait()
    assert world.start_by_hand()["ok"] and world.wait(world.running), world.measure("after the programs ended")


@pytest.mark.parametrize("reason", ["server_stop", "stopped_by_restart"])
def test_a_confirmed_old_exit_leaves_the_program_now_using_its_reported_pid_alone(world, reason) -> None:
    """Model PID reuse in hc's stale record using two distinct real child processes."""
    old, = _old_codex(world, ("tui",))
    address = _records(world)[0].address
    HcClient(world.endpoint).terminal_run(["other-program"], labels={})
    other = world.programs[-1]
    old.kill()
    old.wait()
    assert old.pid != other.pid and _alive([old, other]) == [False, True]
    world.host.finish_terminal(address, reason=reason)
    world.host.reuse_terminal_pid(address, other.pid)
    world.restart_daemon()
    seen = world.measure("after restore with the stale PID in hc", alive=_alive([old, other]))
    assert world.running() and len(world.starts()) == 1 and _alive([old, other]) == [False, True], seen


def test_switching_core_generation_cannot_hide_an_old_child_or_kill_another_member(world) -> None:
    _store_status(world, "stopped")
    supervisor = world.app._member_terminal_supervisor
    old = _old_codex(world)
    other = _run(world, "tui", uuid4().hex, agent_id="a.another", legacy=False)
    core = world.host
    core.version, core.generation = "0.0.1", supervisor.lock.generation + 1

    def restart_core(*_):
        with core._lock:
            address, = (key for key, row in core._terminals.items() if row.pid == other.pid)
            row, screen = core._terminals[address], core.programs[address]
        world.put_host_in_state("empty")
        world.host.kills = "ends"
        with world.host._lock:
            world.host._terminals[address] = row
            world.host.programs[address] = screen
            world.host._next_address = core._next_address

    supervisor._restart_runner = restart_core
    world.restart_daemon()
    answer = world.start_by_hand()
    seen = world.measure("a generation change loses both old records", answer=answer, alive=_alive([*old, other]))
    assert _alive([*old, other]) == [True, True, True], seen
    assert not answer["ok"] and answer["error"] == STOP_REFUSAL and world.starts() == [], seen


def test_an_incompatible_core_reports_the_unconfirmed_old_codex_on_manual_start(world) -> None:
    _store_status(world, "stopped")
    old = _old_codex(world)
    version = world.app._member_terminal_supervisor.lock
    world.host.version, world.host.generation = version.version, version.generation + 1
    world.restart_daemon()
    answer = world.start_by_hand()
    seen = world.measure("the existing core only speaks another generation", answer=answer, alive=_alive(old))
    assert not answer["ok"] and answer["error"] == STOP_REFUSAL, seen
    assert (world.starts(), _result(world), _alive(old)) == ([], "not-ended", [True, True]), seen


def test_an_unexpected_error_of_the_pass_holds_nobody_back(world, monkeypatch) -> None:
    """The restore round goes on, and the start of the member ends its old Codex itself."""
    def broken(_app):
        raise ValueError("unexpected")

    monkeypatch.setattr("mobe.core.app.terminals.old_codex.end_all", broken)
    old = _old_codex(world)
    world.restart_daemon(watch=True)
    seen = world.measure("after the restart", alive=_alive(old))
    assert world.running() and _alive(old) == [False, False] and _result(world) == "ended", seen


def test_the_launch_itself_refuses_too(world) -> None:
    """For a start that did not come through the restore or the request."""
    old = _old_codex(world)
    world.host.kills = "refused"
    world.restart_daemon()
    with pytest.raises(RuntimeError) as refused:
        world.app._member_terminal_connector(world.row, object(), None, {})
    assert str(refused.value) == STOP_REFUSAL
    assert _alive(old) == [True, True] and world.starts() == []


@pytest.mark.parametrize(("result", "message"), [
    ("ended", "更新 mobe 时，旧版打开的程序已经结束；如果当时正在回答，那次没答完的回答丢了。消息都还在"),
    ("not-ended", "还不能确认旧版打开的程序已经结束，所以没有启动新的。消息都还在；"
                  "发消息给它、手动启动或重启 mobe 时会再试一次，一直不行就重启电脑"),
    ("unknown", "认不出这个程序是不是更新 mobe 之前打开的，所以没有动它。如果它收不到新消息，请停止这个 Agent 再启动"),
])
def test_the_list_says_it_next_to_the_main_status(result, message) -> None:
    text = str(render_agent_list({"agents": [{
        "actor": "a1", "restoreStatus": "waiting-for-model", "oldPrograms": [{"member": "a1", "result": result}]}]}))
    _, member, note = text.partition("成员 a1：")
    assert member and note.partition("\n")[0] == message, text
    assert "restoreStatus: 在等选模型" in text
