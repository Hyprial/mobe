from dataclasses import replace

from mobe.core.app.terminals.supervisor.supervisor import PrivateCoreSupervisor
from mobe.core.runtime.ports import MemberTerminalKey
from tests.daemon.terminals.fake_hc.server import FakeHcServer, fake_hc_endpoint
from tests.daemon.terminals.supervisor.test_supervisor_lifecycle import _lock, _wait_until


def test_the_folder_question_and_the_time_without_a_report(tmp_path):
    server = FakeHcServer(fake_hc_endpoint(tmp_path / 'state' / 'hc' / 'core' / 'hc.sock'))
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock(), active_launch_rows=[('a', 'm')])
    try:
        terminal = supervisor.ensure_running_and_run_terminal(['test'], agent_id='a', member='m', role='tui', spec_digest='')
        (observed,) = supervisor.member_snapshot(MemberTerminalKey('a', 'm', 'tui'))
        assert supervisor.member_status(observed) is None
        assert supervisor.member_started_ms(observed) == server._terminals[terminal.address].created_ms > 0
        assert supervisor.member_started_ms(replace(observed, launch_id='old-launch')) is None
        for message, kind in (('trust this folder', 'trust'), ('run a command', 'permission')):
            server.emit_status(terminal.address, {'state': 'blocked', 'kind': 'permission', 'msg': message})
            _wait_until(lambda kind=kind: (supervisor.member_status(observed) or ())[:2] == ('blocked', kind))
            assert supervisor.member_started_ms(observed) is None
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()
    assert supervisor.member_started_ms(observed) is None


def test_status_events_project_only_the_current_member_launch(tmp_path):
    endpoint = fake_hc_endpoint(tmp_path / 'state' / 'hc' / 'core' / 'hc.sock')
    server = FakeHcServer(endpoint)
    supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock(), active_launch_rows=[{'agent_id': 'a', 'member': 'm'}])
    try:
        terminal = supervisor.ensure_running_and_run_terminal(['test'], agent_id='a', member='m', role='tui', spec_digest='digest')
        (observed,) = supervisor.member_snapshot(MemberTerminalKey('a', 'm', 'tui'))
        def read():
            return supervisor.member_status(observed)

        assert read() is None
        server.emit_status(terminal.address, {'state': 'working'})
        _wait_until(lambda: read() is not None and read()[0] == 'working')
        blocked_since = None
        for kind in ('permission', 'question', 'auth'):
            server.emit_status(terminal.address, {'state': 'blocked', 'kind': kind})
            _wait_until(lambda: read() is not None and read()[:2] == ('blocked', kind))
            since = read()[2]
            if blocked_since is None:
                blocked_since = since
            assert since == blocked_since == server._terminals[terminal.address].status_ms
            server.emit_event('status', terminal.address, {'status': {'state': 'idle'}}, seq=0)
            assert read() == ('blocked', kind, since)
            assert supervisor.member_status(replace(observed, launch_id='old-launch')) is None
            assert supervisor.member_status(replace(observed, core_id='old-core')) is None
            assert supervisor.member_status(replace(observed, process_pid=-1)) is None
        server.emit_missed([terminal], seq=40)
        _wait_until(lambda: read() is None)
        server.simulate_core_restart()
        _wait_until(lambda: read() == ('blocked', 'auth', blocked_since))
        server.emit_status(terminal.address, {'state': 'idle'})
        _wait_until(lambda: read() is not None and read()[0] == 'idle')
        supervisor.close_for_daemon_shutdown()
        assert read() is None
        supervisor = PrivateCoreSupervisor(tmp_path, lock=_lock(), active_launch_rows=[('a', 'm')])
        supervisor.observe_existing_member(observed)
        assert read() is not None and read()[0] == 'idle'
        assert [frame['method'] for frame in server.frames].count('terminal.run') == 1
    finally:
        supervisor.close_for_daemon_shutdown()
        server.close()
