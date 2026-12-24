"""A message starts a member whose program ended by itself, and never one the user stopped."""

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
        assert argv[argv.index('--resume') + 1] == native and resumed == [native]


def test_a_message_start_without_the_program_shows_on_the_agent(app, interactive_member, monkeypatch):
    import shutil

    from mobe.core.app.terminals.members import start_ended_member

    supervisor, row, _ = interactive_member
    address = app.agents.require('worker').uri
    app.desired_state.upsert_harness(replace(row, status='stopped'))
    monkeypatch.delenv('MOBE_CLAUDE_EXECUTABLE', raising=False)
    monkeypatch.setattr(shutil, 'which', lambda name, *args, **kwargs: None)
    start_ended_member(app, address)
    assert len(supervisor.launches) == 1
    listed, = [item for item in app.handle('agent.list', {})['agents'] if item['actor'] == 'worker']
    assert listed['startupFailure']['code'] == 'HARNESS_BINARY_MISSING'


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
    params = {'name': agent.actor, 'member': 'editor', 'harness': 'pi', 'mode': 'interactive'}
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
