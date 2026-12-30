"""A message starts a member whose program ended by itself, and never one the user stopped.

One start checks twice that the session can be resumed. ``agent.start`` checks before it changes the Agent's record;
the lifecycle start checks again with the saved model added, and is the only check for callers that go there directly.
The launch then looks for the conversation itself, so the case that continues one has Claude's file of it.
"""

from dataclasses import replace

import pytest

from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)
from tests.support.members.model_binding import bind_launch, bound_session_root, write_bound_session


@pytest.mark.parametrize('ending', ['by-itself', 'by-user'])
def test_a_message_starts_only_a_program_that_ended_by_itself(app, interactive_member, monkeypatch, ending):
    from mobe.core.app.terminals.members import start_ended_member
    from mobe.core.runtime.ports import TerminalEvidence
    from tests.daemon.harnesses.actors.authority.support import _wait_for

    supervisor, row, native = interactive_member
    write_bound_session(bound_session_root(app, row), 'claude', native, row.cwd)
    resumed = []
    monkeypatch.setattr(app, '_require_resumable_session', lambda spec, session_ref: resumed.append(session_ref))
    address = app.agents.require('worker').uri
    start_ended_member(app, address)
    assert len(supervisor.launches) == 1
    if ending == 'by-user':
        assert app.handle('agent.stop', {'name': 'worker'})['ok']
    else:
        observed, = supervisor.rows
        supervisor.rows = (replace(observed, evidence=TerminalEvidence.PROGRAM_ENDED),)

        def stopped():
            app._harnesses.reconcile()
            return app.desired_state.load().harnesses == (replace(row, status='stopped'),)

        _wait_for(stopped)
    start_ended_member(app, address)
    if ending == 'by-user':
        assert len(supervisor.launches) == 1 and not app.desired_state.load().harnesses
    else:
        assert len(supervisor.launches) == 2
        argv, _ = supervisor.launches[1]
        assert argv[argv.index('--resume') + 1] == native and set(resumed) == {native}


@pytest.mark.parametrize('saved', [None, 'same', 'moved-link'])
def test_a_folder_chosen_for_pi_is_not_approved_by_that(app, pinned_binary, lifecycle_host, tmp_path, saved):
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process
    from tests.daemon.ipc.contracts.agent.inventory.enumeration import _wire_af_unix

    attempts = []

    def launch(spec):
        attempts.append(spec)
        return _Process()

    agent = app.agents.create('worker')
    folder = tmp_path / 'folder'
    folder.mkdir()
    params = {'name': agent.actor, 'member': 'editor', 'harness': 'pi'}
    bound = bind_launch(app, HarnessLaunchSpec('pi', agent.actor, False, member='editor', status='stopped'))
    if saved is None:
        params['cwd'] = str(folder)
    else:
        kept = folder.resolve() if saved == 'same' else tmp_path / 'link'
        if saved == 'moved-link':
            kept.symlink_to(folder, target_is_directory=True)
        app.desired_state.upsert_harness(replace(bound, cwd=str(kept), args=('--offline',)))
    lifecycle_host(launch)
    response = _wire_af_unix(app, 'agent.start', params)
    assert response.get('result', {}).get('running') is True, response
    assert len(attempts) == 1 and attempts[0].cwd == str(folder.resolve())
    assert '--no-approve' in attempts[0].args and '--approve' not in attempts[0].args


@pytest.mark.parametrize('by', ['user', 'message'])
def test_a_pi_folder_that_was_not_approved_stays_so(app, pinned_binary, lifecycle_host, tmp_path, by):
    from mobe.core.app.terminals.members import start_ended_member
    from mobe.kernel import HarnessLaunchSpec
    from tests.daemon.harnesses.actors.authority.support import _Process

    attempts = []

    def launch(spec):
        attempts.append(spec)
        return _Process()

    agent = app.agents.create('worker')
    row = HarnessLaunchSpec(
        'pi', agent.actor, False, cwd=str(tmp_path.resolve()), args=('--offline', '--no-approve'), status='stopped')
    app.desired_state.upsert_harness(bind_launch(app, row))
    lifecycle_host(launch)
    if by == 'user':
        assert app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})['running']
    else:
        start_ended_member(app, agent.uri)
    started, = attempts
    given = {'--approve', '--no-approve'} & {*started.args}
    assert given == {'--no-approve'} and '--offline' in started.args


def test_a_start_refused_after_a_message_shows_in_the_agent_list(app, pinned_binary, tmp_path):
    from mobe.core.app.terminals.members import start_ended_member
    from mobe.kernel import HarnessLaunchSpec

    work = tmp_path / 'work'
    work.mkdir()
    agent = app.agents.create('worker', harness_args={'codex': ['-a', 'never']})
    row = HarnessLaunchSpec('codex', agent.actor, False, cwd=str(work.resolve()), status='stopped')
    app.desired_state.upsert_harness(bind_launch(app, row))
    start_ended_member(app, agent.uri)
    row, = app.handle('agent.list', {})['agents']
    assert row['startupFailure']['code'] == 'HARNESS_ARGS_INVALID'
    assert "'--ask-for-approval never'" in row['startupFailure']['message']
    assert 'mobe agent args clear worker codex' in row['startupFailure']['message']
