"""Review regressions through the startup, harness, and IPC paths.

The services that a deletion cannot verify fail inside the connect that hc uses
(``kernel ... ipc/foreign``): "denied" is a server of another user, "timeout" a
server whose queue stays full. Both faults are counted, so a connect that moves
elsewhere makes the test fail instead of passing without a fault.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.app.application.startup import DaemonStartupPhase
from mobe.core.app.composition.agent_directory import normalized_agent_row
from mobe.core.app.composition.views import AgentIdentityProjectionView, harness_launch_projection
from mobe.core.runtime.agent.home.provisioner import AgentHomeProvisioner
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.application.actors.harness_args_lifecycle.test_policy_reconcile_real_manager import (
    real_rig as real_rig,
)
from tests.daemon.routing.presence.test_persona_network_presence import _application as route_application
from tests.identity.agents.registry.entity.support import (
    FakeSupervisor,
    _InlineLifecycleManager,
    _TEST_APPLICATIONS,
    _close_test_applications as _close_test_applications,
    enable_routines,
)
from tests.identity.agents.registry.entity.test_recovery import _commit_test_destroy_plan
from tests.support.agent_destroy import destroy_agent
from tests.support.members.model_binding import bind_launch, configure_cells
from tests.support.restore_round import empty_terminal_host

from .test_protocol import app as app, call
from .test_protocol import _isolated_environment as _isolated_environment
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path


def _read_harness(app, key):
    """The state after every command answered so far.

    The actor answers a command before it publishes the state that the command
    left, so a plain read may still see the state before it.  A refresh
    publishes first and answers then.
    """

    app._harnesses.session_refs()
    return app._harnesses.actor.read_harness(key)


def _startup_application(tmp_path):
    app, _, _ = route_application(tmp_path)
    app._harnesses = FakeSupervisor()
    app._lifecycle_manager = _InlineLifecycleManager(app)
    enable_routines(app, app.state_dir)
    _TEST_APPLICATIONS.append(app)
    return app


@pytest.mark.parametrize("broken", [False, True], ids=["one-plan", "broken-neighbor"])
def test_startup_skips_binding_planned_agents_and_continues_deletion(tmp_path, monkeypatch, broken):
    app = _startup_application(tmp_path)
    names = ("broken", "worker") if broken else ("worker",)
    agents = []
    for name in names:
        app.handle("agent.create", {"name": name})
        agent = app.agents.require(name)
        agents.append(agent)
        app.desired_state.upsert_harness(HarnessLaunchSpec("pi", name, True, member=f"{name}-helper"))
        _commit_test_destroy_plan(app, agent)
    assert len(app.desired_state.load().harnesses) == len(names)
    assert all(spec.status == "running" for spec in app.desired_state.load().harnesses)
    app._close()
    app._close_home_lease()
    _TEST_APPLICATIONS.remove(app)
    app = _startup_application(tmp_path)

    if broken:
        read = app._read_workspace_summary_for_destroy

        def fail_broken(name):
            if name == "broken":
                raise OSError("synthetic workspace read failure")
            return read(name)

        monkeypatch.setattr(app, "_read_workspace_summary_for_destroy", fail_broken)

    app._restore_persona_routes()
    app._seed_agent_bindings()
    assert not app._seeded_member_routes
    assert all(agent.uri not in app._routes.registered() for agent in agents)
    assert all(app._agent_liveness.binding(agent.uri) is None for agent in agents)
    with empty_terminal_host():
        app._open_gate_then_restore(
            lambda restore, phase: restore() if phase is DaemonStartupPhase.RESTORE_HARNESSES else None
        )
    assert app._restore_done.is_set()
    assert app.agents.find_destroy_plan(agents[-1].agent_id) is None
    assert app.agents.get("worker") is None
    if broken:
        assert app.agents.find_destroy_plan(agents[0].agent_id)[0].last_error == "Deletion stopped at step 1"
        assert app.agents.get("broken") is not None


def test_destroy_stops_a_real_runtime_member_without_a_desired_row(real_rig, monkeypatch):
    app, launcher = real_rig
    monkeypatch.setattr(app._harnesses.actor, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
    app.handle("agent.create", {"name": "worker"})
    agent = app.agents.require("worker")
    spec = HarnessLaunchSpec("pi", agent.actor, True, member="helper", cwd=app.test_workspace)
    assert app._harnesses.start(spec)
    member = _read_harness(app, "pi:helper")
    assert member is not None and member.running
    process = launcher.launches[-1][2]
    assert app.desired_state.load().harnesses == ()

    assert destroy_agent(app, agent.actor)["destroyed"] is True
    assert _read_harness(app, "pi:helper") is None
    assert not process.running
    assert app.agents.find_destroy_plan(agent.agent_id) is None


@pytest.mark.parametrize("interruption", ["stop-failed", "backoff", "restart-returned"])
def test_deletion_keeps_runtime_only_process_custody(real_rig, monkeypatch, interruption):
    from tests.daemon.cells.actor.actor_support import wait_until

    app, launcher = real_rig
    harness = app._harnesses.actor
    monkeypatch.setattr(harness, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
    now = 100.0
    monkeypatch.setattr(harness, "_clock", lambda: now)
    monkeypatch.setattr(harness, "_restart_backoff_seconds", 10.0)
    app.handle("agent.create", {"name": "worker"})
    workspace = Path(app.agents.resolve_workspace_path("worker"))
    sentinel = workspace / "retained"
    sentinel.touch()
    key = "pi:helper"
    assert app._harnesses.start(HarnessLaunchSpec("pi", "worker", True, member="helper", cwd=app.test_workspace))
    process = launcher.launches[-1][2]
    assert _read_harness(app, key).running and not app.desired_state.load().harnesses

    if interruption == "stop-failed":
        with monkeypatch.context() as fault:
            def fail_stop():
                raise OSError("injected stop failure")

            fault.setattr(process, "stop", fail_stop)
            with pytest.raises(DaemonRequestError):
                destroy_agent(app, "worker")
        assert sentinel.is_file() and process.running
        assert app.agents.find_destroy_plan("worker")[0].step == "1"
    else:
        process.stop()

        def entered_backoff():
            app._harnesses.reconcile()
            return harness._records[key].restart_after == now + 10.0

        wait_until(entered_backoff, timeout=3.0)
        assert not _read_harness(app, key).running
        if interruption == "restart-returned":
            now += 11.0
            app._harnesses.reconcile()
            wait_until(lambda: harness._records[key].completed_start is not None, timeout=3.0)
            process = launcher.launches[-1][2]
            assert process.running and _read_harness(app, key).starting
            with pytest.raises(DaemonRequestError):
                destroy_agent(app, "worker")
            assert sentinel.is_file() and process.running
            app._harnesses.reconcile()
            assert _read_harness(app, key).running

    assert destroy_agent(app, "worker")["destroyed"]
    assert not process.running and not sentinel.exists()
    assert _read_harness(app, key) is None
    now += 11.0
    launches = len(launcher.launches)
    assert app._harnesses.reconcile() == 0
    assert len(launcher.launches) == launches


@pytest.mark.parametrize(("phase", "desired"), [
    ("timed-out", False), ("timed-out", True), ("starting", True),
    ("removed", False), ("removed", True), ("other-agent", True),
    ("timed-out-removed", False), ("timed-out-removed", True),
])
def test_destroy_waits_for_inflight_start(real_rig, monkeypatch, phase, desired):
    import subprocess
    import sys
    from threading import Event

    from tests.daemon.cells.actor.actor_support import wait_until

    app, launcher = real_rig
    client = app._harnesses
    harness = client.actor
    monkeypatch.setattr(harness, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
    now = 100.0
    monkeypatch.setattr(harness, "_clock", lambda: now)
    monkeypatch.setattr(harness, "_restart_backoff_seconds", 10.0)
    app.handle("agent.create", {"name": "worker"})
    workspace = Path(app.agents.resolve_workspace_path("worker"))
    sentinel = workspace / "retained"
    sentinel.touch()
    actor = "neighbor" if phase == "other-agent" else "worker"
    if actor == "neighbor":
        app.handle("agent.create", {"name": actor})
        same_label = HarnessLaunchSpec("claude", "worker", True, member="helper", cwd=app.test_workspace)
        assert client.start(same_label)
        app.desired_state.upsert_harness(same_label)
    spec = HarnessLaunchSpec("pi", actor, True, member="helper", cwd=app.test_workspace)
    key = "pi:helper"
    assert client.start(spec)
    if desired and phase != "other-agent":
        app.desired_state.upsert_harness(spec)
    launcher.launches[-1][2].stop()

    def entered_backoff():
        client.reconcile()
        return harness._records[key].restart_after == now + 10.0

    wait_until(entered_backoff, timeout=3)
    launched, release = Event(), Event()
    start = launcher.start
    timeout = 0.2 if phase.startswith("timed-out") else 60.0
    monkeypatch.setattr(harness, "_start_timeout_seconds", timeout)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        def held_start(launch_spec):
            process = start(launch_spec)
            process.pid = child.pid

            def stop():
                child.terminate()
                child.wait(timeout=3)
                process.running = False

            process.stop = stop
            launched.set()
            assert release.wait(10)
            return process

        monkeypatch.setattr(launcher, "start", held_start)
        now += 11.0
        client.reconcile()
        assert launched.wait(3)
        if phase.startswith("timed-out"):
            wait_until(lambda: not _read_harness(app, key).starting, timeout=3)
        else:
            assert _read_harness(app, key).starting
        if phase.endswith("removed"):
            assert client.remove("pi", "worker", "helper")
            assert _read_harness(app, key) is None
        assert bool(app.desired_state.load().harnesses) is desired
        assert child.poll() is None
        if phase == "other-agent":
            assert _read_harness(app, "claude:helper").running
            assert destroy_agent(app, "worker")["destroyed"]
            assert _read_harness(app, "claude:helper") is None
            assert not sentinel.exists() and child.poll() is None
            assert client.remove("pi", "neighbor", "helper")
            release.set()
            wait_until(lambda: child.poll() is not None and not harness._start_inflight, timeout=3)
            return

        with pytest.raises(DaemonRequestError) as failure:
            destroy_agent(app, "worker")
        assert failure.value.code == "LIFECYCLE_OPERATION_UNSETTLED"
        assert sentinel.is_file() and child.poll() is None
        assert app.agents.find_destroy_plan("worker")[0].step == "1"

        release.set()
        if phase == "starting":
            wait_until(lambda: harness._records[key].completed_start is not None, timeout=3)
            client.reconcile()
        else:
            wait_until(lambda: child.poll() is not None and not harness._start_inflight, timeout=3)
        assert destroy_agent(app, "worker")["destroyed"]
        assert child.poll() is not None and not sentinel.exists()
    finally:
        release.set()
        if child.poll() is None:
            child.kill()
        child.wait(timeout=3)


@pytest.mark.parametrize("restart", ["failed", "succeeded"])
@pytest.mark.parametrize("command", [
    "agent.stop", "member-removal", "changed-start", "managed-start", "failed-removal", "failed-ensure",
])
def test_returned_restart_is_released_by_the_next_command(real_rig, monkeypatch, command, restart):
    from mobe.core.app.lifecycle_manager import LifecycleOperation
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, RemoveHarnessCommand
    from mobe.core.runtime.ports import LifecycleMutationFailed
    from mobe.kernel import LifecycleMutationRequest
    from tests.daemon.cells.actor.actor_support import wait_until

    app, launcher = real_rig
    assert configure_cells(app, monkeypatch) is not None
    client = app._harnesses
    harness = client.actor
    monkeypatch.setattr(harness, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
    now = 100.0
    monkeypatch.setattr(harness, "_clock", lambda: now)
    monkeypatch.setattr(harness, "_restart_backoff_seconds", 10.0)
    app.handle("agent.create", {"name": "worker"})
    sentinel = Path(app.agents.resolve_workspace_path("worker")) / "retained"
    sentinel.touch()
    spec = bind_launch(
        app, HarnessLaunchSpec("pi", "worker", True, member="helper", cwd=app.test_workspace)
    )
    key = "pi:helper"
    assert client.start(spec)
    app.desired_state.upsert_harness(spec)
    launcher.launches[-1][2].stop()

    def entered_backoff():
        client.reconcile()
        return harness._records[key].restart_after == now + 10.0

    wait_until(entered_backoff, timeout=3)
    returned, stops = [], []
    start = launcher.start

    def restarted(launch_spec):
        if restart == "failed":
            raise RuntimeError("injected restart failure")
        process = start(launch_spec)
        stop = process.stop

        def counted_stop():
            stops.append(process)
            stop()

        process.stop = counted_stop
        returned.append(process)
        return process

    with monkeypatch.context() as fault:
        fault.setattr(launcher, "start", restarted)
        now += 11.0
        client.reconcile()
        wait_until(lambda: harness._records[key].completed_start is not None, timeout=3)
    assert len(returned) == (restart == "succeeded") and all(process.running for process in returned)
    assert len(harness._start_inflight) == 1 and harness.has_inflight_start("worker")

    if command == "agent.stop":
        assert app.handle("agent.stop", {"name": "worker"})["ok"]
    elif command == "member-removal":
        assert client.remove("pi", "worker", "helper")
    elif command == "changed-start":
        client.start(replace(spec, model="another-model"))
        client.reconcile()
    elif command == "managed-start":
        app._run_lifecycle_operation(LifecycleOperation.create("start-after-restart", app._lifecycle_spec(spec)))
        client.reconcile()
    else:
        payload = (RemoveHarnessCommand("overtaken", "pi", "worker", member="helper") if command == "failed-removal"
                   else EnsureHarnessCommand("overtaken", harness_launch_projection(spec)))
        request = LifecycleMutationRequest("overtaken", "overtaken:0", "overtaken", None, payload)
        failure = client.fail_lifecycle(request, "LIFECYCLE_OPERATION_TIMEOUT", "test deadline", 1)
        assert isinstance(failure, LifecycleMutationFailed)

    adopted = returned if command == "managed-start" else []
    wait_until(lambda: not harness._start_inflight and all(p.running is (p in adopted) for p in returned), timeout=3)
    assert stops == ([] if adopted else returned)
    if command in {"changed-start", "managed-start"}:
        assert _read_harness(app, key).running
        assert [p for _, _, p in launcher.launches if p.running] == [launcher.launches[-1][2]]
        assert len(launcher.launches) == (2 if command == "managed-start" else 2 + len(returned))
    else:
        assert _read_harness(app, key) is None
    assert destroy_agent(app, "worker")["destroyed"]
    assert stops == returned and not sentinel.exists()
    assert not any(process.running for _, _, process in launcher.launches)
    assert app.agents.find_destroy_plan("worker") is None


@pytest.mark.parametrize("launch", ["started", "adopted-restart", "exits-between"])
def test_failed_deletion_stop_keeps_the_record_of_a_desired_launch(real_rig, monkeypatch, launch):
    from mobe.core.app.lifecycle_manager import LifecycleOperation
    from mobe.core.app.terminals.connector import MemberTerminalConnector
    from tests.daemon.cells.actor.actor_support import wait_until

    app, launcher = real_rig
    assert configure_cells(app, monkeypatch) is not None
    client = app._harnesses
    harness = client.actor
    connector = MemberTerminalConnector(app, inbox=None, drain_member_turns=None)
    monkeypatch.setattr(harness, "_automatic_restore_allowed", connector.automatic_restore_allowed)
    monkeypatch.setattr(harness, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
    now = 100.0
    monkeypatch.setattr(harness, "_clock", lambda: now)
    monkeypatch.setattr(harness, "_restart_backoff_seconds", 10.0)
    app.handle("agent.create", {"name": "worker"})
    sentinel = Path(app.agents.resolve_workspace_path("worker")) / "retained"
    sentinel.touch()
    spec = bind_launch(
        app, HarnessLaunchSpec("pi", "worker", True, member="helper", cwd=app.test_workspace)
    )
    key = "pi:helper"

    def managed_start(operation_id):
        app._run_lifecycle_operation(LifecycleOperation.create(operation_id, app._lifecycle_spec(spec)))

    def exited():
        client.reconcile()
        return harness._records[key].restart_after == now + 10.0

    managed_start("first-start")
    if launch == "adopted-restart":
        launcher.launches[-1][2].stop()
        wait_until(exited, timeout=3)
        now += 11.0
        client.reconcile()
        wait_until(lambda: harness._records[key].completed_start is not None, timeout=3)
        managed_start("adopting-start")
    launches = len(launcher.launches)
    process = launcher.launches[-1][2]
    assert launches == (2 if launch == "adopted-restart" else 1)
    assert [row.member for row in app.desired_state.load().harnesses] == ["helper"]
    attempts = []

    def failing_stop():
        attempts.append(process)
        raise OSError("injected stop failure")

    with monkeypatch.context() as fault:
        fault.setattr(process, "stop", failing_stop)
        for _ in range(2):
            before = len(attempts)
            with pytest.raises(DaemonRequestError):
                destroy_agent(app, "worker")
            assert len(attempts) > before
            assert sentinel.is_file() and process.running
            assert _read_harness(app, key).running and not _read_harness(app, key).starting
            assert not app.desired_state.load().harnesses
            assert app.agents.find_destroy_plan("worker")[0].step == "1"
    if launch == "exits-between":
        harness._records[key].process.stop()
        wait_until(exited, timeout=3)
        now += 11.0
        client.reconcile()
        assert not _read_harness(app, key).starting and not harness._start_inflight
    assert destroy_agent(app, "worker")["destroyed"]
    assert _read_harness(app, key) is None
    assert not process.running and not sentinel.exists()
    assert len(launcher.launches) == launches
    assert app.agents.find_destroy_plan("worker") is None


def _detached_launch(real_rig, monkeypatch, home, **options):
    from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
    from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _lock

    app, launcher = real_rig
    monkeypatch.setattr(app._harnesses.actor, "_agent_identity", AgentIdentityProjectionView(app._agent_session_domains))
    call(app, "agent.create", {"name": "worker"})
    agent = app.agents.require("worker")
    workspace = Path(app.agents.resolve_workspace_path("worker"))
    sentinel = workspace / "workspace-file"
    sentinel.touch()
    spec = HarnessLaunchSpec("codex", agent.actor, False, member="helper", cwd=str(workspace))
    app.desired_state.upsert_harness(spec)
    assert _read_harness(app, "codex:helper") is None

    def never_acquire():
        pytest.fail("Terminal verification must not acquire or start a core")

    supervisor = PrivateCoreSupervisor(
        home, lock=_lock(), cleanup=lambda _: (),
        active_launch_rows=[{"agent_id": agent.agent_id, "member": spec.member}],
        **{"acquirer": never_acquire, **options},
    )
    monkeypatch.setattr(app, "_member_terminal_supervisor", supervisor, raising=False)
    return app, launcher, agent, spec, sentinel, supervisor


def _confirm(app, action, agent):
    preview = call(app, f"agent.{action}.preview", {"name": agent.actor})
    return call(app, f"agent.{action}", {"operationId": preview["operationId"]})


def _assert_paused(app, agent, spec, sentinel):
    assert sentinel.is_file() and app.desired_state.load().harnesses == (spec,)
    assert app.agents.find_destroy_plan(agent.agent_id)[0].step == "1"


@pytest.mark.parametrize(("action", "core"), [
    ("destroy", "absent"), ("destroy", "subscribed"), ("destroy", "stopped-core-retry"), ("reset", "absent"),
])
def test_detached_launch_needs_a_verified_core_state(real_rig, monkeypatch, tmp_path_factory, action, core):
    from uuid import uuid4

    from tests.daemon.terminals.fake_hc.server import FakeHcServer, _is_pipe, fake_hc_endpoint

    home = tmp_path_factory.mktemp("hc")
    endpoint = fake_hc_endpoint(home / "state" / "hc" / "core" / "hc.sock")
    app, launcher, agent, spec, sentinel, supervisor = _detached_launch(real_rig, monkeypatch, home)
    server = FakeHcServer(endpoint) if core != "absent" else None
    try:
        if server is not None:
            generation = uuid4()
            for role in ("app-server", "tui"):
                supervisor.ensure_running_and_run_terminal(
                    ["codex"], agent_id=agent.agent_id, member=spec.member, role=role,
                    spec_digest="digest", launch_id=generation,
                )
            assert supervisor.snapshot().running and supervisor._subscription is not None
            assert len(supervisor.snapshot().tracked_terminals) == 2
            monkeypatch.setattr(server, "emit_event", lambda *args, **kwargs: 0)

        if core == "stopped-core-retry":
            def interrupt_deactivation(operation):
                assert server.stopped and not supervisor.snapshot().running
                raise OSError("injected failure after the private core stopped")

            with monkeypatch.context() as fault:
                fault.setattr(app, "_run_lifecycle_operation", interrupt_deactivation)
                with pytest.raises(DaemonRequestError, match="deletion did not complete"):
                    _confirm(app, action, agent)
            _assert_paused(app, agent, spec, sentinel)
            if not _is_pipe(endpoint):
                endpoint.unlink(missing_ok=True)

        result = _confirm(app, action, agent)
        if server is not None:
            methods = [frame["method"] for frame in server.frames]
            assert methods.count("terminal.kill") == methods.count("terminal.rm") == 2
            assert "server.stop" in methods and server.stopped
        assert not launcher.launches and not app.desired_state.load().harnesses
        if action == "destroy":
            assert result["destroyed"] and not sentinel.exists()
            assert app.agents.find_destroy_plan(agent.agent_id) is None
        else:
            assert result["reset"] and sentinel.is_file()
            assert app.agents.require(agent.actor).entity_token == agent.entity_token
    finally:
        supervisor.close_for_daemon_shutdown()
        if server is not None:
            server.close()


def _leave_dead_socket(path):
    from tests.daemon.terminals.fake_hc.server import FakeHcServer

    server = FakeHcServer(path)
    kept = path.with_name("kept")
    kept.hardlink_to(path)
    server.close()
    kept.replace(path)
    assert path.is_socket()


def _run_member_pair(endpoint, agent, spec):
    from uuid import uuid4

    from mobe.core.app.terminals.client.rpc import HcClient
    from mobe.core.app.terminals.supervisor.naming import member_terminal_labels, member_terminal_name

    generation = uuid4().hex
    for role in ("app-server", "tui"):
        labels = member_terminal_labels(agent.agent_id, spec.member, role, "digest")
        HcClient(endpoint).terminal_run(
            ["codex"], name=member_terminal_name(agent.agent_id, spec.member, role),
            labels={**labels, "mobe.launch_id": generation},
        )


@pytest.mark.parametrize("left", ["core", "holder", "live-holder"])
def test_deletion_asks_a_restarted_service_about_leftover_sockets(real_rig, monkeypatch, tmp_path_factory, left):
    from tests.daemon.terminals.fake_hc.server import FakeHcServer

    home = tmp_path_factory.mktemp("hc")
    endpoint = home / "state" / "hc" / "core" / "hc.sock"
    servers = []

    def start(argv, env):
        assert argv[1:] == ("server", "start")
        endpoint.unlink(missing_ok=True)
        servers.append(FakeHcServer(endpoint))
        if left == "live-holder":
            _run_member_pair(endpoint, agent, spec)

    app, launcher, agent, spec, sentinel, supervisor = _detached_launch(
        real_rig, monkeypatch, home, acquirer=lambda: home / "hc", launcher=start,
    )
    _leave_dead_socket(endpoint if left == "core" else endpoint.with_name("hc.holder.deadbeef.sock"))
    try:
        assert _confirm(app, "destroy", agent)["destroyed"] is True
        assert not sentinel.exists() and app.agents.find_destroy_plan(agent.agent_id) is None
        (server,) = servers
        methods = [frame["method"] for frame in server.frames]
        ended = 2 if left == "live-holder" else 0
        assert methods.count("terminal.kill") == methods.count("terminal.rm") == ended
        assert not launcher.launches and not app.desired_state.load().harnesses
    finally:
        supervisor.close_for_daemon_shutdown()
        for server in servers:
            server.close()


@pytest.mark.parametrize(("service", "reached"), [
    ("denied", {"PermissionError"}),
    ("timeout", {"TimeoutError"}),
    ("silent", {"connected", ("hello", "failed")}),
    ("wrong-generation", {"connected", ("hello", "answered")}),
    ("no-binary", {"ConnectionRefusedError"}),
    ("not-started", {"ConnectionRefusedError", ("hello", "failed")}),
    ("unreadable-terminal", {"ConnectionRefusedError", ("hello", "answered"), ("terminal.list", "answered")}),
])
def test_deletion_refuses_a_service_it_cannot_verify(real_rig, monkeypatch, tmp_path_factory, service, reached):
    """Each case must meet its own fault on the client's real connection, then refuse.

    ``reached`` is what the client saw before the refusal, so a case that stops
    exercising its fault fails instead of passing for another reason.
    """
    from mobe.core.app.terminals.client import rpc
    from tests.daemon.terminals.fake_hc.server import FakeHcServer, _is_pipe, _listen, fake_hc_endpoint

    home = tmp_path_factory.mktemp("hc")
    raw_endpoint = home / "state" / "hc" / "core" / "hc.sock"
    endpoint = (
        fake_hc_endpoint(raw_endpoint)
        if service in {"denied", "timeout", "silent", "wrong-generation"}
        else raw_endpoint
    )
    connect = rpc.connect_foreign_local_ipc
    starts, servers, seen = [], [], set()

    class RecordingClient(rpc.HcClient):
        def _request(self, method, params, **options):
            try:
                value = super()._request(method, params, **options)
            except rpc.HcTransportError:
                seen.add((method, "failed"))
                raise
            seen.add((method, "answered"))
            return value

    def acquire():
        if service == "no-binary":
            raise OSError("injected acquisition failure")
        return home / "hc"

    def start(argv, env):
        starts.append(argv)
        if service == "unreadable-terminal":
            endpoint.unlink()
            servers.append(FakeHcServer(endpoint))
            _run_member_pair(endpoint, agent, spec)
            for terminal in servers[0]._terminals.values():
                terminal.labels.pop("mobe.spec_digest", None)

    app, launcher, agent, spec, sentinel, supervisor = _detached_launch(
        real_rig, monkeypatch, home, acquirer=acquire, launcher=start, startup_timeout=0.2,
        client_factory=lambda path: RecordingClient(path, timeout=0.3),
    )
    if service in {"denied", "timeout"}:
        servers.append(FakeHcServer(endpoint))
        _run_member_pair(endpoint, agent, spec)
    elif service == "silent":
        servers.append(_listen(endpoint))
    elif service == "wrong-generation":
        servers.append(FakeHcServer(endpoint, generation=2))
    else:
        _leave_dead_socket(endpoint)

    def connecting(path, timeout):
        try:
            if service == "denied":
                raise PermissionError("injected private endpoint refusal")
            if service == "timeout":
                raise TimeoutError("injected private endpoint timeout")
            stream = connect(path, timeout)
        except OSError as error:
            seen.add(type(error).__name__)
            raise
        seen.add("connected")
        return stream

    try:
        with monkeypatch.context() as fault:
            fault.setattr(rpc, "connect_foreign_local_ipc", connecting)
            seen.clear()
            with pytest.raises(DaemonRequestError, match="terminal service cannot be checked"):
                _confirm(app, "destroy", agent)
            met = set(seen)
        assert reached <= met, met
        if ("hello", "answered") not in reached:
            assert not {step for step in met if step[1] == "answered"}, met
        _assert_paused(app, agent, spec, sentinel)
        assert len(starts) == (service not in {"wrong-generation", "no-binary"})
        for server in servers:
            assert not {"terminal.kill", "terminal.rm", "server.stop"} & {
                frame["method"] for frame in getattr(server, "frames", ())
            }
            server.close()
        if not _is_pipe(endpoint):
            endpoint.unlink(missing_ok=True)
        assert _confirm(app, "destroy", agent)["destroyed"] is True
        assert not sentinel.exists() and not launcher.launches
    finally:
        supervisor.close_for_daemon_shutdown()
        for server in servers:
            server.close()


def _revoke_then_interrupt_cleanup(app, monkeypatch, name):
    def fail_cleanup(*args, **kwargs):
        raise OSError("synthetic cleanup I/O failure")

    with monkeypatch.context() as patch:
        patch.setattr(AgentHomeProvisioner, "cleanup", fail_cleanup)
        with pytest.raises(DaemonRequestError):
            destroy_agent(app, name)
    assert app.agents.get(name) is None
    assert app.agents.find_destroy_plan(name)[0].step == "4"


@pytest.mark.parametrize("interrupted", ["4", "5"])
def test_deletion_after_revocation_needs_no_routine_service(app, monkeypatch, interrupted):
    workspace = Path(app.agents.resolve_workspace_path("worker"))
    if interrupted == "4":
        _revoke_then_interrupt_cleanup(app, monkeypatch, "worker")
        assert workspace.is_dir()
    else:
        def fail_removal(plan):
            raise OSError("synthetic plan removal failure")

        with monkeypatch.context() as fault:
            fault.setattr(app.agents, "remove_destroy_plan", fail_removal)
            with pytest.raises(OSError, match="synthetic plan removal"):
                destroy_agent(app, "worker")
    assert app.agents.get("worker") is None
    assert app.agents.find_destroy_plan("worker")[0].step == interrupted

    with monkeypatch.context() as fault:
        fault.setattr(app, "_routine_service", None)
        preview = call(app, "agent.destroy.preview", {"name": "worker"})
        assert preview["routines"] == []
        assert call(app, "agent.destroy", {"operationId": preview["operationId"]})["destroyed"] is True
    assert app.agents.find_destroy_plan("worker") is None
    assert not workspace.exists()


def test_continued_preview_warns_about_unverified_files_after_revocation(app, monkeypatch):
    workspace = Path(app.agents.resolve_workspace_path("worker"))
    probe = workspace / "still-here.txt"
    probe.write_text("retained until confirmed\n", encoding="utf-8")
    _revoke_then_interrupt_cleanup(app, monkeypatch, "worker")
    assert probe.is_file()

    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    assert preview["workspace"]["exists"] is True
    assert preview["workspace"]["path"] == str(workspace)
    assert preview["workspace"]["files"] >= 1 or (
        preview["workspace"]["unreadableEntries"] >= 1 and "may still be deleted" in preview["summary"]
    )
    assert str(workspace) not in preview["summary"] and probe.name not in preview["summary"]
    result = call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert result["workspace"]["deleted"] is True
    assert result["workspace"].get("absent") is not True
    assert not probe.exists()


@pytest.mark.parametrize("category", ["unsafe-path", "wrong-owner", "unsafe-mode", "receipt-mismatch"])
def test_preview_says_when_a_live_folder_cannot_be_counted(app, monkeypatch, category):
    from mobe.identity import AgentHomeError

    workspace = Path(app.agents.resolve_workspace_path("worker"))
    (workspace / "still-here.txt").touch()

    def refuse(self, receipt):
        raise AgentHomeError(category, receipt.actor, "validate-agent-root")

    with monkeypatch.context() as fault:
        fault.setattr(AgentHomeProvisioner, "workspace_summary", refuse)
        preview = call(app, "agent.destroy.preview", {"name": "worker"})
        assert preview["workspace"] == {
            "path": str(workspace), "exists": True, "files": 0, "bytes": 0, "unreadableEntries": 1,
        }
        result = call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert result["workspace"] == {**preview["workspace"], "deleted": True}
    assert not workspace.exists()


@pytest.mark.parametrize("revoked", [False, True], ids=["live", "revoked"])
def test_preview_counts_no_files_only_for_an_absent_folder(app, monkeypatch, revoked):
    import shutil

    workspace = Path(app.agents.resolve_workspace_path("worker"))
    if revoked:
        _revoke_then_interrupt_cleanup(app, monkeypatch, "worker")
        workspace.parent.parent.chmod(0o600)
        try:
            hidden = call(app, "agent.destroy.preview", {"name": "worker"})
        finally:
            workspace.parent.parent.chmod(0o700)
        assert hidden["workspace"]["exists"] is True and hidden["workspace"]["unreadableEntries"] == 1
    shutil.rmtree(workspace.parent)
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    assert preview["workspace"] == {
        "path": str(workspace), "exists": False, "files": 0, "bytes": 0, "unreadableEntries": 0,
    }
    assert "may still be deleted" not in preview["summary"]
    result = call(app, "agent.destroy", {"operationId": preview["operationId"]})
    assert result["workspace"] == {**preview["workspace"], "deleted": True, "absent": True}


@pytest.mark.parametrize("folder", ["revoked", "unsafe-mode", "absent"])
def test_cli_confirmation_warns_that_unverified_files_may_be_deleted(app, monkeypatch, folder):
    import shutil

    from typer.testing import CliRunner

    from mobe.cli.commands.common import support
    from mobe.cli.commands.common.root import app as cli
    from mobe.cli.commands.common.services import get_services
    import mobe.cli.runtime.entry  # noqa: F401

    workspace = Path(app.agents.resolve_workspace_path("worker"))
    sentinel = workspace / "still-here.txt"
    sentinel.write_text("files", encoding="utf-8")
    if folder == "revoked":
        _revoke_then_interrupt_cleanup(app, monkeypatch, "worker")
    elif folder == "unsafe-mode":
        workspace.parent.chmod(0o755)
    else:
        shutil.rmtree(workspace.parent)
    preview = call(app, "agent.destroy.preview", {"name": "worker"})
    assert preview["workspace"]["files"] == 0
    assert preview["workspace"]["unreadableEntries"] == (folder != "absent")
    assert sentinel.is_file() is (folder != "absent")

    def request(method, params):
        if method == "agent.destroy.preview":
            assert params == {"name": "worker"}
            return preview
        assert method == "agent.destroy" and params == {"operationId": preview["operationId"]}
        return call(app, method, params)

    services = get_services()
    monkeypatch.setattr(services, "require_initialized_mobe_home", lambda: None)
    monkeypatch.setattr(services, "_stdin_isatty", lambda: True)
    monkeypatch.setattr(support, "_daemon_request", request)
    answer = CliRunner().invoke(cli, ["agent", "destroy", "worker"], input="y\n")
    assert answer.exit_code == 0, answer.output
    assert sentinel.exists() is (folder == "unsafe-mode")
    unknown = "文件数量未知，仍可能删除文件" in answer.output
    assert unknown is (folder != "absent")
    assert ("0 个文件、0 字节" in answer.output) is not unknown


@pytest.mark.parametrize("revoked", [False, True], ids=["live", "revoked"])
def test_agent_get_reuses_the_planned_directory_row(app, monkeypatch, revoked):
    call(app, "agent.rename", {"name": "worker", "displayName": "renamed"})
    agent = app.agents.require("worker")
    if revoked:
        _revoke_then_interrupt_cleanup(app, monkeypatch, agent.actor)
    else:
        _commit_test_destroy_plan(app, agent)
    row = next(row for row in call(app, "agent.list", {})["agents"] if row["agentId"] == agent.agent_id)
    assert row["status"] == "deleting"
    assert row["cwd"] is None
    for key in (agent.actor, agent.agent_id, agent.uri, agent.display_name):
        read = call(app, "agent.get", {"name": key})["agent"]
        assert normalized_agent_row(read) == normalized_agent_row(row)
