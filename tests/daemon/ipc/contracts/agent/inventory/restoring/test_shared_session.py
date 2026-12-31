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
    assert app.desired_state.mark_harness_failed(row.harness, row.name, member=row.member)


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

    with pytest.raises(DaemonRequestError) as refused:
        app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi', 'sessionRef': other})

    assert refused.value.code == 'MODEL_RESUME_MISMATCH'
    assert (refused.value.data or {}).get('reason') == 'provenance-missing'
    assert len(ended_member.host.launches) == 1
    assert _listed(app)['sessionInUse'] == [{'member': 'second', 'usedBy': 'first'}]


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
    app.desired_state.remove_harness(second.harness, second.name, member=second.member)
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


def test_early_precommit_refusal_does_not_leak_fresh_start_intent(app, ended_member, pair, monkeypatch):
    ref, first, second = pair()
    first_process = ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)

    def fail_home(_agent):
        raise DaemonRequestError('AGENT_ERROR', 'unsafe private workspace')

    with monkeypatch.context() as blocked:
        blocked.setattr(app, '_prepare_managed_agent_home', fail_home)
        with pytest.raises(DaemonRequestError, match='unsafe private workspace'):
            app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

    assert not getattr(app, '_fresh_start_sessions', {})
    assert len(ended_member.host.launches) == 1

    first_process.stop()
    ended_member.launch(replace(second, session_ref=None))
    argv, _ = ended_member.host.launches[-1]
    assert argv[argv.index('--session-id') + 1] == ref
    assert not any(event == 'member.terminal.new_conversation' for event, _ in ended_member.logged)


def test_unowned_launch_with_same_member_ignores_foreign_fresh_intent(app, ended_member, pair, monkeypatch):
    ref, first, second = pair()
    first_process = ended_member.launch(first)
    foreign_op = 'lifecycle-start:foreign-op'
    app.__dict__.setdefault('_fresh_start_sessions', {})[foreign_op] = (
        'pi', 'worker', 'second', app.agents.require('worker').entity_token, ref,
    )

    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(replace(second, session_ref=None))

    assert len(ended_member.host.launches) == 1
    assert foreign_op in app._fresh_start_sessions

    _give_up(app, second)

    def fail_home(_agent):
        raise DaemonRequestError('AGENT_ERROR', 'unsafe private workspace')

    with monkeypatch.context() as blocked:
        blocked.setattr(app, '_prepare_managed_agent_home', fail_home)
        with pytest.raises(DaemonRequestError, match='unsafe private workspace'):
            app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

    assert foreign_op in app._fresh_start_sessions

    first_process.stop()
    ended_member.launch(replace(second, session_ref=None))
    argv, _ = ended_member.host.launches[-1]
    assert argv[argv.index('--session-id') + 1] == ref
    assert not any(event == 'member.terminal.new_conversation' for event, _ in ended_member.logged)
    assert foreign_op in app._fresh_start_sessions


def _wait_terminal_operation(coordinator, operation_id, *, timeout=10.0):
    import time
    from mobe.core.app.lifecycle_manager import LifecycleState

    terminal = {LifecycleState.COMPLETED, LifecycleState.COMPENSATED, LifecycleState.FAILED}
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            receipt = coordinator.result(operation_id)
        except KeyError:
            receipt = None
        if receipt is not None and receipt.state in terminal and not coordinator.operation_in_flight(operation_id):
            return receipt
        time.sleep(0.01)
    raise AssertionError(f'operation {operation_id} did not settle and leave coordinator flight')


def test_late_reservation_after_submit_unknown_still_runs_fresh_only(app, ended_member, pair, monkeypatch):
    from mobe.core.app.lifecycle_manager import LifecycleState

    ref, first, second = pair()
    ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)

    coordinator = app._lifecycle_manager
    entered, release = Event(), Event()
    real_reserve = coordinator._store.reserve

    def paused_reserve(operation):
        entered.set()
        assert release.wait(10.0)
        return real_reserve(operation)

    try:
        with monkeypatch.context() as paused:
            paused.setattr(coordinator, '_reservation_timeout', 0.05)
            paused.setattr(coordinator._store, 'reserve', paused_reserve)
            with pytest.raises(DaemonRequestError) as unknown:
                app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

        assert unknown.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
        op_id = (unknown.value.data or {}).get('operationId')
        assert op_id and entered.wait(5.0)
        assert op_id in getattr(app, '_fresh_start_sessions', {})
        assert len(ended_member.host.launches) == 1

        release.set()
        receipt = _wait_terminal_operation(coordinator, op_id)
    finally:
        release.set()

    assert receipt.state is LifecycleState.COMPLETED
    assert len(ended_member.host.launches) == 2
    (_, _), (argv, _) = ended_member.host.launches
    assert argv[argv.index('--session-id') + 1] != ref
    assert any(
        event == 'member.terminal.new_conversation' and fields.get('previousSessionRef') == ref
        for event, fields in ended_member.logged
    )
    assert op_id not in getattr(app, '_fresh_start_sessions', {})


def test_lost_fresh_intent_for_admitted_pi_operation_fails_closed_without_launch(app, ended_member, pair, monkeypatch):
    from mobe.core.app.lifecycle_manager import LifecycleState

    ref, first, second = pair()
    first_process = ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)

    coordinator = app._lifecycle_manager
    entered, release = Event(), Event()
    real_reserve = coordinator._store.reserve

    def paused_reserve(operation):
        entered.set()
        assert release.wait(10.0)
        return real_reserve(operation)

    try:
        with monkeypatch.context() as paused:
            paused.setattr(coordinator, '_reservation_timeout', 0.05)
            paused.setattr(coordinator._store, 'reserve', paused_reserve)
            with pytest.raises(DaemonRequestError) as unknown:
                app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

        assert unknown.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
        op_id = (unknown.value.data or {}).get('operationId')
        assert op_id and entered.wait(5.0)
        app.__dict__.get('_fresh_start_sessions', {}).clear()
        first_process.stop()

        release.set()
        receipt = _wait_terminal_operation(coordinator, op_id)
    finally:
        release.set()

    assert receipt.state in {LifecycleState.COMPENSATED, LifecycleState.FAILED}
    assert receipt.error_code == 'HARNESS_START_FAILED'
    assert 'Cannot confirm whether this Pi start replaces the existing conversation' in (receipt.error or '')
    assert len(ended_member.host.launches) == 1
    assert not any(event == 'member.terminal.new_conversation' for event, _ in ended_member.logged)


def _wait_not_in_flight(coordinator, operation_id, *, timeout=10.0):
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not coordinator.operation_in_flight(operation_id):
            return
        time.sleep(0.01)
    raise AssertionError(f'operation {operation_id} stayed in flight')


def test_late_reservation_rejection_after_submit_unknown_clears_only_that_marker(app, ended_member, pair, monkeypatch):
    import sqlite3

    ref, first, second = pair()
    ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)

    other_op = 'lifecycle-start:other-in-flight'
    app.__dict__.setdefault('_fresh_start_sessions', {})[other_op] = (
        'pi', 'worker', 'second', app.agents.require('worker').entity_token, ref,
    )
    coordinator = app._lifecycle_manager
    entered, release, rejections = Event(), Event(), []

    def rejecting_reserve(_operation):
        entered.set()
        assert release.wait(10.0)
        rejections.append('database is locked')
        raise sqlite3.OperationalError('database is locked')

    try:
        with monkeypatch.context() as paused:
            paused.setattr(coordinator, '_reservation_timeout', 0.05)
            paused.setattr(coordinator._store, 'reserve', rejecting_reserve)
            with pytest.raises(DaemonRequestError) as unknown:
                app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

        assert unknown.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
        op_id = (unknown.value.data or {}).get('operationId')
        assert op_id and entered.wait(5.0)
        assert op_id in getattr(app, '_fresh_start_sessions', {})
        assert other_op in app._fresh_start_sessions
        assert len(ended_member.host.launches) == 1

        release.set()
        _wait_not_in_flight(coordinator, op_id)
    finally:
        release.set()

    assert rejections == ['database is locked']
    assert op_id not in getattr(app, '_fresh_start_sessions', {})
    assert other_op in app._fresh_start_sessions
    assert len(ended_member.host.launches) == 1
    with pytest.raises(KeyError):
        coordinator.result(op_id)


def test_late_post_reservation_terminal_failure_clears_only_that_marker(app, ended_member, pair, monkeypatch):
    from mobe.core.app.lifecycle_manager import LifecycleState

    ref, first, second = pair()
    ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)

    other_op = 'lifecycle-start:other-in-flight'
    app.__dict__.setdefault('_fresh_start_sessions', {})[other_op] = (
        'pi', 'worker', 'second', app.agents.require('worker').entity_token, ref,
    )
    coordinator = app._lifecycle_manager
    entered, release = Event(), Event()
    real_reserve = coordinator._store.reserve

    def paused_reserve(operation):
        entered.set()
        assert release.wait(10.0)
        return real_reserve(operation)

    def fail_terminal(*_args, **_kwargs):
        raise RuntimeError('simulated late terminal host refusal')

    try:
        with monkeypatch.context() as patched:
            patched.setattr(coordinator, '_reservation_timeout', 0.05)
            patched.setattr(coordinator._store, 'reserve', paused_reserve)
            patched.setattr(ended_member.host, 'ensure_running_and_run_terminal', fail_terminal)
            with pytest.raises(DaemonRequestError) as unknown:
                app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

            assert unknown.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
            op_id = (unknown.value.data or {}).get('operationId')
            assert op_id and entered.wait(5.0)
            assert op_id in getattr(app, '_fresh_start_sessions', {})

            release.set()
            receipt = _wait_terminal_operation(coordinator, op_id)
    finally:
        release.set()

    assert receipt.state in {LifecycleState.COMPENSATED, LifecycleState.FAILED}
    assert receipt.error_code == 'TERMINAL_HOST_UNAVAILABLE'
    assert 'private terminal host is unavailable' in (receipt.error or '')
    assert len(ended_member.host.launches) == 1
    assert op_id not in getattr(app, '_fresh_start_sessions', {})
    assert other_op in app._fresh_start_sessions


def test_rejected_duplicate_request_does_not_clear_in_flight_same_op_intent(app, ended_member, pair, monkeypatch):
    from mobe.core.app.lifecycle_manager import LifecycleOperation, LifecycleOperationConflict, LifecycleState

    ref, first, second = pair()
    ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)

    coordinator = app._lifecycle_manager
    entered, release = Event(), Event()
    real_reserve = coordinator._store.reserve
    calls = 0

    def reserve_first_slow_second_conflict(operation):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            assert release.wait(10.0)
            return real_reserve(operation)
        raise LifecycleOperationConflict('competing request rejected before first reservation finished')

    try:
        with monkeypatch.context() as patched:
            patched.setattr(coordinator, '_reservation_timeout', 0.05)
            patched.setattr(coordinator._store, 'reserve', reserve_first_slow_second_conflict)
            with pytest.raises(DaemonRequestError) as unknown:
                app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

            assert unknown.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
            op_id = (unknown.value.data or {}).get('operationId')
            assert op_id and entered.wait(5.0)

            competing = LifecycleOperation.create(op_id, app._lifecycle_spec(replace(second, session_ref=ref)))
            with pytest.raises(LifecycleOperationConflict, match='competing request rejected'):
                coordinator.submit(competing)

            assert coordinator.operation_in_flight(op_id) is True
            assert op_id in getattr(app, '_fresh_start_sessions', {})

            with monkeypatch.context() as full:
                full.setattr(coordinator, '_capacity', 1)
                with pytest.raises(DaemonRequestError) as overloaded:
                    app._ipc_lifecycle_start(
                        'lifecycle.start',
                        {
                            'provider': 'pi',
                            'name': 'worker',
                            'member': 'second',
                            'headless': False,
                            'cwd': second.cwd,
                            'operationId': op_id,
                            'model': second.model,
                            'modelProvider': second.model_provider,
                            'modelBinding': dict(second.model_binding),
                        },
                    )

            assert overloaded.value.code == 'DAEMON_START_FAILED'
            assert coordinator.operation_in_flight(op_id) is True
            assert op_id in getattr(app, '_fresh_start_sessions', {})

            release.set()
            receipt = _wait_terminal_operation(coordinator, op_id)
    finally:
        release.set()

    assert receipt.state is LifecycleState.COMPLETED
    assert len(ended_member.host.launches) == 2
    (_, _), (argv, _) = ended_member.host.launches
    assert argv[argv.index('--session-id') + 1] != ref
    assert op_id not in getattr(app, '_fresh_start_sessions', {})


def test_same_op_retry_paused_before_submit_keeps_fresh_intent_when_first_rejects(app, ended_member, pair, monkeypatch):
    import sqlite3
    import time
    from mobe.core.app.lifecycle_manager import LifecycleState

    ref, first, second = pair()
    ended_member.launch(first)
    with pytest.raises(Exception, match=BUSY):
        ended_member.launch(second)
    _give_up(app, second)

    coordinator = app._lifecycle_manager
    a_entered, a_release = Event(), Event()
    b_before_submit, b_allow_submit = Event(), Event()
    real_reserve, real_submit = coordinator._store.reserve, coordinator.submit
    reserve_calls, a_rejections, b_outcome = [], [], []

    def reserve_a_rejects_b_commits(operation):
        reserve_calls.append(operation.operation_id)
        if len(reserve_calls) == 1:
            a_entered.set()
            assert a_release.wait(10.0)
            a_rejections.append('transient reserve failure')
            raise sqlite3.OperationalError('transient reserve failure')
        return real_reserve(operation)

    def pause_b_before_submit(operation):
        b_before_submit.set()
        assert b_allow_submit.wait(10.0)
        return real_submit(operation)

    b_thread = None
    try:
        with monkeypatch.context() as patched:
            patched.setattr(coordinator, '_reservation_timeout', 0.05)
            patched.setattr(coordinator._store, 'reserve', reserve_a_rejects_b_commits)
            with pytest.raises(DaemonRequestError) as unknown:
                app.handle('agent.start', {'name': 'worker', 'member': 'second', 'harness': 'pi'})

            assert unknown.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
            op_id = (unknown.value.data or {}).get('operationId')
            assert op_id and a_entered.wait(5.0)
            assert op_id in getattr(app, '_fresh_start_sessions', {})

            patched.setattr(coordinator, '_reservation_timeout', 2.0)
            patched.setattr(coordinator, 'submit', pause_b_before_submit)

            def run_retry_b():
                try:
                    b_outcome.append(app._ipc_lifecycle_start(
                        'lifecycle.start',
                        {
                            'provider': 'pi',
                            'name': 'worker',
                            'member': 'second',
                            'headless': False,
                            'cwd': second.cwd,
                            'operationId': op_id,
                            'model': second.model,
                            'modelProvider': second.model_provider,
                            'modelBinding': dict(second.model_binding),
                        },
                    ))
                except BaseException as error:  # noqa: BLE001
                    b_outcome.append(error)

            b_thread = Thread(target=run_retry_b)
            b_thread.start()
            assert b_before_submit.wait(5.0)

            a_release.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                with coordinator._condition:
                    if not coordinator._incoming and coordinator._reserving == 0:
                        break
                time.sleep(0.01)
            else:
                raise AssertionError('first reservation rejection did not finish')

            assert a_rejections == ['transient reserve failure']
            assert op_id not in coordinator._owned
            assert coordinator.operation_in_flight(op_id) is True
            assert op_id in getattr(app, '_fresh_start_sessions', {})
            assert len(ended_member.host.launches) == 1

            b_allow_submit.set()
            b_thread.join(15.0)
            assert not b_thread.is_alive()
            receipt = _wait_terminal_operation(coordinator, op_id)
    finally:
        a_release.set()
        b_allow_submit.set()
        if b_thread is not None:
            b_thread.join(5.0)

    assert len(b_outcome) == 1 and isinstance(b_outcome[0], dict) and b_outcome[0].get('ok') is True, b_outcome
    assert receipt.state is LifecycleState.COMPLETED
    assert len(ended_member.host.launches) == 2
    (_, _), (argv, _) = ended_member.host.launches
    assert argv[argv.index('--session-id') + 1] != ref
    assert any(
        event == 'member.terminal.new_conversation' and fields.get('previousSessionRef') == ref
        for event, fields in ended_member.logged
    )
    assert op_id not in getattr(app, '_fresh_start_sessions', {})
    assert not coordinator.operation_in_flight(op_id)
