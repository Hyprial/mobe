"""A member whose saved conversation is missing gets a new one, and nobody has to guess (#2542).

The daemon application, its lifecycle manager, the harness actor, the launcher and the terminal connector are real;
only the terminal host is a double. The member had ended before. Its conversation is looked for where the program of
this launch keeps it.

A conversation that the user names is looked for by the daemon twice in one start. Claude, Codex and Pi use the
same private binding directory for those checks and for the terminal launch. Agy keeps its native conversation.
"""

import errno
import json
import os
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.cli.output.status import render_agent_list
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment
from mobe.core.runtime.agent.interface import NEW_CONVERSATION_NOTE
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.support.members.model_binding import bind_launch, bound_session_root, child_environment, write_bound_session

RESUMES = {'claude': '--resume', 'codex': 'resume', 'agy': '--conversation'}
SAID = '没有可以接续的会话，已新开'


@pytest.fixture
def ended_member(app, lifecycle_host, tmp_path, monkeypatch):
    from mobe.core.app.terminals import members
    from mobe.core.app.terminals.connector import MemberTerminalConnector

    home = tmp_path.resolve()
    roots = SimpleNamespace(**{name: home / folder for name, folder in {
        'workspace_root': 'work', 'native_root': 'native', 'projection_root': 'projection', 'session_root': 'sessions',
        'agent_home': 'tool', 'tool_home': 'tool'}.items()})
    for folder in {*vars(roots).values(), home / 'user', home / 'tool/secrets', home / 'tool/secrets/native',
                   home / 'tool/secrets/native/agy'}:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write(roots.projection_root / 'settings.json', '{}\n')
    monkeypatch.setenv('HOME', str(home / 'user'))
    monkeypatch.setenv('USERPROFILE', str(home / 'user'))
    monkeypatch.setattr('mobe.core.app.application.actors.agent_start.preflight.check_codex_launch', lambda *_args: None)
    monkeypatch.setattr(app, '_agent_runtime_launch_custody', lambda _context: nullcontext())
    supervisor, logged, withheld = Supervisor(), [], []
    monkeypatch.setattr(app, '_member_terminal_supervisor', supervisor, raising=False)
    monkeypatch.setattr(app, '_log', lambda level, component, event, **fields: logged.append((event, fields)))
    connector = MemberTerminalConnector(app, inbox=SimpleNamespace(has_pending_native_work=lambda _: False),
                                        drain_member_turns=lambda: None, supervisor_for=members.member_supervisor)

    def channel(spec):
        context = SimpleNamespace(harness=spec.harness, roots=roots, environment=lambda: {
            'HOME': str(roots.tool_home), 'PI_CODING_AGENT_DIR': str(roots.native_root)})
        return build_worker_channel(actor=app.agents.require(spec.name).uri, session_ref=spec.session_ref or str(uuid4()),
                                    mobe_home=app.mobe_home, state_dir=app.state_dir,
                                    runtime_context=context if spec.harness in ('pi', 'codex') else None)

    def complete(spec, worker):
        base = {'PATH': '/usr/bin:/bin', 'HOME': str(roots.tool_home), 'CODEX_HOME': str(roots.native_root)}
        if spec.model_binding is not None:
            launch = child_environment(app, spec, worker, base=base)
        else:
            launch = ChildEnvironmentLaunch(environment=build_complete_child_environment(
                base=base, generated={**worker.identity_environment(), 'MOBE_AGENT_DIR': str(roots.tool_home)},
            ), actor=worker.actor)
        return replace(launch, withheld_services=tuple(withheld))

    def launch_with(connector):
        return HarnessLauncher(
            interactive_connectors=dict.fromkeys(('claude', 'codex', 'pi', 'agy'), connector),
            worker_channel_factory=channel, child_environment_factory=complete,
            python_delivery_gate=python_worker_delivery_gate)

    launcher = launch_with(connector)
    others = []

    def reconnect():
        """The launcher of a daemon that was started again and remembers nothing."""
        others.append(MemberTerminalConnector(
            app, inbox=SimpleNamespace(has_pending_native_work=lambda _: False), drain_member_turns=lambda: None,
            supervisor_for=members.member_supervisor))
        return launch_with(others[-1]).start

    from mobe.core.app.composition.cells.member_rows import CellReconcileStartBarrier

    app._cell_reconcile_barrier = CellReconcileStartBarrier(opened=False)
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)

    def member(harness, saved=None):
        program = home / harness
        program.write_text('#!/bin/sh\necho 1.11.0\n')
        program.chmod(0o700)
        app.agents.create('worker', preferred_harness=harness, cwd=str(roots.workspace_root))
        ref = str(uuid4())
        row = HarnessLaunchSpec(
            harness, 'worker', False, cwd=str(roots.workspace_root), command=(str(program),), session_ref=ref,
            status='stopped')
        if harness != 'agy':
            row = bind_launch(app, row)
        app.desired_state.upsert_harness(row)
        if saved is not None:
            root = bound_session_root(app, row) if row.model_binding is not None else None
            saved(harness, ref, roots, bound_root=root)
        return ref

    yield SimpleNamespace(create=member, host=supervisor, logged=logged, roots=roots, withheld=withheld,
                          launch=lambda spec: launcher.start(spec), reconnect=reconnect)
    for opened in (connector, *others):
        opened.close()


def _write(path, text):
    for folder in reversed([folder for folder in path.parents if not folder.exists()]):
        folder.mkdir(mode=0o700)
    path.write_text(text)
    path.chmod(0o600)


def _save(harness, ref, roots, *, name='1', cwd=None, bound_root=None):
    cwd = str(cwd or roots.workspace_root)
    if bound_root is not None:
        return write_bound_session(bound_root, harness, ref, cwd, name=name)
    assert harness == 'agy'
    own = roots.agent_home / 'state' / 'agy' / 'worker'
    _write(own / 'mobe-conversation.json', json.dumps({'sessionRef': ref, 'cwd': cwd, 'before': []}))
    path = own / '.gemini' / 'antigravity-cli' / 'conversations' / f'{uuid4()}.db'
    _write(path, '')
    return path


def _listed(app):
    return next(row for row in app.handle('agent.list', {})['agents'] if row['actor'] == 'worker')


@pytest.mark.parametrize('harness', ['claude', 'codex', 'pi', 'agy'])
def test_a_missing_conversation_becomes_a_new_one_and_the_list_says_so(app, ended_member, harness):
    ref = ended_member.create(harness)

    result = app.handle('agent.start', {'name': 'worker', 'harness': harness})

    (argv, _), = ended_member.host.launches
    assert result['running'] and NEW_CONVERSATION_NOTE in result['warnings']
    assert RESUMES.get(harness) not in argv
    if harness in ('claude', 'pi'):
        assert argv[argv.index('--session-id') + 1] == ref
    row = _listed(app)
    assert row['restoreStatus'] == 'new-session' and SAID in str(render_agent_list({'agents': [row]}))
    noted, = (fields for event, fields in ended_member.logged if event == 'member.terminal.new_conversation')
    assert noted['previousSessionRef'] == ref


@pytest.mark.parametrize('harness', ['claude', 'codex', 'pi', 'agy'])
def test_a_conversation_that_is_there_is_continued_without_a_word(app, ended_member, harness):
    ref = ended_member.create(harness, _save)

    result = app.handle('agent.start', {'name': 'worker', 'harness': harness})

    (argv, _), = ended_member.host.launches
    assert result['running'] and NEW_CONVERSATION_NOTE not in result.get('warnings', ())
    if harness == 'pi':
        assert argv[argv.index('--session-id') + 1] == ref
    else:
        assert RESUMES[harness] in argv
    assert 'restoreStatus' not in _listed(app)


def test_a_pi_conversation_of_another_folder_is_not_the_one(app, ended_member, tmp_path):
    ended_member.create('pi', lambda *given, **location: _save(*given, cwd=tmp_path, **location))
    result = app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})
    assert NEW_CONVERSATION_NOTE in result['warnings'] and _listed(app)['restoreStatus'] == 'new-session'


@pytest.mark.parametrize('harness', ['claude', 'codex', 'pi'])
def test_two_files_for_one_conversation_refuse_the_start_and_say_why(app, ended_member, tmp_path, harness):
    def twice(*given, **location):
        for name in ('1', '2'):
            _save(*given, name=name, cwd=tmp_path / name if harness == 'claude' else None, **location)

    ended_member.create(harness, twice)

    with pytest.raises(DaemonRequestError, match='saved conversation cannot be continued'):
        app.handle('agent.start', {'name': 'worker', 'harness': harness})

    row = _listed(app)
    assert not ended_member.host.launches and 'restoreStatus' not in row
    assert 'saved conversation cannot be continued' in row['startupFailure']['message']
    assert any('saved conversation cannot be continued' in str(fields) for _, fields in ended_member.logged)


@pytest.mark.parametrize('harness', ['claude', 'codex', 'pi'])
def test_a_conversation_the_user_names_must_exist(app, ended_member, harness):
    ref = ended_member.create(harness)
    with pytest.raises(DaemonRequestError) as refused:
        app.handle('agent.start', {'name': 'worker', 'harness': harness, 'sessionRef': ref})
    assert refused.value.code == 'RESUME_SESSION_NOT_FOUND' and not ended_member.host.launches


@pytest.mark.parametrize('reported,refused', [('0.98.0', True), ('something else', False)])
def test_an_old_pi_is_refused_and_one_without_a_version_starts(app, ended_member, reported, refused):
    ended_member.create('pi', _save)
    program = ended_member.roots.agent_home.parent / 'pi'
    program.write_text(f'#!/bin/sh\necho "{reported}"\n')

    if refused:
        with pytest.raises(DaemonRequestError, match='too old'):
            app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})
        assert not ended_member.host.launches and 'Update Pi with' in _listed(app)['startupFailure']['message']
    else:
        assert app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})['running']
    unknown = [event for event, _ in ended_member.logged if event == 'member.terminal.pi_version_unknown']
    assert len(unknown) == (0 if refused else 1)


@pytest.mark.parametrize('installed,refused', [('0.98.0', True), ('1.11.0', False)])
def test_the_version_of_an_installed_pi_is_read_from_its_package(app, ended_member, installed, refused):
    """The program says the opposite here and leaves a file when it is asked."""

    ended_member.create('pi', _save)
    base = ended_member.roots.agent_home.parent
    package = base / 'node_modules' / '@earendil-works' / 'pi-coding-agent'
    program = package / 'dist' / 'bundle' / 'cli.js'
    program.parent.mkdir(parents=True)
    (package / 'package.json').write_text(json.dumps({'name': '@earendil-works/pi-coding-agent', 'version': installed}))
    program.write_text(f'#!/bin/sh\ntouch "{base}/asked"\necho {"1.11.0" if refused else "0.98.0"}\n')
    program.chmod(0o700)
    row = next(row for row in app.desired_state.load().harnesses if row.harness == 'pi')
    app.desired_state.upsert_harness(replace(row, command=(str(program),)))

    if refused:
        with pytest.raises(DaemonRequestError, match='Pi 0.98.0 is too old'):
            app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})
    else:
        assert app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})['running']
    assert not (base / 'asked').exists()


@pytest.mark.parametrize('approved', [True, False])
def test_the_start_of_a_pi_member_says_what_was_not_loaded(app, ended_member, approved):
    ended_member.create('pi', _save)
    _write(ended_member.roots.workspace_root / '.pi' / 'extensions' / 'one.ts', '')
    _write(ended_member.roots.workspace_root / 'AGENTS.md', '')
    params = {'name': 'worker', 'harness': 'pi', 'cwd': str(ended_member.roots.workspace_root),
              **({'approve': True} if approved else {})}

    warnings = ' '.join(app.handle('agent.start', params).get('warnings', ()))

    (argv, _), = ended_member.host.launches
    assert any(value.endswith('one.ts') for value in argv) is approved
    assert any(value.endswith('AGENTS.md') for value in argv)
    assert ('not approved' in warnings and 'extensions' in warnings and 'AGENTS.md' in warnings) is not approved


@pytest.mark.parametrize('harness', ['claude', 'codex', 'pi', 'agy'])
def test_a_named_conversation_that_goes_away_during_the_start_is_not_replaced(app, ended_member, monkeypatch, harness):
    def save(*given, **location):
        files.append(_save(*given, **location))

    files = []
    ref = ended_member.create(harness, save)
    check, checked = app._require_resumable_session, []

    def then_gone(spec, session_ref):
        check(spec, session_ref)
        checked.append(session_ref)
        if len(checked) < 2:
            return
        assert files
        for path in files:
            path.unlink()

    with monkeypatch.context() as patched:
        patched.setattr(app, '_require_resumable_session', then_gone)
        with pytest.raises(DaemonRequestError, match='no longer there'):
            app.handle('agent.start', {'name': 'worker', 'harness': harness, 'sessionRef': ref})

    assert checked == [ref, ref]
    assert not ended_member.host.launches and 'restoreStatus' not in _listed(app)
    assert not any(event == 'member.terminal.new_conversation' for event, _ in ended_member.logged)


def _stub_resume_lstat(monkeypatch, root, error):
    from mobe.core.app.application.actors import resume_support

    real_lstat = os.lstat
    seen = []

    class _ResumeOs:
        def __getattr__(self, name):
            return getattr(os, name)

        def lstat(self, path, *args, **kwargs):
            candidate = Path(os.fsdecode(path))
            if candidate == root:
                seen.append(candidate)
                raise error
            return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(resume_support, 'os', _ResumeOs())
    return seen


def _prepare_unusable_root(root, tmp_path, kind, monkeypatch):
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if kind == 'regular-file':
        root.write_text('not a directory\n')
        return None
    if kind == 'valid-symlink':
        target = tmp_path.resolve() / 'elsewhere'
        target.mkdir(mode=0o700, exist_ok=True)
        root.symlink_to(target)
        return None
    if kind == 'broken-symlink':
        root.symlink_to(tmp_path.resolve() / 'missing-target')
        return None
    root.mkdir(mode=0o700, exist_ok=True)
    if kind == 'eacces':
        return _stub_resume_lstat(monkeypatch, root, PermissionError(errno.EACCES, 'Permission denied', str(root)))
    if kind == 'enotdir':
        return _stub_resume_lstat(monkeypatch, root, NotADirectoryError(errno.ENOTDIR, 'Not a directory', str(root)))
    raise AssertionError(f'unexpected kind: {kind}')


@pytest.mark.parametrize('kind', ['regular-file', 'valid-symlink', 'broken-symlink', 'eacces'])
def test_an_unusable_binding_directory_refuses_start_without_cold_start(app, ended_member, monkeypatch, tmp_path, kind):
    ended_member.create('claude')
    row, = app.desired_state.load().harnesses
    root = bound_session_root(app, row)
    seen = _prepare_unusable_root(root, tmp_path, kind, monkeypatch)

    with pytest.raises((DaemonRequestError, ValueError)):
        app.handle('agent.start', {'name': 'worker', 'harness': 'claude'})

    if seen is not None:
        assert seen == [root]
    assert not ended_member.host.launches and 'restoreStatus' not in _listed(app)
    assert not any(event == 'member.terminal.new_conversation' for event, _ in ended_member.logged)


@pytest.mark.parametrize('kind', ['regular-file', 'eacces', 'enotdir'])
def test_resume_guard_marks_reachable_unusable_binding_root_unusable(app, ended_member, monkeypatch, tmp_path, kind):
    ref = ended_member.create('claude')
    row, = app.desired_state.load().harnesses
    root = bound_session_root(app, row)
    assert app._has_saved_session(row, ref) is False
    seen = _prepare_unusable_root(root, tmp_path, kind, monkeypatch)

    with pytest.raises(DaemonRequestError) as refused:
        app._has_saved_session(row, ref)

    assert refused.value.code == 'RESUME_SESSION_NOT_FOUND'
    assert refused.value.data == {'reason': 'unusable'}
    if seen is not None:
        assert seen == [root]


@pytest.mark.parametrize('kind', ['valid-symlink', 'broken-symlink'])
def test_resume_guard_rejects_symlink_binding_root_before_and_at_lstat(app, ended_member, monkeypatch, tmp_path, kind):
    ref = ended_member.create('claude')
    row, = app.desired_state.load().harnesses
    root = bound_session_root(app, row)
    _prepare_unusable_root(root, tmp_path, kind, monkeypatch)

    with pytest.raises(ValueError, match='private agent home'):
        app._has_saved_session(row, ref)

    with monkeypatch.context() as bypassed:
        bypassed.setattr('mobe.core.runtime.ports.interface.binding_directory', lambda *_args: root)
        with pytest.raises(DaemonRequestError) as refused:
            app._has_saved_session(row, ref)

    assert refused.value.code == 'RESUME_SESSION_NOT_FOUND'
    assert refused.value.data == {'reason': 'unusable'}
    root.unlink()
    write_bound_session(root, 'claude', ref, row.cwd)
    assert app._has_saved_session(row, ref) is True


@pytest.mark.parametrize('harness', ['claude', 'pi'])
def test_missing_private_binding_directory_names_session_and_nothing_started(app, ended_member, harness):
    ref = ended_member.create(harness)
    row, = app.desired_state.load().harnesses
    root = bound_session_root(app, row)
    assert not root.exists()

    with pytest.raises(DaemonRequestError) as refused:
        app.handle('agent.start', {'name': 'worker', 'harness': harness, 'sessionRef': ref})

    assert refused.value.code == 'RESUME_SESSION_NOT_FOUND'
    assert refused.value.data == {'reason': 'not-found'}
    assert ref in str(refused.value) and 'nothing was started' in str(refused.value)
    assert not ended_member.host.launches
    assert app.desired_state.load().harnesses == (row,)

    write_bound_session(root, harness, ref, row.cwd)
    resumed = app.handle('agent.start', {'name': 'worker', 'harness': harness, 'sessionRef': ref})
    assert resumed['running'] and len(ended_member.host.launches) == 1


def test_implicit_missing_saved_session_refuses_cold_start(app, ended_member, monkeypatch):
    ended_member.create('claude')
    agent = app.agents.require('worker')
    monkeypatch.setattr(app, '_has_saved_session', lambda *_args, **_kwargs: False)

    with pytest.raises(DaemonRequestError, match='saved conversation cannot be continued') as refused:
        app.handle('agent.start', {
            'name': 'worker',
            'harness': 'claude',
            'expectedAgent': {'uri': agent.uri, 'actor': agent.actor, 'createdAtMs': agent.created_at_ms},
            'expectedCwd': agent.cwd,
            'expectedStopped': True,
        })

    assert refused.value.code == 'HARNESS_START_FAILED'
    assert not ended_member.host.launches
    assert 'saved conversation cannot be continued' in _listed(app)['startupFailure']['message']


def test_implicit_unusable_startup_failure_is_entity_fenced_and_clears_on_start(app, ended_member):
    written = []

    def twice(*given, **location):
        for name in ('1', '2'):
            written.append(_save(*given, name=name, **location))

    ended_member.create('pi', twice)
    with pytest.raises(DaemonRequestError, match='saved conversation cannot be continued') as refused:
        app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})

    assert refused.value.code == 'HARNESS_START_FAILED'
    assert not ended_member.host.launches
    listed = _listed(app)
    assert 'saved conversation cannot be continued' in listed['startupFailure']['message']

    agent = app.agents.require('worker')
    app._refused_starts[agent.actor] = ('stale-entity-token', app._refused_starts[agent.actor][1])
    assert 'startupFailure' not in _listed(app)

    app._refused_starts[agent.actor] = (agent.entity_token, {
        'operationId': 'start-refused:restored',
        'code': 'HARNESS_START_FAILED',
        'message': str(refused.value),
        'failedAtMs': 1,
    })
    assert 'startupFailure' in _listed(app)

    written[1].unlink()
    started = app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})
    assert started['running'] and 'startupFailure' not in _listed(app)


def test_cancelled_wake_and_entity_change_do_not_write_startup_failure(app, ended_member, monkeypatch):
    def twice(*given, **location):
        for name in ('1', '2'):
            _save(*given, name=name, **location)

    ended_member.create('pi', twice)
    real_has_saved = app._has_saved_session
    wake_active = True

    def cancel_during_scan(spec, session_ref):
        nonlocal wake_active
        try:
            return real_has_saved(spec, session_ref)
        finally:
            wake_active = False

    with monkeypatch.context() as patched:
        patched.setattr(app, '_has_saved_session', cancel_during_scan)
        outcome = app.start_agent({'name': 'worker', 'harness': 'pi'}, still=lambda: wake_active)

    assert outcome is None
    assert 'worker' not in getattr(app, '_refused_starts', {})
    assert 'startupFailure' not in _listed(app)
    assert not any(event == 'member.terminal.saved_session_unusable' for event, _ in ended_member.logged)

    agent = app.agents.require('worker')
    real_get = app.agents.get
    swapped = False

    def swap_entity_during_scan(spec, session_ref):
        nonlocal swapped
        try:
            return real_has_saved(spec, session_ref)
        finally:
            swapped = True

    with monkeypatch.context() as patched:
        patched.setattr(app, '_has_saved_session', swap_entity_during_scan)
        patched.setattr(
            app.agents,
            'get',
            lambda key: replace(agent, entity_token='replaced-token') if swapped and key == 'worker' else real_get(key),
        )
        with pytest.raises(DaemonRequestError) as mismatch:
            app.start_agent({'name': 'worker', 'harness': 'pi'}, still=lambda: True)

    assert mismatch.value.code == 'AGENT_INCARNATION_MISMATCH'
    assert 'worker' not in getattr(app, '_refused_starts', {})
    assert 'startupFailure' not in _listed(app)
    assert not any(event == 'member.terminal.saved_session_unusable' for event, _ in ended_member.logged)

    with pytest.raises(DaemonRequestError, match='saved conversation cannot be continued') as refused:
        app.handle('agent.start', {'name': 'worker', 'harness': 'pi'})

    assert refused.value.code == 'HARNESS_START_FAILED'
    assert 'saved conversation cannot be continued' in _listed(app)['startupFailure']['message']
    assert any(event == 'member.terminal.saved_session_unusable' for event, _ in ended_member.logged)
