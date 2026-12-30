"""agent.start: the unified member start, in one request.

Decision record (S4 unified start, 2026-11-27 design; merged 2026-12-03)
- These cases moved here from ``test_start_inventory.py`` when the A8 survival
  tests and the unified-start tests together passed the per-file line limit.
  The enumeration, survival and registry cases stay in that file.
- One ``agent.start`` request runs the registered ``agent.create`` authority
  and the lifecycle launch for one harness member: a fresh headless start, an
  interactive launch, and the resume of a member that is recorded as stopped.
- A named member that was released is started as new (owner 2026-12-02): no
  session is kept for it and no handover notice is offered.
- A harness-related refusal reaches the caller as a neutral code plus
  ``data.harness`` (A8), so these tests assert the neutral spelling.
"""

from __future__ import annotations
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate

from uuid import uuid4

import pytest

from tests.support.members.model_binding import (
    MODEL, bind_launch, bound_session_root, child_environment, save_agent_model, select_model, write_bound_session,
)

from .enumeration import _wire_af_unix
from tests.support.providers.codex_login import codex_login as codex_login


@pytest.mark.parametrize(("error", "expected"), [
    ("acquisition", "TERMINAL_HOST_UNAVAILABLE"), ("generation", "TERMINAL_HOST_UNAVAILABLE"),
    ("transport", "TERMINAL_HOST_UNAVAILABLE"), ("rpc", "TERMINAL_HOST_UNAVAILABLE"),
    ("timeout", "TERMINAL_HOST_UNAVAILABLE"), ("os", "TERMINAL_HOST_UNAVAILABLE"),
    ("command", "TERMINAL_HOST_UNAVAILABLE"), ("path", "TERMINAL_SOCKET_PATH_TOO_LONG"),
    ("typed", "INTERACTIVE_KEY_CONNECTION_UNSUPPORTED"),
])
def test_interactive_launcher_failure_survives_real_io_and_wire(app, pinned_binary, error, expected, tmp_path, lifecycle_host):
    from subprocess import CalledProcessError
    from mobe.core.app.terminals import HcAcquisitionError, HcGenerationIncompatibleError, HcRpcError, HcSocketPathTooLongError, HcTransportError

    class TypedRefusal(RuntimeError):
        code = "INTERACTIVE_KEY_CONNECTION_UNSUPPORTED"

    errors = {"acquisition": HcAcquisitionError(), "generation": HcGenerationIncompatibleError(),
              "transport": HcTransportError(), "rpc": HcRpcError(1, "unavailable"),
              "timeout": RuntimeError(), "os": OSError(), "command": CalledProcessError(1, "test"),
              "path": HcSocketPathTooLongError(), "typed": TypedRefusal("typed refusal")}
    calls = []

    def fail(spec):
        calls.append(spec)
        raise errors[error]

    lifecycle_host(fail)
    response = _wire_af_unix(app, "agent.start", {"name": "worker", "harness": "claude", "cwd": str(tmp_path), "model": MODEL})
    assert calls and all(not attempt.headless for attempt in calls), response
    assert response["error"]["code"] == expected, response
    agent = app.agents.current("worker")
    assert agent.cwd == str(tmp_path) and agent.model == MODEL
    assert not app.desired_state.load().harnesses


@pytest.mark.parametrize('invalid', ['stored-approval', 'manifest', 'credential'])
def test_interactive_codex_admission_through_agent_start(app, pinned_binary, tmp_path, invalid):
    from mobe.core.app.application.actors.agent_start.preflight import check_codex_launch
    from mobe.core.app.plugins import manifest_path
    from mobe.kernel import DaemonRequestError, HarnessLaunchSpec

    work = tmp_path / 'work'
    work.mkdir()
    config = None
    if invalid == 'credential':
        source = tmp_path / 'source'
        source.mkdir()
        config = {'sources': [{'path': str(source), 'required': True}], 'discovery': 'explicit-only'}
    agent = app.agents.create('worker', harness_args={'codex': ['-a', 'never']} if invalid == 'stored-approval' else {}, config=config)
    if invalid != 'credential':
        save_agent_model(app, agent.actor, 'codex')
    if invalid == 'manifest':
        manifest = manifest_path(app.mobe_home)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text('not JSON')
    response = _wire_af_unix(app, 'agent.start', {'name': agent.actor, 'harness': 'codex', 'cwd': str(work)})
    error = response['error']
    assert error['code'] == {'stored-approval': 'HARNESS_ARGS_INVALID', 'manifest': 'INVALID_ARGUMENT',
                             'credential': 'MODEL_CONFIGURATION_INCOMPLETE'}[invalid], response
    if invalid == 'stored-approval':
        assert "'--ask-for-approval never'" in error['message'] and 'asks for approval with its own automatic mode' in error['message']
        assert 'mobe agent args clear worker codex' in error['message']
        assert app.agents.current(agent.actor).args_for('codex') == ('-a', 'never')
        row, = app.handle('agent.list', {})['agents']
        assert row['startupFailure']['code'] == 'HARNESS_ARGS_INVALID' and row['startupFailure']['message'] == error['message']
    if invalid == 'credential':
        receipt = app._agent_registry.ensure_home(agent.actor)
        spec = HarnessLaunchSpec('codex', agent.actor, False, cwd=str(work))
        with pytest.raises(DaemonRequestError) as refusal:
            check_codex_launch(app, spec, agent, receipt)
        assert refusal.value.code == 'HARNESS_CREDENTIAL_MISSING'
        assert refusal.value.data == {'harness': 'codex', 'lastError': 'missing'}
        assert 'provider login codex --actor worker' in str(refusal.value) and str(app.mobe_home) not in str(refusal.value)
        check_codex_launch(app, bind_launch(app, spec), agent, receipt)
    assert not app.desired_state.load().harnesses


@pytest.mark.parametrize(("harness", "effort", "expected_args"), [
    ("codex", "max", ("-c", 'model_reasoning_effort="max"')),
    ("claude", "low", ("--effort", "low")),
    ("agy", "medium", ("--effort", "medium")),
    ("codex", None, ()),
])
@pytest.mark.parametrize("legacy_row", [False, True], ids=["fresh", "legacy-no-command"])
def test_start_persists_launch_selection(
    app, lifecycle_host, tmp_path, monkeypatch, harness, effort, expected_args, legacy_row, codex_login,
):
    import shutil

    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    binary = str(tmp_path / harness)
    monkeypatch.setattr(shutil, "which", lambda name: binary)
    if legacy_row:
        app.agents.create("worker")
        app.desired_state.upsert_harness(HarnessLaunchSpec(
            harness, "worker", True, cwd=str(tmp_path), status="failed",
        ))
    attempts = []

    def launch(spec):
        attempts.append(spec)
        return _Process()

    lifecycle_host(launch)
    params = {"name": "worker", "harness": harness, "cwd": str(tmp_path)}
    if effort is not None:
        params["effort"] = effort
    if harness in {"claude", "codex"}:
        params["model"] = MODEL
    started = _wire_af_unix(app, "agent.start", params)
    assert started.get("result", {}).get("running") is True, started
    assert len(attempts) == 1
    stored, = app.desired_state.load().harnesses
    for spec in (attempts[0], stored):
        assert spec.harness == harness
        assert spec.command == (binary,)
        assert spec.args == expected_args
        assert spec.effort is None
        if harness in {"claude", "codex"}:
            assert spec.model_provider is None and spec.model == MODEL
            assert spec.model_binding == stored.model_binding and spec.model_binding is not None
    assert stored.status == "running"


def test_start_publishes_capabilities_in_agent_list(app, pinned_binary, lifecycle_host, tmp_path):
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    launcher = _Launcher()
    lifecycle_host(launcher.start)
    started = app.handle("agent.start", {
        "name": "worker", "harness": "pi", "cwd": str(tmp_path),
        "model": MODEL,
    })
    assert started["running"] and len(launcher.processes) == 1
    caps = app.agents.require("worker").capabilities
    assert caps == {
        **caps, "interactive": False, "harness": "pi", "provider": None,
        "model": MODEL, "tier": None, "proactive_send": True, "tool_injection": True,
    }
    assert isinstance(caps["updated_at_ms"], int)
    listed, = app.handle("agent.list", {})["agents"]
    assert listed["capabilities"] == caps


def test_interactive_start_refreshes_capabilities_for_same_agent(app, pinned_binary, lifecycle_host, tmp_path):
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    launcher = _Launcher()
    lifecycle_host(launcher.start)
    app.handle("agent.create", {"name": "worker"})
    agent = app.agents.require("worker")
    assert agent.capabilities == {}
    params = {"name": "worker", "harness": "claude", "cwd": str(tmp_path)}
    assert app.handle("agent.start", {**params, "model": MODEL})["running"]
    caps = app.agents.require("worker").capabilities
    assert caps["interactive"] is False
    assert caps["model"] == MODEL and caps["tier"] is None
    assert caps["harness"] == "claude"
    assert caps["tool_injection"] is True

    assert app.handle("agent.stop", {"name": "worker"})["ok"]
    select_model(app, {"name": "worker"}, "claude", "group/other")
    assert app.handle("agent.start", params)["running"]
    updated = app.agents.require("worker")
    assert updated.agent_id == agent.agent_id
    assert len(launcher.processes) == 2
    assert updated.capabilities["model"] == "group/other" and updated.capabilities["tier"] is None
    assert updated.capabilities["updated_at_ms"] >= caps["updated_at_ms"]


@pytest.mark.parametrize('ending', ['stop', 'program-ended'])
def test_default_interactive_member_handover(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch, ending):
    from dataclasses import replace
    from types import SimpleNamespace

    from mobe.core.app.terminals.connector import MemberTerminalConnector
    from mobe.core.runtime.harness import HarnessLauncher
    from mobe.core.runtime.harness.worker_channel import build_worker_channel
    from mobe.core.runtime.ports import TerminalEvidence
    from mobe.kernel import DaemonRequestError
    from tests.daemon.harnesses.actors.authority.support import _wait_for
    from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor

    supervisor = Supervisor()
    from mobe.core.app.terminals import members

    monkeypatch.setattr(app, '_member_terminal_supervisor', supervisor, raising=False)
    connector = MemberTerminalConnector(app, inbox=SimpleNamespace(has_pending_native_work=lambda _: False),
                                        drain_member_turns=lambda: None, supervisor_for=members.member_supervisor)

    def channel(spec):
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir)

    launcher = HarnessLauncher(interactive_connectors={'claude': connector}, worker_channel_factory=channel,
                               child_environment_factory=lambda spec, worker: child_environment(app, spec, worker),
                               python_delivery_gate=python_worker_delivery_gate)
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)
    try:
        started = app.handle('agent.start', {'name': 'worker', 'harness': 'claude', 'cwd': str(tmp_path), 'model': MODEL})
        argv, _ = supervisor.launches[0]
        native = argv[argv.index('--session-id') + 1]
        agent = app.agents.require('worker')
        row, = app.desired_state.load().harnesses
        assert started['running'] and started['sessionRef'] == row.session_ref == native
        reuse = dict(name='worker', existing='reuse', harness='pi')
        with pytest.raises(DaemonRequestError) as failure:
            app.handle('agent.create', reuse)
        assert failure.value.code == 'AGENT_ALREADY_RUNNING'
        assert len(supervisor.launches) == len(supervisor.rows) == 1

        if ending == 'stop':
            assert app.handle('agent.stop', {'name': 'worker'})['ok']
            assert not app.desired_state.load().harnesses
        else:
            observed, = supervisor.rows
            supervisor.rows = (replace(observed, evidence=TerminalEvidence.PROGRAM_ENDED),)

            def stopped():
                app._harnesses.reconcile()
                return app.desired_state.load().harnesses == (replace(row, status='stopped'),)

            _wait_for(stopped)
        reused = app.handle('agent.create', reuse)
        assert not supervisor.rows and len(supervisor.launches) == 1
        assert reused['created'] is False and reused['agent']['agentId'] == agent.agent_id
        notice = reused['harnessHandover']
        assert notice['previousHarness'] == 'claude' and notice['previousSessionId'] == native
        assert notice['contextCarriedOver'] is False
        assert (agent.last_harness, agent.last_session_id) == ('claude', native)
    finally:
        connector.close()


@pytest.mark.parametrize("target", ["worker", "editor"])
def test_stopped_member_is_confirmed_running_then_explicitly_stopped(app, lifecycle_host, tmp_path, target):
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    attempts = []

    def launch(spec):
        attempts.append(spec)
        return _Process()

    agent = app.agents.create("worker")
    for member in (target, "author"):
        (tmp_path / member).mkdir()
        (tmp_path / member / "claude").touch()
        row = HarnessLaunchSpec("claude", agent.actor, False, cwd=str(tmp_path), member=member,
                                args=("--verbose",), command=(str(tmp_path / member / "claude"),), status="stopped")
        app.desired_state.upsert_harness(bind_launch(app, row))
    lifecycle_host(launch)
    started = _wire_af_unix(app, "agent.start", {"name": agent.actor, "member": target})
    assert started.get("result", {}).get("running") is True, started
    assert attempts and attempts[0].command == (str(tmp_path / target / "claude"),)
    assert attempts[0].args == ("--verbose",)
    assert not attempts[0].headless
    assert {s.member: s.status for s in app.desired_state.load().harnesses} == {target: "running", "author": "stopped"}
    stopped = _wire_af_unix(app, "agent.stop", {"name": agent.actor})
    assert stopped.get("result", {}).get("ok"), stopped
    assert not app.desired_state.load().harnesses


@pytest.mark.parametrize("member", ["worker", "harness-2"])
def test_an_ended_agy_member_starts_again_with_its_session(app, pinned_binary, lifecycle_host, tmp_path, member):
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    attempts = []

    def launch(spec):
        attempts.append(spec)
        process = _Process()
        process.session_ref = spec.session_ref
        return process

    agent = app.agents.create("worker")
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "agy", agent.actor, False, cwd=str(tmp_path), member=member, command=("/worker/agy",),
        session_ref="mobe-session", status="stopped"))
    lifecycle_host(launch)
    request = {"name": agent.actor, "member": member}
    refused = _wire_af_unix(app, "agent.start", {**request, "sessionRef": "other"})
    assert "not agy" in refused["error"]["message"], refused
    started = _wire_af_unix(app, "agent.start", request)
    assert started.get("result", {}).get("running") is True, started
    assert [(spec.harness, spec.member, spec.session_ref) for spec in attempts] == [("agy", member, "mobe-session")]


@pytest.mark.parametrize("selection", ["same", "changed", "reapproved", "explicit-args", "implicit", "implicit-alias"])
@pytest.mark.parametrize("store_approval", [False, True])
def test_stopped_pi_approval_is_bound_to_its_directory(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch, record_property, selection, store_approval,
):
    import subprocess
    from time import monotonic_ns

    from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
    from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    owner = app.agents.create("worker", harness_args={"pi": ["--approve"]} if store_approval else {})
    old = tmp_path / "old"
    other = tmp_path / "other"
    for cwd in (old, other):
        cwd.mkdir()
        subprocess.run(["git", "init", "--quiet", str(cwd)], check=True)
    saved_cwd = old
    if selection == "implicit-alias":
        saved_cwd = tmp_path / "saved-workspace"
        saved_cwd.symlink_to(other, target_is_directory=True)
    stopped = HarnessLaunchSpec(
        "pi", owner.actor, True, member="editor", cwd=str(saved_cwd),
        args=("--offline", "--approve"), session_ref="retained", status="stopped",
    )
    stopped = bind_launch(app, stopped)
    for cwd in (old, other):
        write_bound_session(bound_session_root(app, stopped), "pi", stopped.session_ref, cwd, name=cwd.name)
    app.desired_state.upsert_harness(stopped)
    admissions = []
    attempts = []
    processes = []
    on_lifecycle = HarnessRuntimeActor._on_lifecycle

    def observe_lifecycle(self, request):
        if isinstance(request.payload, EnsureHarnessCommand):
            admissions.append((request.operation_id, request.attempt_token, monotonic_ns()))
        return on_lifecycle(self, request)

    class Process(_Process):
        session_ref = "retained"

    def launch(spec):
        attempts.append((spec, monotonic_ns()))
        process = Process()
        processes.append(process)
        return process

    monkeypatch.setattr(HarnessRuntimeActor, "_on_lifecycle", observe_lifecycle)
    lifecycle_host(launch)
    assert not admissions and not attempts
    cwd = old if selection in {"same", "implicit"} else other
    params = {"name": owner.actor, "member": "editor"}
    if not selection.startswith("implicit"):
        params["cwd"] = str(cwd)
    if selection == "reapproved":
        params["approve"] = True
    if selection == "explicit-args":
        params["args"] = ["--offline", "--approve"]
    requested_at = monotonic_ns()
    response = _wire_af_unix(app, "agent.start", params)
    returned_at = monotonic_ns()
    trace = [
        (operation, token, spec.name, spec.harness, spec.member, admitted_at - requested_at, launched_at - requested_at)
        for (operation, token, admitted_at), (spec, launched_at) in zip(admissions, attempts)
    ]
    record_property("pi_launch_trace_ns", repr(trace))
    record_property("pi_start_return_ns", returned_at - requested_at)
    assert len(admissions) == len(attempts) and attempts, (admissions, attempts)
    assert len({(operation, token) for operation, token, *_ in trace}) == 1, trace
    assert all(requested_at <= admitted < launched <= returned_at for (_, _, admitted), (_, launched)
               in zip(admissions, attempts, strict=True)), trace
    assert all(launched < next_admitted for (_, launched), (_, _, next_admitted)
               in zip(attempts, admissions[1:])), trace
    unapproved = selection in {"changed", "implicit-alias"}
    assert response.get("result", {}).get("sessionRef") == "retained", response
    assert len(attempts) == len(processes) == 1
    expected_args = ("--offline", "--no-approve") if unapproved else ("--offline", "--approve")
    assert {(spec.name, spec.harness, spec.member, spec.cwd, spec.args) for spec, _ in attempts} == {
        (owner.actor, "pi", "editor", str(cwd), expected_args),
    }
    assert app.agents.current(owner.actor).args_for("pi") == (("--approve",) if store_approval else ())


@pytest.mark.parametrize("failure", ["wrong-ref", "unready", "later-write", "later-generation"])
def test_strict_resume_failure_preserves_stopped_member_intent(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch, failure,
):
    from dataclasses import replace

    from mobe.core.app.lifecycle_manager import LifecycleOperation
    from mobe.kernel import HarnessLaunchSpec, ipc_errors
    from tests.daemon.harnesses.actors.authority.support import _Process

    owner = app.agents.create("worker")
    prior = bind_launch(app, HarnessLaunchSpec("pi", owner.actor, True, member="editor", cwd=str(tmp_path),
                                              args=("--offline",), session_ref="retained", status="stopped"))
    write_bound_session(bound_session_root(app, prior), "pi", prior.session_ref, tmp_path)
    later = replace(prior, args=("--offline", "--approve"))
    app.desired_state.upsert_harness(prior)
    apps = []
    replacement = []
    retrying = False

    class Process(_Process):
        session_ref = "retained"

    def launch(spec):
        process = Process()
        apps.append((spec, process))
        return process

    lifecycle_host(launch)
    port = app._harnesses
    real_wait = type(port).wait_ready
    real_refs = type(port).session_refs

    def wait_ready(self, *args, **kwargs):
        if failure == "unready" and not retrying:
            return False
        return real_wait(self, *args, **kwargs)

    def session_refs(self):
        refs = real_refs(self)
        if not retrying:
            if failure == "later-write":
                app.desired_state.remove_harness("pi", owner.actor, "editor")
                app.desired_state.upsert_harness(later)
                assert app.desired_state.load().harnesses == (later,)
            if failure == "later-generation" and not replacement:
                current = app.desired_state.load().harnesses[0]
                app._run_lifecycle_operation(LifecycleOperation.deactivate(
                    "replace-resume-stop", app._lifecycle_spec(current),
                ))
                target = app._lifecycle_spec(replace(later, status="running"))
                app._run_lifecycle_operation(LifecycleOperation.resume("replace-resume-start", target))
                replacement.append((
                    app.desired_state.load(), app._agent_registry.lifecycle_binding(target.actor),
                ))
            return {**refs, ("pi", owner.actor, "editor"): "wrong"}
        return refs

    monkeypatch.setattr(type(port), "wait_ready", wait_ready)
    monkeypatch.setattr(type(port), "session_refs", session_refs)
    params = {"name": owner.actor, "member": "editor"}
    response = _wire_af_unix(app, "agent.start", params)
    assert response.get("error", {}).get("code") == ipc_errors.STRICT_RESUME_FAILED, response
    assert response["error"]["data"]["established"] == (None if failure == "unready" else "wrong")
    assert app.agents.require(owner.actor).last_active_at_ms is None
    if failure == "later-generation":
        assert len(replacement) == 1 and len(apps) == 2
        observed, binding = replacement[0]
        current = app.desired_state.load()
        assert current.harnesses == observed.harnesses
        assert current.lifecycle_resources == observed.lifecycle_resources
        assert app._agent_registry.lifecycle_binding(app._lifecycle_spec(current.harnesses[0]).actor) == binding
        assert apps[0][1].stops == 1 and apps[1][1].running and apps[1][1].stops == 0
        return
    assert len(apps) == 1
    expected = later if failure == "later-write" else prior
    assert app.desired_state.load().harnesses == (expected,)
    assert apps[0][1].stops == 1
    retrying = True
    response = _wire_af_unix(app, "agent.start", params)
    assert response.get("result", {}).get("sessionRef") == prior.session_ref, response
    assert app.agents.require(owner.actor).last_active_at_ms is not None
    assert apps[-1][0].args == (expected.args if failure == "later-write" else (*prior.args, "--no-approve"))
    assert apps[-1][0].cwd == prior.cwd
    assert app.desired_state.load().harnesses[0].status == "running"


@pytest.mark.parametrize("later_write", [False, True], ids=["original-intent", "later-intent"])
@pytest.mark.parametrize("member", ["worker", "editor"], ids=["default-member", "named-member"])
def test_route_failure_undoes_resume_of_stopped_member_without_session_ref(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch, member, later_write,
):
    from dataclasses import replace
    from types import SimpleNamespace

    from mobe.core.app.lifecycle_manager.process import LifecycleProcessManager
    from mobe.core.app.lifecycle_manager.vocabulary import LifecycleStepFailed
    from mobe.kernel import HarnessLaunchSpec, ipc_errors
    from tests.daemon.harnesses.actors.authority.support import _Process

    agent = app.agents.create("worker", model="before")
    prior = HarnessLaunchSpec("pi", agent.actor, True, member=member, cwd=str(tmp_path),
                              args=("--offline",), status="stopped")
    prior = bind_launch(app, prior)
    later = replace(prior, args=("--offline", "--approve"))
    app.desired_state.upsert_harness(prior)
    launches = []
    route_states = []
    fail = True

    def launch(spec):
        process = _Process()
        launches.append((spec, process))
        return process

    def register_actor(_):
        if not launches or not fail:
            return SimpleNamespace(close=lambda: None)
        if not route_states:
            assert launches[0][1].running
            assert app.desired_state.load().harnesses[0].status == "running"
            if later_write:
                app.desired_state.remove_harness("pi", agent.actor, member)
                app.desired_state.upsert_harness(later)
            route_states.append(app.desired_state.load())
        raise RuntimeError("controlled managed route refusal")

    if member == agent.actor:
        perform = LifecycleProcessManager._perform

        def fail_managed_step(self, operation_id, ordinal, step, direction):
            if fail and step.name == "route.managed.ensure" and direction == "forward":
                try:
                    register_actor(step.spec.actor)
                except RuntimeError as error:
                    raise LifecycleStepFailed(str(error), code=ipc_errors.ROUTE_IO_FAILED) from error
            return perform(self, operation_id, ordinal, step, direction)

        monkeypatch.setattr(LifecycleProcessManager, "_perform", fail_managed_step)
    lifecycle_host(launch, register_actor=register_actor)
    params = {"name": agent.actor, "member": member, "model": MODEL}
    first = _wire_af_unix(app, "agent.start", params)
    assert first.get("error", {}).get("code") == ipc_errors.ROUTE_IO_FAILED, first
    assert route_states and launches[0][0].session_ref is None
    restored = app.desired_state.load()
    expected = later if later_write else prior
    assert (launches[0][1].stops, restored.harnesses) == (1, (expected,))
    if later_write:
        assert restored.lifecycle_resources == route_states[0].lifecycle_resources
    assert app.agents.current(agent.actor).entity_token == agent.entity_token
    assert app._agent_registry.lifecycle_binding(app._lifecycle_spec(prior).actor) is None, first
    fail = False
    retried = _wire_af_unix(app, "agent.start", {"name": agent.actor, "member": member})
    assert retried.get("result", {}).get("running"), (first, retried)
    assert launches[1][0].args == (expected.args if later_write else (*prior.args, "--no-approve"))


@pytest.mark.parametrize("concurrent", [False, True], ids=["bind-only", "later-write"])
def test_real_failed_resume_restores_the_agent_after_lifecycle_bind(app, pinned_binary, lifecycle_host, tmp_path, concurrent):
    from mobe.kernel import HarnessLaunchSpec

    agent = app.agents.create("worker", model="prior")
    prior = bind_launch(app, HarnessLaunchSpec("pi", agent.actor, False, cwd=str(tmp_path),
                                              session_ref="session-1", status="stopped"))
    app.desired_state.upsert_harness(prior)
    write_bound_session(bound_session_root(app, prior), "pi", prior.session_ref, tmp_path)
    before = app.agents.require(agent.actor)
    attempts = []

    def fail(spec):
        binding = app._agent_registry.lifecycle_binding(spec.name)
        attempts.append((binding["sessionId"], binding["runtime"]))
        if concurrent and len(attempts) == 1:
            app.agents.rename(before.actor, "newer-name")
        raise RuntimeError("controlled connector refusal")

    lifecycle_host(fail)
    response = _wire_af_unix(app, "agent.start", {"name": before.actor, "harness": "pi", "cwd": str(tmp_path), "model": MODEL, "sessionRef": "session-1"})
    assert attempts and set(attempts) == {("session-1", "interactive")}, response
    assert response["error"]["code"] == "TERMINAL_HOST_UNAVAILABLE", response
    current = app.agents.current(before.actor)
    if concurrent:
        assert response["error"]["data"]["restoreError"]["code"] == "RESUME_AGENT_RESTORE_FAILED"
        assert current.display_name == "newer-name"
        assert current.entity_token == before.entity_token
    else:
        assert "restoreError" not in (response["error"].get("data") or {}), response
        assert current == before


def test_a_start_without_session_runs_in_a_terminal(app, pinned_binary, lifecycle_host, tmp_path):
    from tests.daemon.harnesses.actors.authority.support import _Process

    modes = []

    def launch(spec):
        assert not spec.headless
        modes.append(app._agent_registry.lifecycle_binding(spec.name)["runtime"])
        return _Process()

    lifecycle_host(launch)
    started = _wire_af_unix(app, "agent.start", {"name": "worker", "harness": "claude", "cwd": str(tmp_path), "model": MODEL})
    assert started.get("result", {}).get("running") is True, started
    assert modes == ["interactive"]


@pytest.mark.parametrize("collision", ["start", "release", "stopped"])
def test_member_slot_rejects_another_agent(
    app, pinned_binary, lifecycle_host, tmp_path, collision,
):
    from mobe.core.app.lifecycle_manager import LifecycleOperation
    from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    owner = app.agents.create("first")
    other = app.agents.create("second")
    attempts = []

    def launch(spec):
        process = _Process()
        attempts.append((spec, process))
        return process

    def start(agent):
        return _wire_af_unix(app, "agent.start", {
            "name": agent.actor, "member": "editor", "harness": "pi", "cwd": str(tmp_path),
        })

    lifecycle_host(launch)
    registry = app._agent_registry
    spec = HarnessLaunchSpec("pi", owner.actor, True, member="editor", cwd=str(tmp_path), status="stopped")
    other_spec = HarnessLaunchSpec("pi", other.actor, True, member="editor", cwd=str(tmp_path))
    spec, other_spec = bind_launch(app, spec), bind_launch(app, other_spec)
    uri = app._lifecycle_spec(spec).actor
    other_uri = app._lifecycle_spec(other_spec).actor
    if collision == "stopped":
        app.desired_state.upsert_harness(spec)
    else:
        active = start(owner)
        assert active.get("result", {}).get("running"), active
    before = app.desired_state.load().harnesses
    binding = registry.lifecycle_binding(uri)
    other_before = app.agents.current(other.actor)
    for attempt in range(2):
        if collision == "release":
            operation = LifecycleOperation.deactivate(f"release-other-{attempt}", app._lifecycle_spec(other_spec))
            with pytest.raises(DaemonRequestError) as exc:
                app._run_lifecycle_operation(operation)
            assert exc.value.code == "AGENT_ALREADY_RUNNING"
        else:
            response = start(other)
            assert response.get("error", {}).get("code") == "AGENT_ALREADY_RUNNING", response
        assert app.desired_state.load().harnesses == before
        assert registry.lifecycle_binding(uri) == binding
        assert registry.lifecycle_binding(other_uri) is None
        assert app.agents.current(other.actor) == other_before
        assert len(attempts) == (0 if collision == "stopped" else 1)
        if attempts:
            assert attempts[0][1].running and attempts[0][1].stops == 0

    if collision == "stopped":
        assert start(owner).get("result", {}).get("running") is True
    else:
        operation = LifecycleOperation.deactivate("release-owner", app._lifecycle_spec(before[0]))
        app._run_lifecycle_operation(operation)
        assert attempts[0][1].stops == 1
        assert start(other).get("result", {}).get("running") is True
        assert app.desired_state.load().harnesses[0].name == other.actor


@pytest.mark.parametrize("registered", [False, True])
def test_member_slot_has_one_owner_during_start_and_after_delayed_release(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch, registered,
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from mobe.core.app.application.actors import agent_start
    from mobe.core.app.composition.events import DomainCommandError
    from mobe.core.runtime.agent.desired_state.documents import HarnessMemberOwnerConflict
    from mobe.core.runtime.harness.runtime.ports import (
        EnsureHarnessCommand, HarnessLaunchProjection, RemoveHarnessCommand,
    )
    from mobe.core.app.lifecycle_manager import LifecycleOperation
    from mobe.kernel import HarnessLaunchSpec, LifecycleMutationCompleted, LifecycleMutationRequest
    from tests.daemon.harnesses.actors.authority.support import _Process

    owner = app.agents.create("first")
    other = app.agents.create("second") if registered else None
    for agent in (owner,) if other is None else (owner, other):
        bind_launch(app, HarnessLaunchSpec("pi", agent.actor, member="editor"))
    other_name = app.agents.native_actor("second")
    launched = Event()
    unblock = Event()
    other_entered = Event()
    processes = []
    member_gate = agent_start.member_start_gate

    def observe_gate(application, member):
        gate = member_gate(application, member)
        if member == "editor" and gate.locked():
            other_entered.set()
        return gate

    def launch(spec):
        process = _Process()
        processes.append((spec, process))
        if spec.name == owner.actor:
            launched.set()
            assert unblock.wait(5)
        return process

    def start(name, **extra):
        return _wire_af_unix(app, "agent.start", {"name": name, "member": "editor", "harness": "pi", "cwd": str(tmp_path), **extra})

    def resource():
        return next(item for item in app.desired_state.load().lifecycle_resources
                    if item.resource_key == "harness:pi:editor")

    monkeypatch.setattr(agent_start, "member_start_gate", observe_gate)
    lifecycle_host(launch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(start, owner.actor)
        try:
            assert launched.wait(5)
            second = pool.submit(start, other_name, **({} if registered else {"model": MODEL}))
            assert other_entered.wait(5)
            assert app.desired_state.load().harnesses == ()
            old = resource()
            assert old.active and old.payload["name"] == owner.actor
            competing = LifecycleMutationRequest(
                "competing-member", "competing-member", "competing-member", None,
                EnsureHarnessCommand("competing-member", HarnessLaunchProjection(
                    "pi", other_name, True, member="editor",
                )),
            )
            with pytest.raises(HarnessMemberOwnerConflict):
                app.desired_state.apply_harness_lifecycle(competing)
            assert resource() == old
        finally:
            unblock.set()
        first_response = first.result(timeout=10)
        second_response = second.result(timeout=10)
    assert first_response.get("result", {}).get("running") is True, first_response
    assert second_response.get("error", {}).get("code") == "AGENT_ALREADY_RUNNING", second_response
    first_row, = app.desired_state.load().harnesses
    assert first_row.name == owner.actor and len(processes) == 1
    assert resource().resource_token == old.resource_token
    assert processes[0][1].running and processes[0][1].stops == 0
    assert app.agents.current(other_name) == other
    if not registered:
        assert {row.agent_id for row in app.desired_state.load().model_bindings} == {owner.agent_id}
        assert start(other_name).get("error", {}).get("code") == "AGENT_ALREADY_RUNNING" and app.agents.current(other_name) is None
    first_target = app._lifecycle_spec(first_row)
    release = LifecycleOperation.deactivate("transfer-member-slot", first_target)
    app._run_lifecycle_operation(release)
    assert processes[0][1].stops == 1
    if not registered:
        app.agents.create("second")
        bind_launch(app, HarnessLaunchSpec("pi", other_name, member="editor"))
    accepted = start(other_name)
    assert accepted.get("result", {}).get("running") is True, accepted
    new = resource()
    assert new.active and new.resource_token != old.resource_token
    new_row, = app.desired_state.load().harnesses
    new_uri = app._lifecycle_spec(new_row).actor
    binding = app._agent_registry.lifecycle_binding(new_uri)
    assert binding and new_row.name == other_name and app._agent_registry.lifecycle_binding(first_target.actor) is None

    stale = LifecycleMutationRequest("delayed-member-release", "delayed-member-release", "delayed-member-release", old.resource_token,
                                     RemoveHarnessCommand("delayed-member-release", "pi", owner.actor, member="editor"))
    app._run_lifecycle_operation(release)
    for _ in range(2):
        with pytest.raises(DomainCommandError) as err:
            app._harnesses.call(stale, LifecycleMutationCompleted, timeout=5)
        assert err.value.code == "AGENT_ALREADY_RUNNING" and resource() == new and app.desired_state.load().harnesses == (new_row,)
        assert app._agent_registry.lifecycle_binding(new_uri) == binding and processes[-1][1].running and processes[-1][1].stops == 0


def test_two_active_members_survive_selective_release_and_generation_replay(
    app, pinned_binary, lifecycle_host, tmp_path, monkeypatch
):
    from dataclasses import replace

    from mobe.core.app.lifecycle_manager import LifecycleOperation
    from mobe.identity import BindAgentCommand, ReleaseAgentCommand
    from mobe.kernel import HarnessLaunchSpec, LifecycleMutationCompleted, LifecycleMutationRequest
    from tests.daemon.harnesses.actors.authority.support import _Process

    agent = app.agents.create("worker")
    app.agents.record_session(agent.actor, harness="claude", session_id="parent-history")
    launches = {"author": [], "editor": []}
    seeded = {}
    for member in launches:
        cwd = tmp_path / member
        cwd.mkdir()
        row = bind_launch(app, HarnessLaunchSpec("pi", agent.actor, False, member=member, cwd=str(cwd), session_ref=f"{member}-session", status="stopped"))
        write_bound_session(bound_session_root(app, row), "pi", f"{member}-session", cwd)
        seeded[member] = row

    class Process(_Process):
        session_ref: str

    def launch(spec):
        process = Process()
        process.session_ref = spec.session_ref or f"fresh-{spec.member}"
        launches[spec.member].append((spec, process))
        return process

    lifecycle_host(launch)
    domains = app._agent_session_domains
    registry = app._agent_registry

    def start(member, **params):
        response = _wire_af_unix(app, "agent.start", {
            "name": agent.actor, "member": member, "harness": "pi",
            "cwd": str(tmp_path / member), **params,
        })
        assert response.get("result", {}).get("running") is True, response
        assert "harnessHandover" not in response["result"]
        return response["result"]

    def rows():
        return {spec.member: spec for spec in app.desired_state.load().harnesses}

    def observed(member):
        uri = app._lifecycle_spec(rows()[member]).actor
        binding = registry.lifecycle_binding(uri)
        assert binding and binding["actor"] == uri
        token, active = registry._db.execute(
            "SELECT resource_token, active FROM lifecycle_resources WHERE resource_key = ?", (f"binding:{uri}",),
        ).fetchone()
        assert active and token
        key = domains.agent.read_binding_key(uri)
        assert key[0] > 0
        ref = app._harnesses.session_refs()[("pi", agent.actor, member)]
        spec, process = launches[member][-1]
        assert process.running and process.stops == 0 and rows()[member].status == "running"
        return token, key, binding["sessionId"], ref, id(process), len(launches[member])

    def deactivate(operation):
        selected = app._lifecycle_spec(rows()["editor"])
        target = replace(selected, expected_entity_token=agent.entity_token)
        app._run_lifecycle_operation(LifecycleOperation.deactivate(operation, target))
        assert registry.lifecycle_binding(target.actor) is None and launches["editor"][-1][1].stops == 1 and observed("author") == sibling
        return target.actor

    app.desired_state.upsert_harness(seeded["author"])
    app.desired_state.upsert_harness(seeded["editor"])
    assert start("author", sessionRef="author-session")["sessionRef"] == "author-session" and rows()["editor"].status == "stopped"
    assert start("editor")["sessionRef"] == "editor-session"
    for member in launches:
        assert launches[member][-1][0].session_ref == f"{member}-session"
    sibling, previous = observed("author"), observed("editor")
    assert previous[0] != sibling[0] and sibling[2:4] == ("author-session", "author-session")
    editor_uri = deactivate("stop-editor")
    assert "editor" not in rows()
    refused = _wire_af_unix(app, "agent.start", {"name": agent.actor, "member": "editor", "harness": "pi", "cwd": str(tmp_path / "editor"), "sessionRef": "editor-session"})
    assert refused["error"]["code"] == "MODEL_RESUME_MISMATCH", refused
    app.desired_state.upsert_harness(seeded["editor"])
    assert start("editor", sessionRef="editor-session")["sessionRef"] == "editor-session"
    assert launches["editor"][-1][0].session_ref == "editor-session"
    resumed = observed("editor")
    assert resumed[0] != previous[0] and resumed[1][0] > previous[1][0]
    assert observed("author") == sibling

    for payload in (
        ReleaseAgentCommand("lifecycle:old-editor:compensation:0", editor_uri),
        BindAgentCommand("lifecycle:old-editor:compensation:1", editor_uri, "pi", "interactive", "editor-session"),
    ):
        correlation = payload.correlation_id
        attempt = correlation.removeprefix("lifecycle:")
        stale = LifecycleMutationRequest(
            correlation, attempt, "old-editor", previous[0], payload, expected_entity_token=agent.entity_token,
        )
        for _ in range(2):
            completion = domains.call_agent(stale, LifecycleMutationCompleted)
            assert not completion.provenance.changed
            assert observed("editor") == resumed
            assert observed("author") == sibling

    deactivate("release-editor")
    assert "editor" not in rows()
    fresh_receipt = start("editor")
    assert fresh_receipt["sessionRef"] == rows()["editor"].session_ref == "fresh-editor"
    assert launches["editor"][-1][0].session_ref is None
    fresh = observed("editor")
    assert fresh[0] != resumed[0] and fresh[2:4] == (None, "fresh-editor")
    assert observed("author") == sibling
    assert app.agents.current(agent.actor).last_session_id == "parent-history"
    assert [item.entity_token for item in app.agents.list()] == [agent.entity_token]


@pytest.mark.parametrize('incumbent', ['seeded', 'live', 'other-thread', 'new-revision', 'unknown-launch'])
def test_immediate_codex_resume_after_member_exit(app, pinned_binary, tmp_path, monkeypatch, lifecycle_host, incumbent):
    from types import SimpleNamespace
    from mobe.core.app.terminals import members
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process
    from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor

    monkeypatch.setattr(app, '_clock', lambda: 100.0)
    monkeypatch.setenv('HOME', str(tmp_path))
    agent = app.agents.create('writer')
    ref = 'a1767222-6c0d-48ca-8a52-9a20e27bf478'
    row = bind_launch(app, HarnessLaunchSpec('codex', agent.actor, False, member='editor',
                                           cwd=str(tmp_path), session_ref=ref))
    write_bound_session(bound_session_root(app, row), 'codex', ref, tmp_path)
    app.desired_state.upsert_harness(row)
    app._seed_agent_bindings()
    uri = app._lifecycle_spec(row).actor
    liveness = app._agent_liveness
    original = liveness.live_binding(uri)
    assert original is not None and original.session_id == ref
    if incumbent in {'new-revision', 'other-thread'}:
        liveness.release(uri)
        liveness.bind(uri, harness='codex', runtime='interactive', session_id=ref if incumbent == 'new-revision' else 'other')
    if incumbent == 'unknown-launch':
        app.desired_state.remove_harness(row.harness, row.name, row.member)
        app.desired_state.upsert_harness(row)
    before = liveness.binding(uri)
    if incumbent == 'live':
        monkeypatch.setattr(app, '_member_terminal_supervisor', Supervisor(), raising=False)
        monkeypatch.setattr(members, 'reconcile_snapshot', lambda *_: SimpleNamespace(action='adopt', observed_ref='t1'))
        assert members.restore_member(app, app.desired_state.load(), row)
    else:
        assert members.shelve_member_launch(app, row, members.launch_resource_token(app.desired_state.load(), row))

    launches = []

    def launch(spec):
        process = _Process()
        process.session_ref = spec.session_ref
        launches.append(spec)
        return process

    lifecycle_host(launch)
    response = _wire_af_unix(app, 'agent.start', {'name': row.name, 'member': row.member, 'harness': row.harness,
        'cwd': row.cwd, 'sessionRef': ref})
    if incumbent == 'seeded':
        assert response.get('result', {}).get('sessionRef') == ref, response
        assert [spec.session_ref for spec in launches] == [ref]
    else:
        assert response.get('error', {}).get('code') == 'AGENT_ALREADY_RUNNING', response
        assert liveness.binding(uri) == before and not launches


def test_immediate_codex_resume_after_fresh_launch(app, pinned_binary, tmp_path, monkeypatch, lifecycle_host):
    from types import SimpleNamespace
    from mobe.core.app.terminals import members
    from mobe.core.app.terminals.connector.codex import CodexMemberProcess
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    monkeypatch.setattr(app, '_clock', lambda: 100.0)
    monkeypatch.setenv('HOME', str(tmp_path))
    agent = app.agents.create('writer')
    ref = '87d14307-89eb-4bcf-80d2-79a87ca63055'
    launched = []

    def launch(spec):
        state = app.desired_state.load()
        token = members.launch_resource_token(state, spec)
        binding = members.member_launch_binding(app, state, spec, token)
        process = _Process()
        process.session_ref = ref
        launched.append((process, token, binding))
        return process

    from mobe.core.app.terminals.connector import MemberTerminalConnector

    connector = MemberTerminalConnector(app, inbox=None, drain_member_turns=lambda: None)
    lifecycle_host(launch, automatic_restore_allowed=connector.automatic_restore_allowed)
    bind_launch(app, HarnessLaunchSpec('codex', agent.actor, member='editor'))
    params = {'name': agent.actor, 'member': 'editor', 'harness': 'codex', 'cwd': str(tmp_path)}
    first = _wire_af_unix(app, 'agent.start', params)
    assert first.get('result', {}).get('sessionRef') == ref, first
    process, token, binding = launched[0]
    assert binding is not None and binding.session_id is None
    row, = app.desired_state.load().harnesses
    write_bound_session(bound_session_root(app, row), 'codex', ref, tmp_path)
    assert app._agent_liveness.live_binding(binding.actor) == binding
    process.running = False
    ended = SimpleNamespace(spec=row, token=token, connector=SimpleNamespace(app=app), launch_binding=binding)
    assert CodexMemberProcess._shelve(ended)
    app._harnesses.reconcile()
    resumed = _wire_af_unix(app, 'agent.start', {**params, 'sessionRef': ref})
    assert resumed.get('result', {}).get('sessionRef') == ref, resumed
    assert len(launched) == 2
