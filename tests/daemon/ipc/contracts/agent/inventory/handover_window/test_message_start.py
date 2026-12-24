"""A message starts a member whose program ended by itself, and never one the user stopped.

One start checks twice that the session can be resumed. ``agent.start`` checks before it changes the Agent's record;
the lifecycle start checks again with the saved model added, and is the only check for callers that go there directly.
"""

from dataclasses import replace

import pytest

from tests.daemon.ipc.contracts.agent.inventory.handover_window.test_shelve_release_window import (
    interactive_member as interactive_member,
)


@pytest.mark.parametrize('ending', ['by-itself', 'by-user'])
def test_a_message_starts_only_a_program_that_ended_by_itself(app, interactive_member, monkeypatch, ending):
    from mobe.core.app.terminals.members import start_ended_member
    from mobe.core.runtime.ports import TerminalEvidence
    from tests.daemon.harnesses.actors.authority.support import _wait_for

    supervisor, row, native = interactive_member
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


def _end_program(app, supervisor):
    from mobe.core.runtime.ports import TerminalEvidence
    from tests.daemon.harnesses.actors.authority.support import _wait_for

    row, = app.desired_state.load().harnesses
    supervisor.rows = tuple(replace(item, evidence=TerminalEvidence.PROGRAM_ENDED) for item in supervisor.rows)

    def stopped():
        app._harnesses.reconcile()
        return app.desired_state.load().harnesses == (replace(row, status='stopped'),)

    _wait_for(stopped)


def _listed(app):
    listed, = [item for item in app.handle('agent.list', {})['agents'] if item['actor'] == 'worker']
    return listed


def _journal_rows(app):
    with app._lifecycle_manager._store._state_db.read() as db:
        return db.execute('SELECT COUNT(*) FROM lifecycle_operations').fetchone()[0]


def test_a_missing_program_is_shown_once_and_cleared_by_a_successful_start(app, interactive_member, monkeypatch):
    import shutil

    from mobe.core.app.terminals.members import start_ended_member

    supervisor, row, _ = interactive_member
    monkeypatch.setattr(app, '_require_resumable_session', lambda spec, session_ref: None)
    monkeypatch.delenv('MOBE_CLAUDE_EXECUTABLE', raising=False)
    address = app.agents.require('worker').uri
    found = shutil.which

    def missing(name, *args, **kwargs):
        return None

    start_ended_member(app, address)
    _end_program(app, supervisor)

    monkeypatch.setattr(shutil, 'which', missing)
    start_ended_member(app, address)
    rows = _journal_rows(app)
    start_ended_member(app, address)
    assert len(supervisor.launches) == 1 and _journal_rows(app) == rows
    assert _listed(app)['startupFailure']['code'] == 'HARNESS_BINARY_MISSING'

    monkeypatch.setattr(shutil, 'which', found)
    start_ended_member(app, address)
    assert len(supervisor.launches) == 2 and 'startupFailure' not in _listed(app)

    _end_program(app, supervisor)
    monkeypatch.setattr(shutil, 'which', missing)
    start_ended_member(app, address)
    assert _listed(app)['startupFailure']['code'] == 'HARNESS_BINARY_MISSING'


@pytest.mark.parametrize('terminal', ['alive', 'gone'])
def test_a_restore_needs_the_program_only_to_launch_again(app, interactive_member, monkeypatch, terminal):
    import shutil

    from mobe.core.app.terminals.members import member_may_run, restore_member

    supervisor, _, _ = interactive_member
    monkeypatch.delenv('MOBE_CLAUDE_EXECUTABLE', raising=False)
    monkeypatch.setattr(shutil, 'which', lambda name, *args, **kwargs: None)
    state = app.desired_state.load()
    stored, = state.harnesses
    if terminal == 'gone':
        supervisor.rows = ()
        monkeypatch.setattr(app._harnesses, 'status', lambda: ())
    assert member_may_run(app, stored) is (terminal == 'alive')
    assert restore_member(app, state, stored) is (terminal == 'alive')
    after, = app.desired_state.load().harnesses
    assert after.status == ('running' if terminal == 'alive' else 'failed')
    if terminal == 'alive':
        assert 'startupFailure' not in _listed(app)
    else:
        assert _listed(app)['startupFailure']['code'] == 'HARNESS_BINARY_MISSING'


@pytest.mark.parametrize('saved', [None, 'same', 'moved-link'])
def test_an_interactive_pi_trusts_the_folder_chosen_for_it(app, pinned_binary, lifecycle_host, tmp_path, saved):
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
    if saved is None:
        params['cwd'] = str(folder)
    else:
        kept = folder.resolve() if saved == 'same' else tmp_path / 'link'
        if saved == 'moved-link':
            kept.symlink_to(folder, target_is_directory=True)
        app.desired_state.upsert_harness(HarnessLaunchSpec(
            'pi', agent.actor, False, member='editor', cwd=str(kept), args=('--offline',), status='stopped'))
    lifecycle_host(launch)
    response = _wire_af_unix(app, 'agent.start', params)
    assert response.get('result', {}).get('running') is True, response
    assert len(attempts) == 1 and attempts[0].cwd == str(folder.resolve())
    assert ('--approve' in attempts[0].args) is (saved != 'moved-link')


def test_a_start_refused_after_a_message_shows_in_the_agent_list(app, pinned_binary, tmp_path):
    from mobe.core.app.terminals.members import start_ended_member
    from mobe.kernel import HarnessLaunchSpec

    work = tmp_path / 'work'
    work.mkdir()
    agent = app.agents.create('worker', harness_args={'codex': ['-a', 'never']})
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        'codex', agent.actor, False, cwd=str(work.resolve()), status='stopped'))
    start_ended_member(app, agent.uri)
    row, = app.handle('agent.list', {})['agents']
    assert row['startupFailure']['code'] == 'HARNESS_ARGS_INVALID'
    assert "'--ask-for-approval never'" in row['startupFailure']['message']
    assert 'mobe agent args clear worker codex' in row['startupFailure']['message']
