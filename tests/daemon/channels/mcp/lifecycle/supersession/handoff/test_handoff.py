"""Supersede quietness and parent-death teardown of the Claude channel child.

Decisions (S9, docs/design/hc-terminal-backend-plan-2026-11-27.md):
- Deleted with the legacy channel mode: the real-socket steal, which needs the
  channel's own registration. The daemon-side register tests and the
  ``--owner-pid`` birth-fence tests of ``_watch_parent`` stay while that code is
  live; they go with the daemon ``session.*`` methods and the owner fence.
- Parent death ends a member session without an unregister (member mode sends
  none); the orphan subprocess launches with ``--member``/``--member-relay`` and
  relies on ppid drift alone; supersede comes from the member relay when its
  current launch binding changes.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path
import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
from mobe.core.app.application import DaemonRequestError
from mobe.core.app.inbox_watch import Ok, Rejected, Unreachable
from mobe.core.edge.api.mcp import SESSION_SUPERSEDED_CODE, DaemonRequestRejected, run_channel_session
from mobe.core.edge.api.mcp.channel import ownership as channel_module
from mobe.core.edge.api.mcp.channel.ownership import _owner_process_alive, _read_process_identity
from mobe.core.edge.api.mcp.channel.loops import _run_channel_heartbeat_loop, _run_channel_poll_loop, _watch_parent
from tests.support.agent_destroy import destroy_agent
from tests.daemon.channels.member_rig import HELLO, FakeMemberReports, MemberRelayRig

from ..support import (
    _MessageProxy,
    _ScriptedAdapter,
    _daemon_app,
    _register,
    _pid_alive,
    _until_async,
    pytestmark as pytestmark,
    sock_path as sock_path,
)


async def test_daemon_supersedes_prior_session_with_distinct_code(
    tmp_path: Path, own_daemon_application,
) -> None:
    """Last writer wins, keyed by actor; the loser gets the terminal code.

    Exactly one session survives in desired state and the live one reads
    fine. The superseded session is fenced with the terminal supersede code,
    not the transient STALE_SESSION: that is what tells its child to stop
    re-registering rather than steal the actor back.
    """

    app = _daemon_app(tmp_path, own_daemon_application)

    _register(app, "session-A")
    _register(app, "session-B")

    sessions = app.desired_state.load().interactive_sessions
    assert [s.session_ref for s in sessions] == ["session-B"]

    assert app.handle(
        "message.pending.list", {"actor": "hq-adjutant", "sessionRef": "session-B"}
    ) == {"ok": True, "messages": [], "daemonEpoch": app.epoch}

    with pytest.raises(DaemonRequestError) as rejected:
        app.handle(
            "message.pending.list",
            {"actor": "hq-adjutant", "sessionRef": "session-A"},
        )
    assert rejected.value.code == SESSION_SUPERSEDED_CODE


async def test_daemon_unregistered_actor_is_stale_not_superseded(
    tmp_path: Path, own_daemon_application,
) -> None:
    """No session at all is a re-register signal, distinct from supersede."""

    app = _daemon_app(tmp_path, own_daemon_application)
    with pytest.raises(DaemonRequestError) as rejected:
        app.handle(
            "message.pending.list",
            {"actor": "hq-adjutant", "sessionRef": "whoever"},
        )
    assert rejected.value.code == "STALE_SESSION"


async def test_same_session_ref_rename_retires_old_actor_registration(
    tmp_path: Path, own_daemon_application,
) -> None:
    """One harness session moves to a new name; the old name is destroyed later.

    The ref the old name's destroy retires is still held by new-name's own
    live session history, so new-name keeps the session (NF1 H1). Both are
    local agents, whose live Agent bindings #1753 authenticates.
    """

    app = _daemon_app(tmp_path, own_daemon_application)
    old_actor = f"agent:{app.owner}:{app.node_id}:old-name"
    new_actor = f"agent:{app.owner}:{app.node_id}:new-name"

    for actor in (old_actor, new_actor):
        registered = app.handle(
            "session.register",
            {
                "actor": actor,
                "sessionRef": "same-cc-session",
                "cwd": "/work",
                "command": ["claude"],
                "source": "claude-channel",
                "channelConfirmed": True,
            },
        )

    old_address = app.agents.get("old-name").uri
    new_address = app.agents.get("new-name").uri
    assert registered["supersededActors"] == [old_address]
    assert [
        (session.actor, session.session_ref)
        for session in app.desired_state.load().interactive_sessions
    ] == [(new_address, "same-cc-session")]
    assert app._agent_session_domains.session.read_runtime(old_address) is None
    assert app._agent_session_domains.session.read_runtime(new_address) is not None

    with pytest.raises(DaemonRequestError) as rejected:
        app.handle(
            "message.pending.list",
            {"actor": old_actor, "sessionRef": "same-cc-session"},
        )
    assert rejected.value.code == SESSION_SUPERSEDED_CODE

    assert app.handle(
        "message.pending.list",
        {"actor": new_actor, "sessionRef": "same-cc-session"},
    )["ok"] is True

    destroy_agent(app, "old-name")
    assert app.agents.get("old-name") is None
    assert app.handle(
        "message.pending.list",
        {"actor": new_actor, "sessionRef": "same-cc-session"},
    )["ok"] is True
    app.handle(
        "session.heartbeat", {"actor": new_actor, "sessionRef": "same-cc-session"}
    )
    app.handle(
        "session.register",
        {
            "actor": new_actor,
            "sessionRef": "same-cc-session",
            "cwd": "/work",
            "command": ["claude"],
            "source": "claude-channel",
            "channelConfirmed": True,
        },
    )
    assert app._agent_session_domains.session.read_runtime(new_address) is not None


async def test_poll_loop_goes_quiet_on_supersede_without_reregistering() -> None:
    # Registered once, then the list is superseded -> the loop must RETURN
    # (go quiet). It must not re-register (the steal).
    adapter = _ScriptedAdapter(
        "coordinator",
        scripts={"list": [Rejected(SESSION_SUPERSEDED_CODE)]},
    )

    errors: list[BaseException] = []
    with anyio.fail_after(5):
        await _run_channel_poll_loop(
            adapter,  # type: ignore[arg-type]
            poll_interval=0.01,
            on_error=lambda error, _n: errors.append(error),
        )

    # Returned (did not loop forever), registered exactly once, saw the verdict.
    assert adapter.count("register") == 1
    assert any(
        isinstance(e, DaemonRequestRejected) and e.code == SESSION_SUPERSEDED_CODE
        for e in errors
    )


async def test_post_disconnect_refresh_cannot_steal_from_new_session() -> None:
    # The daemon restarted during an outage (the next list carries a new
    # epoch); the guarded refresh is superseded -> quiet, never a register.
    adapter = _ScriptedAdapter(
        "coordinator",
        scripts={
            "list": [
                Unreachable(),
                Ok({"ok": True, "messages": [], "daemonEpoch": "e2"}),
            ],
            "refresh": [Rejected(SESSION_SUPERSEDED_CODE)],
        },
    )
    errors: list[BaseException] = []

    with anyio.fail_after(5):
        await _run_channel_poll_loop(
            adapter,  # type: ignore[arg-type]
            poll_interval=0.01,
            on_error=lambda error, _n: errors.append(error),
        )

    assert adapter.count("register") == 1
    assert adapter.count("refresh") == 1
    assert any(
        isinstance(error, DaemonRequestRejected)
        and error.code == SESSION_SUPERSEDED_CODE
        for error in errors
    )


async def test_heartbeat_loop_stops_on_supersede_without_renewing_again() -> None:
    adapter = _ScriptedAdapter(
        "coordinator",
        scripts={"heartbeat": [Rejected(SESSION_SUPERSEDED_CODE)]},
    )
    adapter.register_now()
    errors: list[BaseException] = []

    with anyio.fail_after(5):
        await _run_channel_heartbeat_loop(
            adapter,  # type: ignore[arg-type]
            heartbeat_interval=0.01,
            on_error=lambda error, _n: errors.append(error),
        )

    assert adapter.count("heartbeat") == 1
    assert len(errors) == 1
    assert isinstance(errors[0], DaemonRequestRejected)
    assert errors[0].code == SESSION_SUPERSEDED_CODE


async def test_poll_loop_keeps_reregistering_on_non_supersede_envelope() -> None:
    # A non-supersede daemon error envelope (e.g. the daemon is still booting)
    # is transient: the child must keep re-registering, not go quiet. This is
    # the daemon-restart-resilience contract the supersede change must preserve.
    adapter = _ScriptedAdapter(
        "coordinator",
        scripts={
            "register": [Rejected("DAEMON_BOOTING"), Rejected("DAEMON_BOOTING")],
        },
    )
    errors: list[BaseException] = []
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(
            lambda: _run_channel_poll_loop(
                adapter,  # type: ignore[arg-type]
                poll_interval=0.01,
                on_error=lambda error, _n: errors.append(error),
            )
        )
        # It retried registration through both envelopes and then succeeded.
        await _until_async(lambda: adapter.count("register") >= 3)
        await _until_async(lambda: adapter.count("list") >= 1)
        assert all(isinstance(e, DaemonRequestRejected) for e in errors)
        tasks.cancel_scope.cancel()


async def test_watch_parent_reports_orphan_on_ppid_drift() -> None:
    calls = [0]

    def getppid() -> int:
        calls[0] += 1
        return 1234 if calls[0] <= 2 else 1  # drift to the reaper on the 3rd read

    with anyio.fail_after(5):
        orphaned = await _watch_parent(getppid=getppid, poll_interval=0.01)
    assert orphaned is True


async def test_watch_parent_waits_while_parent_alive() -> None:
    with pytest.raises(TimeoutError):
        with anyio.fail_after(0.3):
            await _watch_parent(getppid=lambda: 4321, poll_interval=0.01)


async def test_watch_parent_reports_orphan_when_started_under_reaper() -> None:
    with anyio.fail_after(2):
        orphaned = await _watch_parent(getppid=lambda: 1, poll_interval=0.01)
    assert orphaned is True


def test_owner_process_identity_rejects_pid_reuse() -> None:
    assert not _owner_process_alive(
        1234,
        "original-start",
        signal_process=lambda _pid, _signal: None,
        read_identity=lambda _pid: "reused-start",
    )


def test_process_identity_uses_linux_proc_starttime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc_root = tmp_path / "proc"
    process_dir = proc_root / "1234"
    process_dir.mkdir(parents=True)
    # Fields after comm begin at field 3; index 19 is field 22 (starttime).
    remainder = ["S", *[str(index) for index in range(4, 22)], "987654", "tail"]
    (process_dir / "stat").write_text(
        f"1234 (owner with ) parens) {' '.join(remainder)}\n", encoding="utf-8"
    )
    monkeypatch.setattr(channel_module, "_PROC_ROOT", proc_root)
    monkeypatch.setattr(channel_module.sys, "platform", "linux")

    assert _read_process_identity(1234) == "proc-starttime:987654"


def test_owner_process_identity_is_fail_safe_when_permission_denied() -> None:
    def denied(_pid: int, _signal: int) -> None:
        raise PermissionError

    assert _owner_process_alive(
        1234,
        "original-start",
        signal_process=denied,
        read_identity=lambda _pid: pytest.fail(
            "identity must not be read after a permission-denied liveness probe"
        ),
    )


def test_owner_process_identity_rejects_a_missing_pid() -> None:
    def missing(_pid: int, _signal: int) -> None:
        raise ProcessLookupError

    assert not _owner_process_alive(
        1234,
        "original-start",
        signal_process=missing,
        read_identity=lambda _pid: pytest.fail(
            "identity must not be read for a missing process"
        ),
    )


async def test_real_owner_birth_marker_survives_in_place_package_swap(
    tmp_path: Path,
) -> None:
    """Replacing the owner's package tree must not look like PID reuse.

    ``observe_birth`` models the short inconsistent observation seen while uv
    swaps an installed tool tree; the kernel evidence is asserted separately
    and stays stable throughout. Real owner death stays immediate even though
    identity-mismatch confirmation has a debounce window.
    """

    package = tmp_path / "tool-current"
    package.mkdir()
    script = package / "owner.py"
    script.write_text("import time; time.sleep(120)\n", encoding="utf-8")
    owner = subprocess.Popen([sys.executable, str(script)])
    try:
        expected = _read_process_identity(owner.pid)
        assert expected is not None
        async with anyio.create_task_group() as tasks:
            outcome: list[bool] = []
            swapping = True

            def observe_birth(pid: int) -> str | None:
                if swapping:
                    return "transient-swap-observation"
                return _read_process_identity(pid)

            async def watch() -> None:
                outcome.append(
                    await _watch_parent(
                        getppid=lambda: 9999,
                        poll_interval=0.02,
                        owner_pid=owner.pid,
                        owner_identity=expected,
                        read_identity=observe_birth,
                    )
                )

            tasks.start_soon(watch)
            for generation in range(4):
                replacement = tmp_path / f"tool-next-{generation}"
                replacement.mkdir()
                (replacement / "owner.py").write_text(
                    "import time; time.sleep(120)\n", encoding="utf-8"
                )
                retired = tmp_path / f"tool-retired-{generation}"
                package.rename(retired)
                replacement.rename(package)
                shutil.rmtree(retired)
                await anyio.sleep(0.08)
                assert owner.poll() is None
                assert _read_process_identity(owner.pid) == expected
                assert outcome == []

            swapping = False
            await anyio.sleep(0.08)
            assert outcome == []

            owner.terminate()
            owner.wait(timeout=5)
            with anyio.fail_after(2):
                while outcome == []:
                    await anyio.sleep(0.02)
            assert outcome == [True]
            tasks.cancel_scope.cancel()
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=5)


async def test_watch_parent_default_owner_probe_uses_kernel_not_os_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The production call passes no ``signal_process``; ``os.kill(pid, 0)`` is Ctrl+C on Windows."""

    owner_pid = 2**30
    kill_calls: list[tuple[int, int]] = []
    probes: list[int] = []
    owner_alive = True

    def intercept_kill(pid: int, sig: int) -> None:
        kill_calls.append((pid, sig))
        raise AssertionError(f"owner probe reached os.kill({pid}, {sig})")

    def kernel_probe(pid: int) -> None:
        probes.append(pid)
        if not owner_alive:
            raise ProcessLookupError(pid)

    monkeypatch.setattr(os, "kill", intercept_kill)
    monkeypatch.setattr(channel_module, "probe_process", kernel_probe)
    outcome: list[bool] = []

    async def watch() -> None:
        outcome.append(
            await _watch_parent(
                getppid=lambda: 9999,
                poll_interval=0.01,
                owner_pid=owner_pid,
                owner_identity="original-start",
                read_identity=lambda _pid: "original-start",
            )
        )

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(watch)
        with anyio.fail_after(2):
            while len(probes) < 3:
                await anyio.sleep(0.01)
        assert outcome == []
        owner_alive = False
        with anyio.fail_after(2):
            while outcome == []:
                await anyio.sleep(0.01)

    assert outcome == [True]
    assert kill_calls == []
    assert set(probes) == {owner_pid}


async def test_watch_parent_waits_for_the_same_live_owner_after_reparenting() -> None:
    """Reparenting to an unrelated subreaper (ppid 9999) is not owner death."""

    with pytest.raises(TimeoutError):
        with anyio.fail_after(0.3):
            await _watch_parent(
                getppid=lambda: 9999,
                poll_interval=0.01,
                owner_pid=1234,
                owner_identity="original-start",
                signal_process=lambda _pid, _signal: None,
                read_identity=lambda _pid: "original-start",
            )


async def test_watch_parent_tolerates_one_transient_identity_mismatch() -> None:
    identities = iter(("transient-mismatch", "original-start"))

    def read_identity(_pid: int) -> str:
        return next(identities, "original-start")

    with pytest.raises(TimeoutError):
        with anyio.fail_after(0.15):
            await _watch_parent(
                getppid=lambda: 9999,
                poll_interval=0.01,
                owner_pid=1234,
                owner_identity="original-start",
                signal_process=lambda _pid, _signal: None,
                read_identity=read_identity,
            )


async def test_watch_parent_exits_after_continuous_identity_mismatch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(
        "WARNING", logger="mobe.core.edge.api.mcp.channel.loops"
    )
    moments = iter((100.0, 111.0))
    with anyio.fail_after(1):
        orphaned = await _watch_parent(
            getppid=lambda: 9999,
            poll_interval=0.01,
            owner_pid=1234,
            owner_identity="secret-birth-marker",
            signal_process=lambda _pid, _signal: None,
            read_identity=lambda _pid: "different-secret-marker",
            monotonic=lambda: next(moments, 111.0),
        )
    assert orphaned is True
    assert "reason=identity-mismatch" in caplog.text
    assert "secret-birth-marker" not in caplog.text
    assert "different-secret-marker" not in caplog.text


async def test_watch_parent_resets_mismatch_window_after_matching_birth_marker() -> (
    None
):
    identities = iter(
        (
            "mismatch",
            "original-start",
            "mismatch",
            "original-start",
        )
    )
    moments = iter((100.0, 200.0))

    with pytest.raises(TimeoutError):
        with anyio.fail_after(0.12):
            await _watch_parent(
                getppid=lambda: 9999,
                poll_interval=0.01,
                owner_pid=1234,
                owner_identity="original-start",
                signal_process=lambda _pid, _signal: None,
                read_identity=lambda _pid: next(identities, "original-start"),
                monotonic=lambda: next(moments, 200.0),
            )


async def test_watch_parent_missing_pid_exits_with_safe_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(
        "WARNING", logger="mobe.core.edge.api.mcp.channel.loops"
    )

    def missing(_pid: int, _signal: int) -> None:
        raise ProcessLookupError

    with anyio.fail_after(1):
        orphaned = await _watch_parent(
            getppid=lambda: 9999,
            poll_interval=0.01,
            owner_pid=1234,
            owner_identity="secret-birth-marker",
            signal_process=missing,
            read_identity=lambda _pid: pytest.fail("missing pid has no identity"),
        )
    assert orphaned is True
    assert "reason=pid-missing" in caplog.text
    assert "secret-birth-marker" not in caplog.text


async def test_parent_death_forces_channel_session_shutdown() -> None:
    """Wiring: on ppid drift a running member session exits.

    Uses an injected ``on_parent_death`` in place of ``os._exit`` (which the
    real path calls) so the teardown can be observed in-process. A real
    subprocess exercises the ``os._exit`` path in the test below.
    """

    proxy = _MessageProxy()
    reports = FakeMemberReports()
    ppid = [5000]
    exited = anyio.Event()
    async with create_client_server_memory_streams() as (
        _client_streams,
        server_streams,
    ):
        server_read, server_write = server_streams
        async with anyio.create_task_group() as tasks:

            def on_death() -> None:
                exited.set()
                tasks.cancel_scope.cancel()

            async def flip() -> None:
                await anyio.sleep(0.1)
                ppid[0] = 1

            tasks.start_soon(flip)
            tasks.start_soon(
                lambda: run_channel_session(
                    server_read,
                    server_write,
                    proxy,  # type: ignore[arg-type]
                    actor="hq-adjutant",
                    session_ref="mine",
                    cwd="/work",
                    command=("claude",),
                    member_reports=reports,  # type: ignore[arg-type]
                    poll_interval=0.05,
                    on_error=lambda *_: None,
                    getppid=lambda: ppid[0],
                    parent_poll_interval=0.02,
                    on_parent_death=on_death,
                )
            )
            with anyio.fail_after(5):
                await exited.wait()


def test_orphaned_channel_subprocess_exits_despite_inherited_stdin(
    tmp_path: Path, sock_path: Path
) -> None:
    """The definitive orphan-reaping proof against a real ``mobe`` child process.

    Reproduces the production accumulation: a *sibling* process holds the WRITE
    end of the channel child's stdin pipe open, so the child never sees EOF when
    its parent (Claude Code) dies. stdin EOF therefore cannot reap it -- only
    ``getppid`` drift can.

    The child is a member launch with no owner fence, so the parent stays until
    the child's first member report reaches the relay socket: by then its parent
    watch is running.  A parent that dies before that watch starts is not
    covered in member mode (no ``--owner-pid``); see the S9 migration report.
    stderr is kept so a startup failure cannot pass for a reaped orphan.
    """

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    stderr_path = tmp_path / "child.stderr"
    relay = sock_path.parent / "member.sock"
    parent_src = textwrap.dedent(
        """
        import json, os, socket, subprocess, sys
        state_dir, stderr_path, relay = sys.argv[1:4]
        env = dict(os.environ)
        env["MOBE_HOME"] = state_dir
        env["HARNESS_STATE_DIR"] = state_dir
        env["MOBE_MEMBER_REPORT_TOKEN"] = "0" * 64
        env.pop("MOBE_ZENOH_LISTEN", None)
        read_fd, write_fd = os.pipe()
        for frame in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "orphan-probe", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ):
            os.write(write_fd, (json.dumps(frame) + "\\n").encode())
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(relay)
        server.listen(1)
        server.settimeout(30)
        with open(stderr_path, "wb") as stderr:
            child = subprocess.Popen(
                [sys.executable, "-m", "mobe.core.edge.api.mcp.entry", "claude-channel",
                 "--actor", "orphan-probe", "--session-ref", "orphan-ref",
                 "--member", "editor", "--member-relay", relay,
                 "--cwd", state_dir, "--command", "claude", "--poll-interval", "0.1"],
                stdin=read_fd, stdout=subprocess.DEVNULL, stderr=stderr, env=env,
            )
        sibling = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"],
            pass_fds=[write_fd],
        )
        os.close(read_fd)
        os.close(write_fd)
        sys.stdout.write(f"{child.pid} {sibling.pid}\\n")
        sys.stdout.flush()
        server.accept()
        sys.stdout.write("serving\\n")
        sys.stdout.flush()
        os._exit(0)
        """
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", parent_src, str(state_dir), str(stderr_path), str(relay)],
        stdout=subprocess.PIPE,
    )
    assert parent.stdout is not None
    with parent.stdout:
        child_pid, sibling_pid = (
            int(value) for value in parent.stdout.readline().decode().split()
        )
        serving = parent.stdout.readline().decode().strip()
    parent.wait(timeout=40)

    try:
        assert serving == "serving", stderr_path.read_text(encoding="utf-8", errors="replace")
        deadline = time.time() + 12.0
        exited = False
        while time.time() < deadline:
            if not _pid_alive(child_pid):
                exited = True
                break
            time.sleep(0.1)
        assert exited, "orphaned channel child did not exit after its parent died"
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
        assert "Traceback" not in stderr and "usage:" not in stderr, stderr
    finally:
        for pid in (child_pid, sibling_pid):
            if _pid_alive(pid):
                try:
                    os.kill(pid, 9)
                except ProcessLookupError:
                    pass


async def test_supersede_alone_does_not_tear_down_a_live_parent_child(
    sock_path: Path,
) -> None:
    rig = MemberRelayRig(sock_path.parent, actor="hq-adjutant", session_ref="mine")
    frames: list[tuple[str, dict[str, object]]] = []
    rig.record(frames, {})
    proxy = _MessageProxy()
    errors: list[BaseException] = []

    def hellos() -> int:
        return sum(1 for method, _ in frames if method == HELLO)

    with rig.serve("epoch-1", inbox=None):
        async with create_client_server_memory_streams() as (
            client_streams,
            server_streams,
        ):
            client_read, client_write = client_streams
            server_read, server_write = server_streams
            async with anyio.create_task_group() as tasks:
                session_done = anyio.Event()

                async def run() -> None:
                    try:
                        await run_channel_session(
                            server_read,
                            server_write,
                            proxy,  # type: ignore[arg-type]
                            actor="hq-adjutant",
                            session_ref="mine",
                            cwd="/work",
                            command=("claude",),
                            member_reports=rig.client,
                            poll_interval=0.02,
                            on_error=lambda error, _n: errors.append(error),
                            getppid=lambda: 999_999,
                            parent_poll_interval=100.0,
                        )
                    finally:
                        session_done.set()

                tasks.start_soon(run)
                async with ClientSession(client_read, client_write) as client:
                    await client.initialize()
                    await _until_async(lambda: hellos() >= 1)

                    rig.current = dataclasses.replace(rig.binding, launch_id="launch-2")

                    await _until_async(
                        lambda: any(
                            isinstance(e, DaemonRequestRejected)
                            and e.code == SESSION_SUPERSEDED_CODE
                            for e in errors
                        )
                    )
                    seen = hellos()
                    await anyio.sleep(0.3)
                    assert not session_done.is_set()
                    assert hellos() == seen

                tasks.cancel_scope.cancel()
