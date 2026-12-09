# Decision record (KP-298, t1rd ruling 2026-12-08, fix D):
# - Same family as KP-281, different path. When an interactive member's
#   program ends, shelve_member_launch writes the desired-state row as
#   stopped and only afterwards releases the agent's liveness binding; the
#   projection is published after both. An ``agent.create existing=reuse``
#   that ran in between got AGENT_ALREADY_RUNNING from _refuse_if_running.
#   #437's CI hit it in test_default_interactive_member_handover
#   [program-ended]; a 0.3 s pause placed between the two steps failed
#   that test 10 of 10 runs, the same pause before the shelve 0 of 10.
# - The window test builds that state without sleeps: the thread that
#   shelves the member is held right after the desired-state write
#   returns, and a helper thread runs the reuse while it is held. Fix D
#   asks the harness runtime to confirm the member's observation, and that
#   confirmation waits for the held poll, so the hold ends when the
#   confirmation is requested. Without the fix the hold ends when the
#   reuse has answered. A bounded wait keeps either from hanging.
# - The window must really be entered and the confirmation really
#   requested: the test fails otherwise, so a pass cannot come from a path
#   that skipped the window.
# - The other cases pin the limits of the rule. A member that is still
#   running is refused after its confirmation. Each condition alone keeps
#   the confirmation out, so no refusal waits: a binding for an agent with
#   no harness row (interactive or headless), a stopped row with a manual
#   interactive binding (status has no running member), and a running
#   headless worker (status running, binding not interactive).
# - A member whose status already says it is not running cannot be
#   refused at all: live_binding then answers None for any binding, so
#   that state needs no case here.
# - These cases live in their own directory because inventory/ already has
#   its seven direct files and test_unified_member_start.py stays unchanged.
# - Credential-method retirement (2026-12-09): a member starts only with a
#   logical model binding, so each case binds the worker before its start.
#   The interactive fixture composes the child environment with the daemon
#   like the production wiring does; without the daemon a bound launch is
#   refused as authorize/unreadable before the window is reached.
"""A reuse that runs after the ended member was shelved must not be refused."""

from __future__ import annotations

import os
import threading
from dataclasses import replace
from uuid import uuid4

import pytest

from mobe.kernel import DaemonRequestError
from tests.identity.agents.registry.entity.support import bind_member

HOLD_SECONDS = 20.0
REUSE = dict(name='worker', existing='reuse', harness='pi', runtime='headless')


def _record_confirmations(app, monkeypatch, before=lambda: None):
    calls = []
    real_confirm = app._harnesses.confirm_member_observation

    def confirm(harness, name, member=None, *, timeout):
        calls.append((harness, name, member))
        before()
        return real_confirm(harness, name, member, timeout=timeout)

    monkeypatch.setattr(app._harnesses, 'confirm_member_observation', confirm)
    return calls


@pytest.fixture
def interactive_member(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):
    from mobe.core.app.application import compose_daemon_worker_launch
    from mobe.core.app.terminals import members
    from mobe.core.app.terminals.connector import MemberTerminalConnector
    from mobe.core.runtime.harness import HarnessLauncher
    from mobe.core.runtime.harness.worker_channel import build_worker_channel
    from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor

    supervisor = Supervisor()
    monkeypatch.setattr(members, 'member_supervisor', lambda _: supervisor)
    connector = MemberTerminalConnector(app, inbox=None, drain_member_turns=lambda: None,
                                        supervisor_for=members.member_supervisor)

    def channel(spec):
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir)

    def environment(spec, worker_channel):
        return compose_daemon_worker_launch(registry=app._agent_registry, mobe_home=app.mobe_home, spec=spec,
                                            channel=worker_channel, environ=os.environ, app=app)

    launcher = HarnessLauncher(interactive_connectors={'claude': connector}, worker_channel_factory=channel,
                               child_environment_factory=environment)
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)
    try:
        bind_member(app, 'worker', 'claude', mode='interactive')
        app.handle('agent.start', {'name': 'worker', 'harness': 'claude', 'mode': 'interactive', 'cwd': str(tmp_path)})
        argv, _ = supervisor.launches[0]
        native = argv[argv.index('--session-id') + 1]
        row, = app.desired_state.load().harnesses
        assert row.status == 'running' and row.session_ref == native
        yield supervisor, row, native
    finally:
        connector.close()


def test_reuse_between_shelve_and_release_is_a_handover(app, interactive_member, monkeypatch):
    from mobe.core.runtime.ports import TerminalEvidence
    from tests.daemon.harnesses.actors.authority.support import _wait_for

    supervisor, row, native = interactive_member
    agent = app.agents.require('worker')
    shelved = threading.Event()
    release_hold = threading.Event()
    held = []
    outcome = {}
    confirmations = _record_confirmations(app, monkeypatch, before=release_hold.set)
    real_shelve = app.desired_state.shelve_terminal_launch

    def shelve_and_hold(spec, token):
        done = real_shelve(spec, token)
        if done and not shelved.is_set():
            shelved.set()
            held.append(release_hold.wait(HOLD_SECONDS))
        return done

    def reuse_in_window():
        try:
            if not shelved.wait(HOLD_SECONDS):
                outcome['error'] = 'the shelve never ran'
                return
            outcome['reused'] = app.handle('agent.create', REUSE)
        except Exception as error:
            outcome['error'] = error
        finally:
            release_hold.set()

    monkeypatch.setattr(app.desired_state, 'shelve_terminal_launch', shelve_and_hold)
    helper = threading.Thread(target=reuse_in_window, name='kp298-reuse', daemon=True)
    try:
        helper.start()
        observed, = supervisor.rows
        supervisor.rows = (replace(observed, evidence=TerminalEvidence.PROGRAM_ENDED),)

        def stopped():
            app._harnesses.reconcile()
            return app.desired_state.load().harnesses == (replace(row, status='stopped'),)

        _wait_for(stopped)
        helper.join(HOLD_SECONDS * 2)
    finally:
        release_hold.set()
    assert not helper.is_alive()
    assert shelved.is_set() and held == [True], (held, outcome)

    error = outcome.get('error')
    assert error is None, getattr(error, 'code', error)
    assert confirmations == [('claude', 'worker', row.member)]
    reused = outcome['reused']
    assert reused['created'] is False and reused['agent']['agentId'] == agent.agent_id
    notice = reused['harnessHandover']
    assert notice['previousHarness'] == 'claude' and notice['previousSessionId'] == native
    assert notice['contextCarriedOver'] is False
    _wait_for(lambda: not supervisor.rows)
    assert len(supervisor.launches) == 1
    assert (agent.last_harness, agent.last_session_id) == ('claude', native)


def test_running_member_is_refused_after_its_confirmation(app, interactive_member, monkeypatch):
    supervisor, row, _ = interactive_member
    confirmations = _record_confirmations(app, monkeypatch)

    with pytest.raises(DaemonRequestError) as failure:
        app.handle('agent.create', REUSE)

    assert failure.value.code == 'AGENT_ALREADY_RUNNING'
    assert confirmations == [('claude', 'worker', row.member)]
    assert len(supervisor.launches) == len(supervisor.rows) == 1
    assert app.desired_state.load().harnesses == (row,)


@pytest.mark.parametrize('runtime', ['interactive', 'headless'])
def test_binding_without_a_running_member_is_refused_without_confirmation(app, lifecycle_host, monkeypatch, runtime):
    def unexpected_start(spec):
        raise AssertionError(f'no launch expected: {spec}')

    lifecycle_host(unexpected_start)
    app.handle('agent.create', {'name': 'worker'})
    actor = app.agents.require('worker').uri
    app._agent_liveness.bind(actor, harness='claude', runtime=runtime)
    app._agent_liveness.touch(actor)
    assert app._agent_liveness.live_binding(actor) is not None
    assert app._managed_worker_running(actor) is None
    confirmations = _record_confirmations(app, monkeypatch)

    with pytest.raises(DaemonRequestError) as failure:
        app.handle('agent.create', REUSE)

    assert failure.value.code == 'AGENT_ALREADY_RUNNING'
    assert confirmations == []


def test_stopped_member_with_a_manual_binding_is_refused_without_confirmation(app, lifecycle_host, tmp_path, monkeypatch):
    from mobe.kernel import HarnessLaunchSpec

    def unexpected_start(spec):
        raise AssertionError(f'no launch expected: {spec}')

    agent = app.agents.create('worker')
    app.desired_state.upsert_harness(HarnessLaunchSpec('claude', agent.actor, False, cwd=str(tmp_path), status='stopped'))
    lifecycle_host(unexpected_start)
    actor = app.agents.require('worker').uri
    app._agent_liveness.bind(actor, harness='claude', runtime='interactive')
    app._agent_liveness.touch(actor)
    assert app._agent_liveness.live_binding(actor) is not None
    assert app._managed_worker_running(actor) is None
    confirmations = _record_confirmations(app, monkeypatch)

    with pytest.raises(DaemonRequestError) as failure:
        app.handle('agent.create', REUSE)

    assert failure.value.code == 'AGENT_ALREADY_RUNNING'
    assert confirmations == []


def test_running_headless_worker_is_refused_without_confirmation(app, pinned_binary, lifecycle_host, tmp_path, monkeypatch):
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    bind_member(app, 'worker', 'pi')
    agent = app.agents.require('worker')
    app.desired_state.upsert_harness(HarnessLaunchSpec('pi', agent.actor, True, cwd=str(tmp_path), status='stopped'))
    lifecycle_host(lambda spec: _Process())
    started = app.handle('agent.start', {'name': 'worker', 'mode': 'headless'})
    assert started['running'], started
    actor = app.agents.require('worker').uri
    binding = app._agent_liveness.live_binding(actor)
    assert binding is not None and binding.runtime == 'headless', binding
    assert app._managed_worker_running(actor) is True
    confirmations = _record_confirmations(app, monkeypatch)

    with pytest.raises(DaemonRequestError) as failure:
        app.handle('agent.create', dict(name='worker', existing='reuse', harness='claude', runtime='interactive'))

    assert failure.value.code == 'AGENT_ALREADY_RUNNING'
    assert confirmations == []
