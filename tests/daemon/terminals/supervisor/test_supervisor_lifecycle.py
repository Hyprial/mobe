from pathlib import Path
import threading
import time

import pytest

from mobe.core.app.terminals.acquisition.lock import HcLock, HcTargetSpec
from mobe.core.app.terminals.client.rpc import HcClient, HcRpcError
from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.runtime.ports import MemberTerminalKey
from tests.daemon.terminals.fake_hc.server import FakeHcServer, _FakeError


def _lock(version: str = "0.1.22") -> HcLock:
    return HcLock(
        version=version,
        generation=1,
        targets={"linux-x86_64": HcTargetSpec("https://example.test/hc", "0" * 64, 1)},
    )


def _wait_until(predicate) -> None:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate()


def _start(servers: list[FakeHcServer], endpoint: Path) -> FakeHcServer:
    server = FakeHcServer(endpoint)
    servers.append(server)
    return server


def test_idle_restore_does_not_acquire_or_spawn(tmp_path: Path) -> None:
    calls: list[str] = []
    supervisor = PrivateCoreSupervisor(
        tmp_path,
        lock=_lock(),
        acquirer=lambda: calls.append("acquire"),
        launcher=lambda _argv, _env: calls.append("launch"),
    )
    try:
        supervisor.probe_on_restore()
        assert calls == []
        assert supervisor.snapshot().running is False
    finally:
        supervisor.close_for_daemon_shutdown()


def test_first_terminal_starts_private_core_and_subscribes(tmp_path: Path) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    calls: list[tuple[str, object]] = []
    servers: list[FakeHcServer] = []

    def launch(argv, env):
        calls.append(("launch", (tuple(argv), dict(env))))
        server = FakeHcServer(endpoint)
        servers.append(server)
        return server

    supervisor = PrivateCoreSupervisor(
        tmp_path,
        lock=_lock(),
        acquirer=lambda: tmp_path / "state" / "hc" / "bin" / "0.1.22" / "herdr-core",
        launcher=launch,
        source_env={"HOME": "/host", "PATH": "/bin", "ANTHROPIC_API_KEY": "secret"},
    )
    try:
        terminal = supervisor.ensure_running_and_run_terminal(
            ["claude"], agent_id="agent-1", member="member-1", role="tui", spec_digest="digest"
        )
        assert terminal.labels["mobe.agent"] == "agent-1"
        assert terminal.labels["mobe.member"] == "member-1"
        assert len(terminal.labels["mobe.launch_id"]) == 32
        assert terminal.labels["mobe.hc_version"] == "0.1.22"
        (observed,) = supervisor.member_snapshot(MemberTerminalKey("agent-1", "member-1", "tui"))
        assert observed.launch_id == terminal.labels["mobe.launch_id"]
        assert observed.core_id == HcClient(endpoint).hello().core.id
        launch_env = calls[0][1][1]
        assert "ANTHROPIC_API_KEY" not in launch_env
        assert launch_env["HC_SESSION"].startswith("mobe-")
        assert supervisor.snapshot().running is True
    finally:
        supervisor.close_for_daemon_shutdown()
        for server in servers:
            server.close()


def test_removing_last_terminal_stops_core_and_cleans_runtime(
    tmp_path: Path, monkeypatch
) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    server = FakeHcServer(endpoint)
    cleanup_calls: list[str] = []
    monkeypatch.setattr(
        "mobe.core.app.terminals.supervisor.supervisor.cleanup_private_hc_runtime_dirs",
        lambda session: cleanup_calls.append(session) or (tmp_path / "undeleted",),
    )
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        terminal = supervisor.ensure_running_and_run_terminal(
            ["claude"], agent_id="agent-1", member="member-1", role="tui", spec_digest="digest"
        )
        supervisor.remove_terminal(terminal.address)
        _wait_until(lambda: any(frame.get("method") == "server.stop" for frame in server.frames))
        assert cleanup_calls
        assert supervisor.snapshot().runtime_cleanup_warnings == (str(tmp_path / "undeleted"),)
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_missed_snapshot_rebuilds_tracking_and_reclaims_idle_core(tmp_path: Path) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    server = FakeHcServer(endpoint)
    supervisor = PrivateCoreSupervisor(
        tmp_path, lock=_lock(), active_launch_rows=[{"agent_id": "a1", "member": "m1"}]
    )
    try:
        terminal = HcClient(endpoint).terminal_run(
            ["claude"],
            labels={
                "mobe.agent": "a1",
                "mobe.member": "m1",
                "mobe.role": "tui",
                "mobe.spec_digest": "d1",
            },
        )
        supervisor.ensure_running()
        server.emit_missed([], seq=10)
        _wait_until(lambda: supervisor.snapshot().running is False)
        assert terminal.address not in supervisor.snapshot().tracked_terminals
        assert server.stopped is True
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_remove_and_new_terminal_are_serialized_across_idle_stop(tmp_path: Path) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    server = FakeHcServer(endpoint)
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        first = supervisor.ensure_running_and_run_terminal(
            ["claude"], agent_id="a1", member="m1", role="tui", spec_digest="d1"
        )
        subscription = supervisor._subscription
        if subscription is not None:
            subscription.close()
            supervisor._subscription = None
        entered = threading.Event()
        release = threading.Event()
        original_idle_stop = supervisor._maybe_stop_when_idle

        def delayed_idle_stop():
            entered.set()
            assert release.wait(2)
            return original_idle_stop()

        supervisor._maybe_stop_when_idle = delayed_idle_stop
        remover = threading.Thread(target=supervisor.remove_terminal, args=(first.address,))
        remover.start()
        assert entered.wait(2)
        created: list[object] = []
        launcher = threading.Thread(
            target=lambda: created.append(
                supervisor.ensure_running_and_run_terminal(
                    ["claude"], agent_id="a2", member="m2", role="tui", spec_digest="d2"
                )
            )
        )
        launcher.start()
        time.sleep(0.05)
        assert launcher.is_alive()
        release.set()
        remover.join(2)
        launcher.join(2)
        assert not launcher.is_alive()
        assert created
        assert server.stopped is False
        assert server._terminals[created[0].address].state == "live"
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_terminal_events_before_run_response_are_reconciled(tmp_path: Path) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    server = FakeHcServer(endpoint, terminal_run_events=("finished", "removed"))
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        terminal = supervisor.ensure_running_and_run_terminal(
            ["claude"], agent_id="a1", member="m1", role="tui", spec_digest="d1"
        )
        _wait_until(lambda: supervisor.snapshot().running is False)
        assert terminal.state in {"finished", "removed"}
        assert supervisor.snapshot().tracked_terminals == ()
        assert server.stopped is True
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_restore_adopts_and_removes_unmatched_live_member(tmp_path: Path) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    server = FakeHcServer(endpoint)
    client = HcClient(endpoint)
    client.terminal_run(
        ["claude"],
        labels={
            "mobe.agent": "orphan",
            "mobe.member": "m1",
            "mobe.role": "tui",
            "mobe.spec_digest": "d1",
        },
    )
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock(), active_launch_rows=[])
    try:
        supervisor.ensure_running()
        _wait_until(
            lambda: [frame.get("method") for frame in server.frames].count("terminal.rm") == 1
        )
        assert supervisor.snapshot().tracked_terminals == ()
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_daemon_shutdown_disconnects_without_stopping_or_killing(
    tmp_path: Path,
) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    server = FakeHcServer(endpoint)
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        terminal = supervisor.ensure_running_and_run_terminal(
            ["claude"], agent_id="agent-1", member="member-1", role="tui", spec_digest="digest"
        )
        supervisor.close_for_daemon_shutdown()
        methods = [frame.get("method") for frame in server.frames]
        assert "server.stop" not in methods
        assert HcClient(endpoint).terminal_get(terminal.address).state == "live"
    finally:
        server.close()


def test_start_waits_a_bounded_time_for_the_pinned_copy(tmp_path: Path) -> None:
    """A start never blocks on the download for longer than ``acquire_timeout``."""
    release = threading.Event()
    submitted: list[int] = []
    launches: list[tuple] = []

    def acquire() -> Path:
        submitted.append(len(submitted) + 1)
        release.wait(10)
        return tmp_path / "state" / "hc" / "bin" / "0.1.22" / "herdr-core"

    supervisor = PrivateCoreSupervisor(
        tmp_path,
        lock=_lock(),
        acquirer=acquire,
        launcher=lambda argv, _env: launches.append(tuple(argv)),
        acquire_timeout=0.05,
    )
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            supervisor.ensure_running()
        assert time.monotonic() - started < 5
        assert launches == []
        assert supervisor.snapshot().running is False
    finally:
        release.set()
        supervisor.close_for_daemon_shutdown()


def test_a_timed_out_acquisition_keeps_downloading_in_the_background(
    tmp_path: Path,
) -> None:
    """The request that timed out does not cancel the download; a later one starts the core."""
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    servers: list[FakeHcServer] = []
    release = threading.Event()
    finished = threading.Event()

    def acquire() -> Path:
        release.wait(10)
        finished.set()
        return tmp_path / "state" / "hc" / "bin" / "0.1.22" / "herdr-core"

    supervisor = PrivateCoreSupervisor(
        tmp_path,
        lock=_lock(),
        acquirer=acquire,
        launcher=lambda _argv, _env: _start(servers, endpoint),
        acquire_timeout=0.05,
    )
    try:
        with pytest.raises(TimeoutError):
            supervisor.ensure_running()
        assert servers == []
        assert finished.is_set() is False
        release.set()
        _wait_until(finished.is_set)
        client = supervisor.ensure_running()
        assert client.hello().version == "0.1.22"
        assert len(servers) == 1
        assert supervisor.snapshot().running is True
    finally:
        release.set()
        supervisor.close_for_daemon_shutdown()
        for server in servers:
            server.close()


def test_a_slow_acquisition_keeps_a_compatible_core_in_degraded_mode(
    tmp_path: Path,
) -> None:
    """While the pinned copy is still downloading, a compatible core keeps serving."""
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    server = FakeHcServer(endpoint, version="0.1.21", generation=1)
    release = threading.Event()
    restarts: list[tuple] = []

    supervisor = PrivateCoreSupervisor(
        tmp_path,
        lock=_lock("0.1.22"),
        acquirer=lambda: (release.wait(10), tmp_path / "bin" / "0.1.22" / "herdr-core")[1],
        restart_runner=lambda argv, _env: restarts.append(tuple(argv)),
        acquire_timeout=0.05,
    )
    try:
        supervisor.ensure_running()
        snapshot = supervisor.snapshot()
        assert snapshot.version_lagging is True
        assert snapshot.core_version == "0.1.21"
        assert restarts == []
        assert "server.restart" not in [frame.get("method") for frame in server.frames]
    finally:
        release.set()
        supervisor.close_for_daemon_shutdown()
        server.close()


def _refuse(params):
    raise _FakeError("internal", "refused")


def _run(supervisor: PrivateCoreSupervisor, agent: str = "a1", member: str = "m1"):
    return supervisor.ensure_running_and_run_terminal(
        ["claude"], agent_id=agent, member=member, role="tui", spec_digest="d1"
    )


def test_a_terminal_run_that_fails_leaves_no_unused_core(tmp_path: Path) -> None:
    server = FakeHcServer(tmp_path / "state" / "hc" / "core" / "hc.sock")
    server._terminal_run = _refuse
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        with pytest.raises(HcRpcError, match="refused"):
            _run(supervisor)
        assert server.stopped is True
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_a_core_with_another_terminal_is_not_stopped(tmp_path: Path) -> None:
    server = FakeHcServer(tmp_path / "state" / "hc" / "core" / "hc.sock")
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        first = _run(supervisor)
        with pytest.raises(ValueError, match="preparation broke"):
            with supervisor.launching():
                raise ValueError("preparation broke")
        assert server.stopped is False
        assert server._terminals[first.address].state == "live"
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_a_core_is_not_stopped_while_a_start_is_under_way(tmp_path: Path) -> None:
    server = FakeHcServer(tmp_path / "state" / "hc" / "core" / "hc.sock")
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        supervisor.ensure_running()
        with supervisor.launching():
            assert supervisor.stop_if_unused() is False
            assert server.stopped is False
        assert server.stopped is True
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_a_core_whose_terminals_cannot_be_listed_is_not_stopped(tmp_path: Path) -> None:
    server = FakeHcServer(tmp_path / "state" / "hc" / "core" / "hc.sock")
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    try:
        supervisor.ensure_running()
        server._terminal_list = _refuse
        assert supervisor.stop_if_unused() is False
        assert server.stopped is False
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_a_launch_that_begins_between_the_list_and_the_stop_is_not_lost(tmp_path: Path) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    servers = [FakeHcServer(endpoint)]

    def launch(_argv, _env):
        servers[-1].close()
        endpoint.unlink(missing_ok=True)
        servers.append(FakeHcServer(endpoint))

    supervisor = PrivateCoreSupervisor(
        tmp_path, lock=_lock(), acquirer=lambda: tmp_path / "hc", launcher=launch
    )
    created: list[object] = []
    starting = threading.Thread(target=lambda: created.append(_run(supervisor, "a2", "m2")))
    listed = servers[0]._terminal_list

    def list_then_launch(params):
        result = listed(params)
        if starting.ident is None:
            starting.start()
            _wait_until(lambda: supervisor._pending_launches == 1)
            starting.join(0.1)
        return result

    try:
        supervisor.ensure_running()
        servers[0]._terminal_list = list_then_launch
        assert supervisor.stop_if_unused() is True
        starting.join(5)
        assert created
        assert len(servers) == 2 and servers[1].stopped is False
        assert servers[1]._terminals[created[0].address].state == "live"
    finally:
        supervisor.close_for_daemon_shutdown()
        for server in servers:
            server.close()


def test_a_linked_state_folder_still_switches_versions_and_stops(tmp_path: Path, tmp_path_factory) -> None:
    PrivateCoreSupervisor(tmp_path, lock=_lock()).close_for_daemon_shutdown()
    elsewhere = tmp_path_factory.mktemp("hc") / "state"
    (tmp_path / "state").rename(elsewhere)
    (tmp_path / "state").symlink_to(elsewhere)
    server = FakeHcServer(elsewhere / "hc" / "core" / "hc.sock", version="0.1.21")
    restarts: list[tuple[str, ...]] = []

    def restart(argv, _env):
        restarts.append(tuple(argv))
        server.version = "0.1.22"

    supervisor = PrivateCoreSupervisor(
        tmp_path, lock=_lock(), acquirer=lambda: tmp_path / "hc", restart_runner=restart,
        version_remover=lambda *_: True,
    )
    try:
        supervisor.remove_terminal(_run(supervisor).address)
        assert [argv[1:] for argv in restarts] == [("server", "restart")]
        assert server.stopped is True
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_a_link_to_the_default_hc_is_refused_and_nothing_is_sent(tmp_path: Path, tmp_path_factory) -> None:
    runtime = tmp_path_factory.mktemp("hc")
    default = runtime / "herdr-core" / "default.sock"
    default.parent.mkdir()
    server = FakeHcServer(default)
    events: list[str] = []
    supervisor = PrivateCoreSupervisor(
        tmp_path, lock=_lock(), source_env={"HOME": str(runtime), "XDG_RUNTIME_DIR": str(runtime), "PATH": "/bin"},
        log=lambda event, **_fields: events.append(event),
    )
    (tmp_path / "state" / "hc" / "core" / "hc.sock").symlink_to(default)
    try:
        assert supervisor.stop_if_unused() is False
        assert server.frames == [] and server.stopped is False
        assert events == ["member.terminal.host_stop_refused"]
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()


def test_a_core_that_does_not_answer_is_kept_and_not_waited_for(tmp_path: Path) -> None:
    server = FakeHcServer(tmp_path / "state" / "hc" / "core" / "hc.sock")
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock())
    answer = threading.Event()
    listed = server._terminal_list

    def silent(params):
        answer.wait(10)
        return listed(params)

    try:
        supervisor.ensure_running()
        server._terminal_list = silent
        begun = time.monotonic()
        assert supervisor.stop_if_unused() is False
        assert time.monotonic() - begun < 4.5
        assert server.stopped is False
    finally:
        answer.set()
        supervisor.close_for_daemon_shutdown()
        server.close()


@pytest.mark.parametrize("entry", ["start", "run a terminal"])
def test_the_copy_is_not_waited_for_under_the_lifecycle_lock(tmp_path: Path, entry: str) -> None:
    endpoint = tmp_path / "state" / "hc" / "core" / "hc.sock"
    servers: list[FakeHcServer] = []
    ready = threading.Event()
    asked = threading.Event()

    def acquire() -> Path:
        asked.set()
        ready.wait(10)
        return tmp_path / "hc"

    supervisor = PrivateCoreSupervisor(
        tmp_path, lock=_lock(), acquirer=acquire, launcher=lambda *_: servers.append(FakeHcServer(endpoint))
    )
    waiting = threading.Thread(
        target=supervisor.ensure_running if entry == "start" else lambda: _run(supervisor)
    )
    try:
        waiting.start()
        assert asked.wait(5)
        free = supervisor._lifecycle_lock.acquire(timeout=1)
        if free:
            supervisor._lifecycle_lock.release()
        assert free
    finally:
        ready.set()
        waiting.join(10)
        supervisor.close_for_daemon_shutdown()
        for server in servers:
            server.close()
