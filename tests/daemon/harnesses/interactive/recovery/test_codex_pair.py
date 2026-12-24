"""Codex member recovery and operator attach through the daemon and private hc."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.terminals.client.rpc import HcClient
from mobe.core.app.terminals.supervisor.naming import member_terminal_labels, member_terminal_name
from mobe.kernel import HarnessLaunchSpec, hc_core_socket_path
from tests.support.restore_round import restore_harnesses
from tests.daemon.application.restore.test_daemon_harness_recovery import _RecordingHarnesses, _application
from tests.daemon.terminals.fake_hc.server import FakeHcServer


@pytest.fixture(autouse=True)
def terminal_agents(monkeypatch):
    """These cases start or save terminal Agents, which Windows refuses first (#2772)."""

    monkeypatch.setattr("mobe.core.app.terminals.members.terminal_agents_supported", lambda: True)


@pytest.fixture
def pair(tmp_path_factory, own_daemon_application, monkeypatch):
    app = own_daemon_application(_application(tmp_path_factory.mktemp('hc')))
    row = HarnessLaunchSpec('codex', 'writer', False, member='editor', session_ref=str(uuid4()))
    app.desired_state.upsert_harness(row)
    agent = SimpleNamespace(agent_id='local-agent', actor=row.name)
    monkeypatch.setattr(app.agents, 'get', lambda name: agent if name == row.name else None)
    monkeypatch.setattr(app, '_classify_restore_specs', lambda specs: specs)
    app._harnesses = _RecordingHarnesses()
    endpoint = hc_core_socket_path(app.mobe_home)
    client = HcClient(endpoint)
    launch_id = uuid4().hex
    with FakeHcServer(endpoint) as server:
        def launch(role, generation=launch_id):
            parts = agent.agent_id, row.member, role
            labels = member_terminal_labels(*parts, 'config')
            labels['mobe.launch_id'] = generation
            return client.terminal_run(['codex'], labels=labels, name=member_terminal_name(*parts))
        yield SimpleNamespace(app=app, row=row, launch=launch, server=server, client=client,
                              params={'name': row.name, 'member': row.member})


def test_viewer_requires_matching_pair_and_only_selects_tui(pair):
    from mobe.core.app.terminals.members import _resolve_attach

    pair.launch('app-server')
    assert _resolve_attach(pair.app, pair.params) == ({'state': 'pending'}, None)
    tui = pair.launch('tui')
    receipt, observed = _resolve_attach(pair.app, pair.params)
    assert receipt['state'] == 'attach' and receipt['terminal'] != tui.address
    assert observed.ref == tui.address and observed.key.role == 'tui'


@pytest.mark.parametrize('ended', ['app-server', 'tui'])
def test_either_program_exit_shelves_one_row_and_cleans_pair(pair, ended):
    records = {role: pair.launch(role) for role in ('app-server', 'tui')}
    pair.server.finish_terminal(records[ended].address, exit_code=1, reason='exited')
    restore_harnesses(pair.app)
    restore_harnesses(pair.app)
    assert pair.app._harnesses.calls == 0
    retained, = pair.app.desired_state.load().harnesses
    assert (retained.status, retained.session_ref) == ('stopped', pair.row.session_ref)
    assert not pair.client.terminal_list(all=True)


def test_mismatched_live_generations_defer_without_stopping_either(pair):
    pair.launch('app-server')
    pair.launch('tui', uuid4().hex)
    restore_harnesses(pair.app)
    assert pair.app._harnesses.calls == 0
    assert pair.app.agent_tui_attach(pair.params) == {'state': 'pending'}
    assert len(pair.client.terminal_list(all=False)) == 2
    assert pair.app.desired_state.load().harnesses == (pair.row,)


@pytest.mark.parametrize('failed_role', ['connect', 'tui'])
def test_second_role_failure_removes_only_this_generation(pair, failed_role):
    from mobe.core.app.terminals.supervisor.pair import launch_pair
    from mobe.core.app.terminals.members import member_supervisor
    from mobe.core.runtime.ports import MemberTerminalKey

    key = MemberTerminalKey('local-agent', pair.row.member, 'tui')
    supervisor = member_supervisor(pair.app)
    generation = uuid4()
    calls = []

    def run(role):
        calls.append(role)
        if role == failed_role:
            raise RuntimeError('controlled failure')
        return pair.launch(role, generation.hex)

    def connect():
        calls.append('connect')
        if failed_role == 'connect':
            raise RuntimeError('controlled failure')

    with pytest.raises(RuntimeError, match='controlled failure'):
        launch_pair(supervisor, key, generation, run, connect)
    assert calls == (['app-server', 'connect'] if failed_role == 'connect' else ['app-server', 'connect', 'tui'])
    assert pair.client.terminal_list(all=True) == ()
