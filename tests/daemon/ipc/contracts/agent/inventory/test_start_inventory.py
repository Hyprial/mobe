"""agent.start: the forward-launch enumeration, survival and real producer.

``USER_AGENT_IMMUTABLE`` and ``LOCAL_OPERATOR_REQUIRED`` guard the call
before the start walk, at catalog dispatch and communication admission.

Decision record (A8, 2026-12-03; owner approved)
- Two reachable codes are the neutral harness failures (``HARNESS_CREDENTIAL_MISSING``,
  ``HARNESS_LAUNCH_UNTRUSTED``).  ``agent.start`` is the only method that declares
  them, and it is where the requested harness is attached as ``data.harness``:
  the lifecycle result carries a bare code, so the ``agent.start`` orchestration
  is the one place that knows both the code and the harness.  The survival
  check therefore expects ``{"harness": ...}`` for exactly these two codes on the
  registry and IPC entries of ``agent.start``, and still expects no data for
  every other code.  The internal start funnel keeps the bare code: it declares
  nothing and attaches no harness.

Decision record (S9 layer C/E, 2026-12-09)
- ``lifecycle.start`` and the ``replaceInteractive`` switch are gone from the
  wire.  The survival check drives the internal funnel
  ``_ipc_lifecycle_start`` in their place, and the switch-compensation test is
  deleted with ``_compensate_replace``.
"""

from __future__ import annotations
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from pathlib import Path

import pytest

from tests.support.members.model_binding import MODEL, bind_launch, save_agent_model
from tests.support.restore_round import empty_terminal_host, restore_harnesses
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors

from .enumeration import (
    _START_METHOD,
    _START_MODEL_SAVE_ONLY_CODES,
    _TerminalManager,
    _declared_codes,
    _desired_harness,
    _inventory_reachable,
    _wire_af_unix,
)
from tests.support.runtime._tmp import short_tmp_path as short_tmp_path
from tests.support.providers.codex_login import codex_login as codex_login

_NEUTRAL_HARNESS_CODES = frozenset(
    {"HARNESS_CREDENTIAL_MISSING", "HARNESS_LAUNCH_UNTRUSTED"}
)


def test_agent_start_rejects_stale_directory_fence_before_launch(app):
    agent = app.agents.create("fenced")
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.start",
            {
                "name": agent.actor,
                "harness": "claude",
                "expectedAgent": {"uri": agent.uri, "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedCwd": "/stale/path",
                "expectedStopped": True,
            },
        )
    assert refused.value.code == "AGENT_VERSION_CONFLICT"
    assert not app.desired_state.load().harnesses


def test_agent_start_rejects_incarnation_and_running_fences_before_launch(app):
    from mobe.kernel import HarnessLaunchSpec

    agent = app.agents.create("fenced-running")
    app.desired_state.upsert_harness(HarnessLaunchSpec("claude", agent.actor, True, status="running"))
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.start",
            {
                "name": agent.actor,
                "harness": "claude",
                "expectedAgent": {"uri": "stale-uri", "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedStopped": True,
            },
        )
    assert refused.value.code == "AGENT_VERSION_CONFLICT"


def test_agent_start_rejects_running_member_with_stopped_fence(app):
    from mobe.kernel import HarnessLaunchSpec

    agent = app.agents.create("fenced-running-member")
    app.desired_state.upsert_harness(HarnessLaunchSpec("claude", agent.actor, True, status="running"))
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.start",
            {
                "name": agent.actor,
                "harness": "claude",
                "expectedAgent": {"uri": agent.uri, "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedStopped": True,
            },
        )
    assert refused.value.code == "AGENT_ALREADY_RUNNING"


def test_agent_start_rejects_failed_member_with_stopped_fence(app):
    from mobe.kernel import HarnessLaunchSpec

    agent = app.agents.create("fenced-failed-member")
    app.desired_state.upsert_harness(HarnessLaunchSpec("claude", agent.actor, True, status="failed"))
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.start",
            {
                "name": agent.actor,
                "harness": "claude",
                "expectedAgent": {"uri": agent.uri, "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedStopped": True,
            },
        )
    assert refused.value.code == "AGENT_VERSION_CONFLICT"


def test_agent_create_rejects_missing_fenced_agent_before_mutation(app):
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.create",
            {
                "name": "missing-fenced-agent",
                "existing": "reuse",
                "expectedAgent": {"uri": "a.stale", "actor": "a.stale", "createdAtMs": 1},
                "expectedCwd": "/stale/path",
                "expectedStopped": True,
            },
        )
    assert refused.value.code == "AGENT_NOT_FOUND"
    assert app.agents.get("missing-fenced-agent") is None


def test_agent_create_rejects_expected_identity_drift(app):
    agent = app.agents.create("fenced-create-drift")
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.create",
            {
                "name": agent.actor,
                "existing": "reuse",
                "harness": "claude",
                "expectedAgent": {"uri": "agent:stale", "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedCwd": agent.cwd,
            },
        )
    assert refused.value.code == "AGENT_VERSION_CONFLICT"


def test_agent_create_rejects_expected_cwd_drift(app):
    agent = app.agents.create("fenced-create-cwd")
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.create",
            {
                "name": agent.actor,
                "existing": "reuse",
                "harness": "claude",
                "expectedAgent": {"uri": agent.uri, "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedCwd": "/stale/path",
            },
        )
    assert refused.value.code == "AGENT_VERSION_CONFLICT"


def test_agent_create_rejects_expected_stopped_drift(app):
    from mobe.kernel import HarnessLaunchSpec

    agent = app.agents.create("fenced-create-running")
    app.desired_state.upsert_harness(HarnessLaunchSpec("claude", agent.actor, True, status="running"))
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.create",
            {
                "name": agent.actor,
                "existing": "reuse",
                "harness": "claude",
                "expectedAgent": {"uri": agent.uri, "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedCwd": agent.cwd,
                "expectedStopped": True,
            },
        )
    assert refused.value.code == "AGENT_ALREADY_RUNNING"


def test_agent_create_compare_and_swap_conflict_is_reported(app, monkeypatch):
    agent = app.agents.create("fenced-create-cas")
    monkeypatch.setattr(app.agents, "compare_and_swap", lambda _expected, _replacement: False)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle(
            "agent.create",
            {
                "name": agent.actor,
                "existing": "reuse",
                "harness": "claude",
                "expectedAgent": {"uri": agent.uri, "actor": agent.actor, "createdAtMs": agent.created_at_ms},
                "expectedCwd": agent.cwd,
            },
        )
    assert refused.value.code == "AGENT_VERSION_CONFLICT"


@pytest.mark.parametrize('harness', ['pi', 'claude'])
def test_member_start_creates_and_routes_the_agent_identity(app, pinned_binary, lifecycle_host, tmp_path, harness):
    from contextlib import ExitStack

    from mobe.kernel import canonical_agent_uri
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    routes = []

    def register_actor(uri):
        routes.append(uri)
        return ExitStack()

    launcher = _Launcher()
    lifecycle_host(launcher.start, register_actor=register_actor)
    assert app.agents.get('foo') is None
    started = app.handle('agent.start', {'name': 'foo', 'harness': harness, 'cwd': str(tmp_path), 'model': MODEL})
    assert started['running'] and len(launcher.processes) == 1
    agent = app.agents.require('foo')
    assert routes == [agent.uri] == [canonical_agent_uri(app.owner, app.node_id, agent.agent_id)]
    assert agent.cwd == str(tmp_path) and agent.preferred_harness == harness
    assert (app.state_dir / 'agents.sqlite3').is_file()


def _wait_for_own_member(app, name):
    from mobe.core.app.terminals.members import live_terminal_digest
    from tests.daemon.harnesses.actors.authority.support import WAIT_TIMEOUT_SECONDS, _wait_for

    agent = app.agents.require(name)
    coordinator = app._cell_reconcile_coordinator
    assert coordinator is not None
    digest = live_terminal_digest(app, agent.agent_id, name)
    assert digest is not None

    def has_adopted_launch():
        snapshot = coordinator.snapshot(agent.cell_id)
        return snapshot is not None and any(
            row.name == agent.uri and row.admitting_work and row.active_digest == digest
            for row in snapshot.members
        )

    _wait_for(has_adopted_launch, WAIT_TIMEOUT_SECONDS)


def test_member_start_preserves_name_independently_of_harness(app, pinned_binary, lifecycle_host, tmp_path):
    from mobe.kernel import DaemonRequestError, canonical_agent_uri
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    launcher = _Launcher()
    lifecycle_host(launcher.start)
    app.handle('agent.create', {'name': 'pi-ds4'})
    original = app.agents.require('pi-ds4')
    assert original.uri == canonical_agent_uri(app.owner, app.node_id, original.agent_id)
    assert not hasattr(original, 'harness')
    for name, harness in [('pi-ds4', 'claude'), ('bar', 'pi')]:
        result = app.handle('agent.start', {'name': name, 'harness': harness, 'cwd': str(tmp_path), 'model': MODEL})
        assert result['running']
        binding = app._agent_liveness.binding(app.agents.require(name).uri)
        assert binding.harness == harness
        _wait_for_own_member(app, name)
    assert app.agents.require('pi-ds4').uri == original.uri
    other = app.agents.require('bar')
    assert other.agent_id != original.agent_id
    assert sorted(app.agents.local_actors()) == sorted([original.uri, canonical_agent_uri(app.owner, app.node_id, other.agent_id)])
    assert len(launcher.processes) == 2 and all(process.running for process in launcher.processes)
    with pytest.raises(DaemonRequestError) as failure:
        app.handle('agent.create', {'name': 'pi-ds4'})
    assert failure.value.code == 'AGENT_EXISTS'


def test_start_lists_activity_and_home_hints(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    monkeypatch.setattr(app._agent_registry, '_clock', lambda: 123_456)
    lifecycle_host(_Launcher().start)
    result = app.handle('agent.start', {'name': 'foo', 'harness': 'pi', 'cwd': str(tmp_path), 'model': MODEL})
    assert result['running']
    agent, = app.handle('agent.list', {})['agents']
    assert agent['lastActiveAtMs'] == 123_456
    assert agent['activityHints'] == {
        'createdAtMs': 123_456,
        'hasLastSessionId': False,
        'agentHomeMtimeMs': pytest.approx((app.state_dir / 'agents' / 'foo').stat().st_mtime_ns // 1_000_000, abs=1),
    }


@pytest.mark.parametrize('with_coordinator', [False, True])
def test_final_routine_removal_keeps_borrowed_agent_and_other_work(
    app, pinned_binary, lifecycle_host, tmp_path, with_coordinator,
):
    from tests.daemon.harnesses.actors.authority.support import _Launcher
    from tests.identity.agents.registry.entity.support import (
        add_bound_routine, enable_routine_coordinator, enable_routines,
    )

    launcher = _Launcher()
    lifecycle_host(launcher.start)
    enable_routines(app, app.state_dir)
    agent = app.agents.create('foo')
    other = app.agents.create('other')
    add_bound_routine(app, 'first', agent.actor)
    add_bound_routine(app, 'other-duty', other.actor)
    if with_coordinator:
        enable_routine_coordinator(app, app.state_dir)
    operator = f'user:{app.owner}'
    params = {'name': 'first', 'actor': operator, 'operationId': 'remove-first'}
    result = app.handle('routine.remove', params)
    assert result['removed'] is True
    if with_coordinator:
        assert app.handle('routine.remove', params) == result
    assert app.agents.require(agent.actor).entity_token == agent.entity_token
    assert app.handle('agent.list', {})['agentsWithoutRoutine'] == [agent.uri]
    remaining = app.handle('routine.list', {'actor': operator})['routines']
    assert [(row['name'], row['enabled']) for row in remaining] == [('other-duty', True)]

    started = app.handle('agent.start', {
        'name': agent.actor, 'harness': 'pi', 'cwd': str(tmp_path), 'model': MODEL,
    })
    assert started['ok'] and started['running']
    process, = launcher.processes
    assert process.running
    assert app.agents.require(agent.actor).entity_token == agent.entity_token
    assert app._agent_liveness.binding(agent.uri).harness == 'pi'
    if with_coordinator:
        add_bound_routine(app, 'first', other.actor)
        assert app.handle('routine.remove', params) == result
        assert app.handle('routine.status', {'actor': operator, 'name': 'first'})['actor'] == other.uri


def test_running_member_reports_the_incumbent_remedy(
    app, pinned_binary, lifecycle_host, tmp_path,
):
    from mobe.kernel import DaemonRequestError
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    launcher = _Launcher()
    lifecycle_host(launcher.start)
    params = {'name': 'foo', 'cwd': str(tmp_path)}
    assert app.handle('agent.start', {**params, 'harness': 'pi', 'model': MODEL})['running']
    uri = app.agents.require('foo').uri
    incumbent, = launcher.processes
    with pytest.raises(DaemonRequestError) as refused:
        app.handle('agent.start', {**params, 'harness': 'claude'})
    assert refused.value.code == 'AGENT_ALREADY_RUNNING'
    assert launcher.processes == [incumbent] and incumbent.running
    assert [row.harness for row in app.desired_state.load().harnesses] == ['pi']
    assert app._agent_liveness.binding(uri).harness == 'pi'
    assert 'mobe agent tui attach' in str(refused.value)


def test_a_running_jev_has_no_terminal_to_offer():
    from types import SimpleNamespace

    from mobe.core.app.application.actors.agent_start.preflight import _running_member_message
    from mobe.kernel import HarnessLaunchSpec

    row = {'name': 'foo', 'id': 'jev:foo', 'runtime': 'jev', 'running': True}
    message = _running_member_message(SimpleNamespace(), row, [HarnessLaunchSpec('jev', 'foo')])
    assert 'jev' in message and 'mobe agent stop foo' in message and 'not a name conflict' in message
    assert 'tui attach' not in message and 'headless' not in message


def test_member_refuses_duplicate_then_hands_over_after_stop(
    app, pinned_binary, lifecycle_host, tmp_path,
):
    from mobe.kernel import DaemonRequestError
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    launcher = _Launcher()
    lifecycle_host(launcher.start)
    params = {'name': 'foo', 'harness': 'pi', 'cwd': str(tmp_path), 'model': MODEL}
    assert app.handle('agent.start', params)['running']
    original = app.agents.require('foo')
    incumbent, = launcher.processes

    with pytest.raises(DaemonRequestError) as refused:
        app.handle('agent.start', params)
    assert refused.value.code == 'AGENT_ALREADY_RUNNING'
    assert launcher.processes == [incumbent] and incumbent.running

    assert app.handle('agent.stop', {'name': 'foo'})['ok']
    save_agent_model(app, 'foo', 'claude')
    started = app.handle('agent.start', {**params, 'harness': 'claude'})
    assert started['ok'] and started['running']
    assert not incumbent.running
    assert len(launcher.processes) == 2 and launcher.processes[1].running
    current = app.agents.require('foo')
    assert current.entity_token == original.entity_token
    assert current.created_at_ms == original.created_at_ms
    assert app.agents.local_actors() == (original.uri,) == (current.uri,)
    assert [spec.harness for spec in app.desired_state.load().harnesses] == ['claude']
    assert app._agent_liveness.binding(original.uri).harness == 'claude'
    handover = started['harnessHandover']
    assert app.agents.require(handover['actor']).uri == original.uri
    assert handover['previousHarness'] == 'pi' and handover['nextHarness'] == 'claude'


def test_only_one_connector_runs_for_an_agent_across_harness_changes(
    app, pinned_binary, lifecycle_host, tmp_path, codex_login,
):
    """S9 layer F3 (2026-12-09) deleted ``DesiredState.interactive_sessions``.

    The check that no interactive row was written went with the field.
    """
    from mobe.kernel import DaemonRequestError
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    launcher = _Launcher()
    lifecycle_host(launcher.start)
    params = {'name': 'foo', 'cwd': str(tmp_path)}
    app.handle('agent.create', {'name': 'foo'})
    original = app.agents.require('foo')
    for count, harness in enumerate(('claude', 'pi', 'codex', 'pi'), start=1):
        save_agent_model(app, 'foo', harness)
        started = app.handle('agent.start', {**params, 'harness': harness})
        assert started['running']
        incumbent = launcher.processes[-1]
        with pytest.raises(DaemonRequestError) as refused:
            app.handle('agent.start', {**params, 'harness': 'claude'})
        assert refused.value.code == 'AGENT_ALREADY_RUNNING'
        assert len(launcher.processes) == count
        assert incumbent.running and all(not process.running for process in launcher.processes[:-1])
        desired = app.desired_state.load()
        assert [(spec.harness, spec.headless) for spec in desired.harnesses] == [(harness, False)]
        row, = app._harnesses.status()
        assert row['running'] and row['runtime'] == harness
        assert app.agents.local_actors() == (original.uri,)
        assert app.agents.require('foo').entity_token == original.entity_token
        assert app.handle('agent.stop', {'name': 'foo'})['ok']
        assert not incumbent.running


def test_late_readiness_preserves_replacement_agent_activity(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    lifecycle_host(_Launcher().start)
    wait_ready = app._harnesses.wait_ready

    def replace_before_confirmation(*args, **kwargs):
        assert wait_ready(*args, **kwargs)
        original = app.agents.require('foo')
        assert app.agents.destroy('foo', expected_entity_token=original.entity_token)
        replacement = app.agents.create('foo')
        assert replacement.entity_token != original.entity_token
        return True

    monkeypatch.setattr(app._harnesses, 'wait_ready', replace_before_confirmation)
    result = app.handle('agent.start', {'name': 'foo', 'harness': 'pi', 'cwd': str(tmp_path), 'model': MODEL})
    assert result['running']
    agent, = app.handle('agent.list', {})['agents']
    assert agent['lastActiveAtMs'] is None


def test_unconfirmed_start_leaves_activity_unknown(app, pinned_binary, lifecycle_host, tmp_path):
    from tests.daemon.harnesses.actors.authority.support import _Process

    class StartingProcess(_Process):
        def wait_ready(self, *, timeout):
            return False

    lifecycle_host(lambda spec: StartingProcess())
    result = app.handle('agent.start', {'name': 'foo', 'harness': 'pi', 'cwd': str(tmp_path), 'model': MODEL})
    assert result['accepted'] and not result['running']
    agent, = app.handle('agent.list', {})['agents']
    assert agent['lastActiveAtMs'] is None


def _change_harness_after_exit(app, launcher, tmp_path, *, replacement_ready=True):
    from tests.daemon.harnesses.actors.authority.support import WAIT_TIMEOUT_SECONDS, _wait_for
    from tests.identity.agents.registry.entity.support import StubPresence

    result = app.handle('agent.start', {'name': 'foo', 'harness': 'pi', 'cwd': str(tmp_path), 'model': MODEL})
    assert result['running']
    _wait_for_own_member(app, 'foo')
    app._presence = StubPresence()
    uri = app.agents.require('foo').uri

    def target_status():
        target, = app.handle('targets', {'kind': 'agent'})['targets']
        assert target['actor'] == uri
        return target['status']

    assert target_status() == 'online'
    process, = launcher.processes
    process.running = False
    app._harnesses.reconcile()
    _wait_for(lambda: target_status() == 'offline', WAIT_TIMEOUT_SECONDS)
    assert launcher.processes == [process]

    save_agent_model(app, 'foo', 'claude')
    restarted = app.handle('agent.start', {'name': 'foo', 'harness': 'claude', 'cwd': str(tmp_path)})
    assert restarted['ok'] and restarted['running'] is replacement_ready
    if not replacement_ready:
        return
    assert app.agents.require('foo').uri == uri
    assert app._agent_liveness.binding(uri).harness == 'claude'
    _wait_for(lambda: target_status() == 'online', WAIT_TIMEOUT_SECONDS)
    _wait_for_own_member(app, 'foo')
    assert len(launcher.processes) == 2 and launcher.processes[1].running
    assert not process.running


def test_target_goes_offline_and_can_change_harness_after_exit(app, pinned_binary, lifecycle_host, tmp_path):
    from tests.daemon.harnesses.actors.authority.support import _Launcher

    launcher = _Launcher()
    lifecycle_host(launcher.start, automatic_restore_allowed=lambda _: False)
    _change_harness_after_exit(app, launcher, tmp_path)
    assert [spec.harness for spec in app.desired_state.load().harnesses] == ['claude']


def test_stop_cancels_an_unconfirmed_harness_handover(app, pinned_binary, lifecycle_host, tmp_path):
    from tests.daemon.harnesses.actors.authority.support import _Launcher, _Process

    class Unready(_Process):
        def wait_ready(self, *, timeout):
            return False

    launcher = _Launcher()

    def launch(spec):
        if spec.harness == 'pi':
            return launcher.start(spec)
        process = Unready()
        launcher.processes.append(process)
        return process

    lifecycle_host(launch, automatic_restore_allowed=lambda _: False)
    _change_harness_after_exit(app, launcher, tmp_path, replacement_ready=False)
    candidate = launcher.processes[-1]
    assert candidate.running
    assert [row.harness for row in app.desired_state.load().harnesses if row.status == 'running'] == ['pi']
    assert app.handle('agent.stop', {'name': 'foo'})['ok']
    assert not candidate.running
    assert app.desired_state.load().harnesses == ()


def test_daemon_restart_restores_only_the_replacement_harness(pinned_binary, managed_lifecycle, tmp_path, tmp_path_factory):
    from tests.daemon.harnesses.actors.authority.support import _Launcher, _Process
    from .enumeration import _application

    home = tmp_path_factory.mktemp('hc') / 'home'
    cwd = tmp_path / 'work'
    home.mkdir(mode=0o700)
    cwd.mkdir()
    launcher = _Launcher()
    with managed_lifecycle(_application(home), launcher.start, automatic_restore_allowed=lambda _: False) as app:
        _change_harness_after_exit(app, launcher, cwd)
        incarnation = app.agents.require('foo').entity_token

    restored = []

    def launch(spec):
        restored.append((spec.harness, spec.name))
        return _Process()

    with managed_lifecycle(_application(home), launch) as reopened:
        assert reopened.agents.require('foo').entity_token == incarnation
        with empty_terminal_host():
            restore_harnesses(reopened)
        assert restored == [('claude', 'foo')]


@pytest.mark.parametrize('boundary,expected', [('before_readiness', 'pi'), ('before_retirement', 'claude')])
def test_restart_during_harness_handover(pinned_binary, managed_lifecycle, tmp_path, tmp_path_factory, monkeypatch, boundary, expected):
    from tests.daemon.harnesses.actors.authority.support import _Launcher, _Process
    from .enumeration import _application

    class Interrupted(BaseException):
        pass

    home = tmp_path_factory.mktemp('hc') / 'home'
    cwd = tmp_path / 'work'
    home.mkdir(mode=0o700)
    cwd.mkdir()
    launcher = _Launcher()
    with managed_lifecycle(_application(home), launcher.start, automatic_restore_allowed=lambda _: False) as app:
        observe = app._observe_start_readiness
        run = app._run_lifecycle_operation

        def observe_readiness(harness, *args, **kwargs):
            if harness == 'claude' and boundary == 'before_readiness':
                raise Interrupted
            return observe(harness, *args, **kwargs)

        def run_operation(operation):
            if operation.target.retire_observed_harness and boundary == 'before_retirement':
                raise Interrupted
            return run(operation)

        monkeypatch.setattr(app, '_observe_start_readiness', observe_readiness)
        monkeypatch.setattr(app, '_run_lifecycle_operation', run_operation)
        with pytest.raises(Interrupted):
            _change_harness_after_exit(app, launcher, cwd)
        incarnation = app.agents.require('foo').entity_token
        assert len(launcher.processes) == 2

    restored = []

    def launch(spec):
        restored.append((spec.harness, spec.member or spec.name))
        return _Process()

    reopened = _application(home)
    reopened._expire_previous_generation_lifecycle_state()
    with managed_lifecycle(reopened, launch):
        assert reopened.agents.require('foo').entity_token == incarnation
        with empty_terminal_host():
            restore_harnesses(reopened)
        reopened._harnesses.reconcile()
        assert restored == [(expected, 'foo')]
        state = reopened.desired_state.load()
        assert [(row.harness, row.name) for row in state.harnesses if row.status == 'running'] == restored
        resources = {r.resource_key: r for r in state.lifecycle_resources if r.domain == 'harness'}
        if boundary == 'before_readiness':
            candidate = resources['harness:claude:foo']
            assert not candidate.active and 'handoverAttempt' not in candidate.payload
            assert reopened.handle('agent.stop', {'name': 'foo'})['ok']
            retry = reopened.handle('agent.start', {'name': 'foo', 'harness': 'claude', 'cwd': str(cwd)})
            assert retry['running'] and restored == [('pi', 'foo'), ('claude', 'foo')]
            assert [row.harness for row in reopened.desired_state.load().harnesses] == ['claude']
        else:
            source = resources['harness:pi:foo']
            assert source.payload['status'] == 'stopped'
            assert not reopened._harness_resource_is_live(source.resource_key, source.resource_token)


def test_inventory_covers_the_start_declaration_exactly() -> None:
    declared = _declared_codes(_START_METHOD)
    reachable = _inventory_reachable()
    missing = reachable - declared
    assert not missing, f"reachable codes not declared on {_START_METHOD}: {sorted(missing)}"
    assert "LOCAL_OPERATOR_REQUIRED" in declared
    undeclared_only = declared - reachable - {
        "LOCAL_OPERATOR_REQUIRED",
        "CALLER_NOT_AUTHORIZED",
        "TARGET_NOT_AUTHORIZED",
        "DAEMON_ERROR",
        "USER_AGENT_IMMUTABLE",
    }
    assert not undeclared_only, (
        f"{_START_METHOD} declares codes outside the enumeration: "
        f"{sorted(undeclared_only)}"
    )
    for code in reachable & {
        "SUBMIT_OUTCOME_UNKNOWN",
        "PORT_CLOSING",
        "DAEMON_START_FAILED",
        "LIFECYCLE_MANAGER_UNAVAILABLE",
    }:
        error = {e.code: e for e in METHOD_REGISTRY.get(_START_METHOD).spec.errors}[code]
        assert error.data_schema is not None, code
        properties = error.data_schema["properties"]
        if code == "SUBMIT_OUTCOME_UNKNOWN":
            assert set(error.data_schema["required"]) == {"operationId"}
            assert "operationId" in properties
        assert "lastError" in properties, code



# --- implB3: the forward launch set survives legacy, registry and AF_UNIX ----


def _assert_start_survives(app, error_code: str) -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    app._lifecycle_manager = _TerminalManager(error_code)
    with pytest.raises(Exception) as legacy:
        app._ipc_lifecycle_start(
            "lifecycle.start",
            {
                "provider": "claude",
                "name": "alpha",
                "headless": False,
                "args": [],
                "cwd": str(app.state_dir),
            },
        )
    assert getattr(legacy.value, "code", None) == error_code, (
        f"the start funnel erased {error_code}: {legacy.value}"
    )
    assert getattr(legacy.value, "data", None) is None, (
        f"the start funnel attaches no data to {error_code}: {legacy.value}"
    )

    app._lifecycle_manager = _TerminalManager(error_code)
    with pytest.raises(Exception) as routed:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha"})
    assert routed.value.code == error_code, (
        f"registry erased {error_code}: {routed.value}"
    )
    assert routed.value.data == _expected_data(error_code), error_code

    app._lifecycle_manager = _TerminalManager(error_code)
    with pytest.raises(Exception) as ipc:
        app.handle("agent.start", {"name": "alpha"})
    assert ipc.value.code == routed.value.code, error_code
    assert ipc.value.data == routed.value.data, error_code


def _expected_data(error_code: str) -> dict[str, str] | None:
    """The data ``agent.start`` attaches to a surviving start failure."""

    if error_code in _NEUTRAL_HARNESS_CODES:
        return {"harness": "claude"}
    return None


@pytest.mark.parametrize(
    "error_code",
    sorted(_inventory_reachable() - _START_MODEL_SAVE_ONLY_CODES - {"SUBMIT_OUTCOME_UNKNOWN"}),
)
def test_every_reachable_start_code_survives_legacy_registry_and_ipc(
    app, pinned_binary, error_code: str
) -> None:
    """The save-before-start cases exercise their producers in test_save_before_start."""
    _desired_harness(app, with_model=True)
    _assert_start_survives(app, error_code)


@pytest.mark.parametrize(
    ("code", "extra", "reason"),
    [
        (ipc_errors.TARGET_NOT_FOUND, {"unexpected": True}, "error data violates its declared schema"),
        (ipc_errors.ROUTINE_LAST_BINDING, {}, "handler raised an undeclared error code"),
    ],
    ids=["extra-field", "undeclared-code"],
)
def test_start_rejects_errors_outside_the_model_save_contract(
    app, monkeypatch, code, extra, reason,
) -> None:
    def refused(_params):
        raise DaemonRequestError(
            code, "model lookup refused", {"phase": "validate", "reason": "model-not-found", **extra},
        )

    monkeypatch.setattr(app, "start_agent", refused)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha", "model": MODEL})

    assert (caught.value.code, str(caught.value), caught.value.data) == (
        ipc_errors.DAEMON_ERROR, f"agent.start {reason}", None,
    )


def test_start_reservation_outcome_unknown_survives_with_its_operation_id(
    app, pinned_binary
) -> None:
    from mobe.core.app.lifecycle.lifecycle_coordinator import (
        LifecycleReservationOutcomeUnknown,
    )
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    class _AdmissionUnknown:
        crashed = False

        def submit(self, operation):
            raise LifecycleReservationOutcomeUnknown(operation.operation_id)

        def wait(self, _operation_id: str, _timeout: float):
            raise AssertionError("never waited; the reservation never admitted")

        def drain(self, _timeout: float) -> bool:
            return True

    _desired_harness(app, with_model=True)
    app._lifecycle_manager = _AdmissionUnknown()
    with pytest.raises(Exception) as routed:
        METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha"})
    assert routed.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert set(routed.value.data) == {"operationId"}
    assert routed.value.data["operationId"].startswith("lifecycle-start:")

    app._lifecycle_manager = _AdmissionUnknown()
    with pytest.raises(Exception) as ipc:
        app.handle("agent.start", {"name": "alpha"})
    assert ipc.value.code == "SUBMIT_OUTCOME_UNKNOWN"
    assert set(ipc.value.data) == {"operationId"}


def test_real_missing_cwd_launch_keeps_its_code_across_every_boundary(
    app, pinned_binary
) -> None:
    """The real producer regression: a fully composed forward launch whose
    cwd is missing must reach the boundary as HARNESS_CWD_MISSING, not as a
    terminal-manager fixture code."""

    import threading

    from mobe.kernel import HarnessLaunchSpec
    from mobe.core.app.composition import (
        AgentIdentityProjectionView,
        CorrelatedDomainEvents,
        HarnessPortClient,
    )
    from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    class _Process:
        pid = None

        def __init__(self):
            self.running = True
            self.stopping = threading.Event()
            self.release = threading.Event()
            self.stops = 0

        def stop(self):
            self.stops += 1
            self.stopping.set()
            assert self.release.wait(5), "test did not release process stop"
            self.running = False

    class _Launcher:
        def __init__(self):
            self.processes = []

        def start(self, _spec):
            process = _Process()
            self.processes.append(process)
            return process

    class _Registration:
        def close(self):
            return None

    class _Transport:
        def declare_liveliness(self, _key):
            return _Registration()

        def subscribe(self, _key, _callback):
            return _Registration()

        def declare_queryable(self, _key, _handler):
            return _Registration()

    class _LocalDelivery:
        def register_actor(self, _actor):
            return _Registration()

    class _Inbox:
        def receive(self, _message):
            return None

        def has_received(self, _message_id):
            return False

        def has_fetched(self, _message_id):
            return False

    class _Presence:
        def actor_online(self, _actor: str) -> bool:
            return False

        def is_blocked(self, _actor: str) -> bool:
            return False

    launcher = _Launcher()
    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(
        launcher,
        event_sink=events,
        desired_state=app.desired_state,
        agent_identity=AgentIdentityProjectionView(app._agent_session_domains),
    actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    harnesses = HarnessPortClient(actor, events)
    app._harnesses = harnesses
    app._inbox, app._presence = _Inbox(), _Presence()
    app._start_lifecycle_manager(
        transport=_Transport(),
        inbox=app._inbox,
        local_delivery=_LocalDelivery(),
        harnesses=harnesses,
    )
    missing = (Path(app.state_dir) / "missing-worktree").resolve()
    app.agents.create("alpha")
    app.desired_state.upsert_harness(
        bind_launch(app, HarnessLaunchSpec("claude", "alpha", headless=True, cwd=str(missing)))
    )
    try:
        with pytest.raises(Exception) as routed:
            METHOD_REGISTRY.invoke(app, "agent.start", {"name": "alpha"})
        assert routed.value.code == "HARNESS_CWD_MISSING", routed.value
        response = _wire_af_unix(app, "agent.start", {"name": "alpha"})
        assert response["error"]["code"] == "HARNESS_CWD_MISSING"
        extra = set(response["error"].get("data") or {}) - {"lastError"}
        assert not extra, response["error"]
    finally:
        app._lifecycle_manager = None
