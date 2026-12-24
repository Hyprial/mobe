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
