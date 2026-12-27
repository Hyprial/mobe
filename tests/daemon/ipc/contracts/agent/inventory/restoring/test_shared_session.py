"""One Pi conversation is open in one member at a time; the second one is told who has it.

Two Pi programs with one session file lose turns: each sees only its own, and the next start continues only the last
writer's branch. The terminals decide who has a conversation, so a restarted daemon knows it too.
"""

from dataclasses import replace
from threading import Barrier, Event, Thread, local
from uuid import uuid4

import pytest

from mobe.cli.output.status import render_agent_list
from mobe.core.runtime.agent.interface import NEW_CONVERSATION_NOTE
from mobe.core.runtime.ports import TerminalEvidence
from mobe.kernel import DaemonRequestError
from tests.support.members.model_binding import bind_launch, bound_session_root, write_bound_session

from .test_missing_session import _listed
from .test_missing_session import ended_member as ended_member

BUSY = 'in use by member first'
SAID = '成员 second 没有启动：会话正被成员 first 使用'


@pytest.fixture
def pair(app, ended_member):
    """Rows of two members with one conversation, as a restarted daemon finds them."""

    def create(*, saved=True, status='running'):
        ref = ended_member.create('pi')
        row = next(row for row in app.desired_state.load().harnesses if row.harness == 'pi')
        rows = [bind_launch(app, replace(row, member=name, status=status)) for name in ('first', 'second')]
        for each in rows:
            if saved:
                write_bound_session(bound_session_root(app, each), 'pi', ref, each.cwd)
            app.desired_state.upsert_harness(each)
        return ref, *rows

    return create


def _give_up(app, row):
    app.desired_state.upsert_harness(replace(row, status='failed'))


@pytest.mark.parametrize('saved', [True, False], ids=['saved conversation', 'both new with one id'])
def test_of_two_members_started_at_the_same_moment_exactly_one_gets_the_conversation(app, ended_member, pair, saved):
    _, first, second = pair(saved=saved)
    host, together, seen, second_seen = ended_member.host, Barrier(2, timeout=20), local(), Event()
    snapshot, run = host.member_snapshot, host.ensure_running_and_run_terminal
    outcome = {}

    def both_are_here(key):
        if not getattr(seen, 'waited', False):
            seen.waited = True
            together.wait()
        return snapshot(key)

    def held_open(argv, **kwargs):
        if host.launches:
            second_seen.set()
        terminal = run(argv, **kwargs)
        assert second_seen.wait(20)
        return terminal

    def start(row):
        try:
            outcome[row.member] = ended_member.launch(row)
        except Exception as error:  # noqa: BLE001
            outcome[row.member] = error
        second_seen.set()

    host.member_snapshot, host.ensure_running_and_run_terminal = both_are_here, held_open
    threads = [Thread(target=start, args=(row,)) for row in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    refused = [name for name, result in outcome.items() if isinstance(result, Exception)]
    assert len(outcome) == 2 and len(refused) == 1 and len(host.launches) == 1, outcome
    winner, = set(outcome) - set(refused)
    assert f'in use by member {winner}' in str(outcome[refused[0]])


def test_a_restore_says_who_has_the_conversation_and_a_manual_start_works_afterwards(app, ended_member, pair):
    ref, first, second = pair()
    ended_member.launch(first)

    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)

    row = _listed(app)
    assert row['sessionInUse'] == [{'member': 'second', 'usedBy': 'first'}]
    assert SAID in str(render_agent_list({'agents': [row]}))
    noted, = (fields for event, fields in ended_member.logged if event == 'member.terminal.session_in_use')
    assert (noted['member'], noted['usedBy'], noted['sessionRef']) == ('second', 'first', ref)

    _give_up(app, second)
    result = app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})
    (_, _), (argv, _) = ended_member.host.launches
    assert result['running'] and argv[argv.index('--session-id') + 1] != ref
    assert NEW_CONVERSATION_NOTE in result['warnings'] and 'sessionInUse' not in _listed(app)


def test_a_manual_start_with_another_conversation_works_after_a_refusal(app, ended_member, pair):
    _, first, second = pair()
    ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)
    other = str(uuid4())
    write_bound_session(bound_session_root(app, second), 'pi', other, second.cwd, name='2')

    app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi', 'sessionRef': other})

    argv, _ = ended_member.host.launches[-1]
    assert argv[argv.index('--session-id') + 1] == other and 'sessionInUse' not in _listed(app)


def test_naming_the_conversation_of_a_running_member_is_refused_with_both_ways_out(app, ended_member, pair):
    ref, first, second = pair()
    ended_member.launch(first)
    _give_up(app, second)

    with pytest.raises(DaemonRequestError, match=BUSY) as refused:
        app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi', 'sessionRef': ref})

    assert refused.value.code == 'MODEL_SESSION_BUSY'
    assert 'Stop that member' in str(refused.value) and 'without --resume' in str(refused.value)
    assert len(ended_member.host.launches) == 1


def test_a_message_does_not_open_a_second_program_on_the_conversation(app, ended_member, pair):
    _, first, second = pair()
    ended_member.launch(first)
    stopped = replace(second, status='stopped')
    assert stopped in app.desired_state.upsert_harness(stopped).harnesses

    with pytest.raises(DaemonRequestError, match=BUSY):
        app.start_agent({'name': 'worker', 'member': 'second', 'harness': 'pi'}, still=lambda: True)

    assert len(ended_member.host.launches) == 1
    assert _listed(app)['sessionInUse'] == [{'member': 'second', 'usedBy': 'first'}]


@pytest.mark.parametrize('ending', ['stopped by the user', 'program ended'])
@pytest.mark.parametrize('daemon', ['same', 'started again'])
def test_the_conversation_is_free_once_the_first_program_is_gone(app, ended_member, pair, ending, daemon):
    ref, first, second = pair()
    process = ended_member.launch(first)
    launch = ended_member.launch if daemon == 'same' else ended_member.reconnect()
    with pytest.raises(Exception, match=BUSY):
        launch(second)

    if ending == 'program ended':
        ended_member.host.rows = tuple(
            replace(row, evidence=TerminalEvidence.PROGRAM_ENDED) for row in ended_member.host.rows)
    else:
        process.stop()

    assert 'sessionInUse' not in _listed(app)
    launch(second)
    argv, _ = ended_member.host.launches[-1]
    assert argv[argv.index('--session-id') + 1] == ref and 'sessionInUse' not in _listed(app)


def test_the_list_forgets_the_refusal_when_the_first_member_stops_and_a_manual_start_continues(app, ended_member, pair):
    ref, first, second = pair()
    process = ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    assert _listed(app)['sessionInUse'] == [{'member': 'second', 'usedBy': 'first'}]

    process.stop()
    row = _listed(app)
    assert 'sessionInUse' not in row and '使用' not in str(render_agent_list({'agents': [row]}))
    app.desired_state.upsert_harness(replace(second, status='stopped'))
    result = app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

    argv, _ = ended_member.host.launches[-1]
    assert result['running'] and argv[argv.index('--session-id') + 1] == ref


@pytest.mark.parametrize('gone', ['first', 'second'])
def test_a_deleted_member_is_not_named(app, ended_member, pair, gone):
    _, first, second = pair()
    process = ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    if gone == 'first':
        process.stop()
    app.desired_state.remove_harness('pi', 'worker', member=gone)

    assert 'sessionInUse' not in _listed(app)
