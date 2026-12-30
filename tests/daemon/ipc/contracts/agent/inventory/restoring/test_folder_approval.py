"""Naming a folder for a Pi Agent does not approve it (design hc-only-agents, 2026-12-25).

Every case reads the command handed to the terminal, not only the saved arguments. Without approval the start goes on,
nothing of the folder's own extensions is in the command, and the answer says so and how to approve. That the installed
Pi then does not run them is ``test_pi_real_start.py``.
"""

import shlex
from dataclasses import replace
from pathlib import Path

import pytest

from mobe.core.app.composition.cells.member_rows import _restore_launch_row
from mobe.core.app.terminals.members import start_ended_member
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import DaemonRequestError, secure_private_directory
from tests.daemon.harnesses.actors.authority.support import _wait_for

from .test_missing_session import _save, _write
from .test_missing_session import ended_member as ended_member


@pytest.fixture
def pi(app, ended_member, tmp_path):
    """An ended Pi member, and a folder with an extension of its own that nobody has approved."""

    class Member:
        project = tmp_path.resolve() / 'project'
        extension = project / '.pi' / 'extensions' / 'one.ts'
        host = ended_member.host

        def row(self):
            row, = (row for row in app.desired_state.load().harnesses if row.harness == 'pi')
            return row

        def ended(self, **changes):
            app.desired_state.upsert_harness(replace(self.row(), status='stopped', **changes))

        def end_program(self):
            observed, = self.host.rows
            self.host.rows = (replace(observed, evidence=TerminalEvidence.PROGRAM_ENDED),)
            _wait_for(lambda: (app._harnesses.reconcile(), self.row().status == 'stopped')[1])

        def stored(self):
            app.handle('agent.harness-args.set', {
                'name': 'worker', 'harness': 'pi', 'args': ['--approve'],
                'confirmDangerous': True, 'expectedHarnessArgs': {}})

        def start(self, **params):
            answer = app.handle('agent.start', {'name': 'worker', 'harness': 'pi', **params})
            assert answer['running']
            return ' '.join(answer.get('warnings', ()))

        def command(self):
            argv, _ = self.host.launches[-1]
            return argv

        def approved(self):
            given = [value for value in self.command() if value in ('--approve', '--no-approve')]
            loaded = str(self.extension) in self.command()
            assert given == ['--approve' if loaded else '--no-approve']
            return loaded

    ended_member.create('pi', _save)
    _write(Member.extension, '')
    return Member()


@pytest.mark.parametrize('elsewhere', ['nothing', 'stored-argument', 'approved-other-folder', 'other-argument'])
def test_a_folder_given_without_a_word_on_approval_does_not_load_its_extensions(pi, elsewhere):
    if elsewhere == 'stored-argument':
        pi.stored()
    if elsewhere == 'approved-other-folder':
        pi.ended(args=('--approve',))

    said = pi.start(cwd=str(pi.project), **({'args': ['--offline']} if elsewhere == 'other-argument' else {}))

    argv = pi.command()
    assert '--no-approve' in argv and '--approve' not in argv
    assert not any('one.ts' in value for value in argv)
    assert '--no-approve' in pi.row().args and '--approve' not in pi.row().args
    assert 'not approved' in said and 'extensions' in said and '-- --approve' in said and str(pi.project) in said


@pytest.mark.parametrize('way', [{'approve': True}, {'args': ['--approve']}], ids=['approve', 'argument'])
@pytest.mark.parametrize('before', [(), ('--no-approve',)], ids=['new', 'not-approved-before'])
def test_a_folder_approved_in_the_request_loads_its_extensions(pi, way, before):
    pi.ended(cwd=str(pi.project), args=before)

    assert 'not approved' not in pi.start(cwd=str(pi.project), **way)

    assert pi.approved()


@pytest.mark.parametrize('params', [{}, {'cwd': True}, {'cwd': True, 'args': ['--offline']}],
                         ids=['nothing named', 'same folder named', 'with another argument'])
def test_an_approval_is_remembered_for_its_own_folder(pi, params):
    pi.ended(cwd=str(pi.project), args=('--approve',))

    pi.start(**{**params, **({'cwd': str(pi.project)} if 'cwd' in params else {})})

    assert pi.approved()


def test_a_saved_folder_that_leads_elsewhere_now_is_not_approved(pi, tmp_path):
    link = tmp_path.resolve() / 'link'
    link.symlink_to(pi.project, target_is_directory=True)
    pi.ended(cwd=str(link), args=('--approve',))

    assert 'not approved' in pi.start()

    assert not pi.approved()


@pytest.mark.parametrize('replaced', [False, True], ids=['as-made', 'replaced-by-a-link'])
def test_only_the_real_workspace_of_the_agent_needs_no_approval(app, pi, replaced):
    own = Path(app._agent_session_domains.agent.resolve_workspace_path('worker'))
    if replaced:
        if own.exists():
            own.rmdir()
        own.parent.mkdir(parents=True, exist_ok=True)
        own.symlink_to(pi.project, target_is_directory=True)
    else:
        secure_private_directory(own, create=True)

    if replaced:
        with pytest.raises(DaemonRequestError, match='unsafe-path') as refused:
            pi.start(cwd=str(own))
        assert refused.value.code == "AGENT_ERROR"
        assert 'validate-workspace' in str(refused.value)
        assert not pi.host.launches
        return

    pi.start(cwd=str(own))

    assert '--approve' in pi.command()
    assert not any('one.ts' in value for value in pi.command())


@pytest.mark.parametrize('by', ['restore', 'message', 'user'])
def test_no_later_start_turns_not_approved_into_approved(app, ended_member, pi, by):
    pi.start(cwd=str(pi.project))
    pi.stored()
    if by == 'restore':
        pi.host.rows = ()
        row, = app._merge_stored_harness_args((pi.row(),))
        ended_member.reconnect()(row)
    else:
        pi.end_program()
        app.start_agent({'name': 'worker', 'harness': 'pi'}, **({'still': lambda: True} if by == 'message' else {}))

    assert len(pi.host.launches) == 2 and not pi.approved()


def test_an_argument_stored_on_the_agent_does_not_approve_a_folder_after_a_stop(app, pi, monkeypatch):
    program = pi.row().command[0]
    monkeypatch.setattr('shutil.which', lambda _name, **_kwargs: program)
    pi.stored()
    pi.start(cwd=str(pi.project))
    assert app.handle('agent.stop', {'name': 'worker'})['ok']
    pi.host.rows = ()

    pi.start(cwd=str(pi.project))

    assert len(pi.host.launches) == 2 and not pi.approved()


def test_a_stop_forgets_the_approval_and_the_next_start_says_how_to_approve(app, pi, monkeypatch):
    program = pi.row().command[0]
    monkeypatch.setattr('shutil.which', lambda _name, **_kwargs: program)
    pi.start(cwd=str(pi.project), approve=True)
    assert pi.approved()
    assert app.handle('agent.stop', {'name': 'worker'})['ok']
    pi.host.rows = ()

    said = pi.start(cwd=str(pi.project))

    assert not pi.approved()
    assert f'start it again with --cwd {shlex.quote(str(pi.project))} -- --approve' in said


@pytest.mark.parametrize('by', ['restore', 'cell-row', 'message', 'user'])
def test_an_approved_folder_replaced_by_a_link_is_not_approved_any_more(app, ended_member, pi, by):
    pi.start(cwd=str(pi.project), approve=True)
    assert pi.approved()
    if by in ('message', 'user'):
        pi.end_program()
    other = pi.project.with_name('other')
    _write(other / '.pi' / 'extensions' / 'one.ts', '')
    pi.project.rename(pi.project.with_name('aside'))
    pi.project.symlink_to(other, target_is_directory=True)

    if by == 'user':
        said = pi.start()
    elif by == 'message':
        start_ended_member(app, app.agents.require('worker').uri)
        said = ' '.join(text for row in app._harnesses.status() for text in row.get('warnings', ()))
    else:
        pi.host.rows = ()
        row = pi.row()
        row, = app._merge_stored_harness_args((row,)) if by == 'restore' else (_restore_launch_row(app, row),)
        said = ' '.join(ended_member.reconnect()(row).startup_warnings)

    argv = pi.command()
    assert len(pi.host.launches) == 2 and '--no-approve' in argv and '--approve' not in argv
    assert not any('one.ts' in value for value in argv)
    assert 'not approved' in said and '-- --approve' in said and str(other) in said
