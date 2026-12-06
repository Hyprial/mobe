"""Codex pair ownership through the production connector and lifecycle confirmation."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness.codex import interface
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
from mobe.core.runtime.ports import TerminalEvidence
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.daemon.lifecycle.lifecycle.ports.support import _request
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig


@pytest.fixture
def adopted_pair(rig, monkeypatch, tmp_path):
    ctx = SimpleNamespace(roots=SimpleNamespace(native_root=tmp_path))
    clients = []
    carriers = []
    session = 'first-native-thread'

    def client():
        item = SimpleNamespace(disconnects=0, expectations=[])
        def read(expected=None):
            item.expectations.append(expected)
            return session
        def disconnect():
            item.disconnects += 1
        item.member_thread = read
        item.connect = lambda: None
        item.disconnect = disconnect
        clients.append(item)
        return item

    def prepare(spec, **kwargs):
        assert kwargs['context'] == ctx and kwargs['session_ref'] is None
        return SimpleNamespace(server_argv=('codex', 'app-server'), tui_argv=('codex', '--remote'),
                               environment={}, client=client())

    def create_carrier(server, *, binding, state_path, **kwargs):
        assert binding.session_ref == session and Path(state_path).parent.is_dir()
        item = SimpleNamespace(started=False, stopped=False, submission_port=kwargs['submission_port'],
                               worker_request=kwargs['worker_request'])
        item.start = lambda: setattr(item, 'started', True)
        def stop(*, disconnect):
            item.stopped = True
            disconnect()
        item.stop = stop
        carriers.append(item)
        return item

    monkeypatch.setattr(interface, 'prepare_codex_terminals', prepare)
    monkeypatch.setattr(interface, 'connect_codex_member', lambda *a, **kw: client())
    monkeypatch.setattr(interface, 'create_member_carrier', create_carrier)
    spec = replace(rig.spec, harness='codex', command=(str(tmp_path / 'codex'),))
    request = _request('codex-fresh', 0, EnsureHarnessCommand('start', HarnessLaunchProjection(
        spec.harness, spec.name, False, member=spec.member, cwd=spec.cwd, command=spec.command)))
    provenance, _ = rig.desired.apply_harness_lifecycle(request)
    connector, launcher = rig.boot('codex', ctx)
    connector.app._logger = SimpleNamespace(bind=lambda **fields: fields)
    connector.app._canonical_harness_uri = lambda name, spec: 'agent:owner:node:worker'
    connector.app._agent_liveness = SimpleNamespace(binding=lambda actor: None)
    process = launcher.start(spec)
    assert process.session_ref == session and clients[0].expectations == [None]
    assert [row.key.role for row in rig.host.rows] == ['app-server', 'tui']
    expected_parent = connector.app.state_dir / 'hc' / 'codex' / 'durable-id' / 'editor'
    assert process.directory == expected_parent / process.binding.launch_id
    assert (process.directory / 'session-ref').read_text() == session
    durable = replace(spec, session_ref=session)
    assert rig.desired.confirm_harness_lifecycle(request.attempt_token, provenance.resource_token, durable)
    assert process.running and carriers[0].started
    connector.close()
    assert clients[0].disconnects == 1 and carriers[0].stopped and not rig.host.removed
    replacement, next_launcher = rig.boot('codex', ctx)
    adopted = next_launcher.start(durable)
    assert clients[1].expectations == [session] and carriers[1].started and len(rig.host.launches) == 2
    assert adopted.binding == process.binding
    return adopted, replacement, durable


@pytest.mark.parametrize('ended', ['tui', 'app-server'])
def test_confirm_native_thread_adopt_pair_and_retain_on_either_exit(rig, adopted_pair, ended):
    adopted, replacement, durable = adopted_pair
    rig.host.rows = tuple(replace(r, evidence=TerminalEvidence.PROGRAM_ENDED) if r.key.role == ended else r
                          for r in rig.host.rows)
    assert not adopted.running and not replacement.automatic_restore_allowed(durable)
    assert len(rig.host.removed) == 2 and not rig.host.rows
    assert replace(durable, status='stopped') in rig.desired.load().harnesses


@pytest.mark.parametrize('evidence', [TerminalEvidence.PROGRAM_ENDED, TerminalEvidence.HOST_LOST])
def test_explicit_stop_cleans_remaining_role(rig, adopted_pair, evidence):
    process, _, _ = adopted_pair
    server, tui = rig.host.rows
    rig.host.rows = (replace(server, evidence=evidence), tui)
    process.stop()
    assert not rig.host.rows
    assert len(rig.host.removed) == 2


def test_submission_port_binds_attempts_to_the_current_member(adopted_pair, monkeypatch):
    from unittest.mock import Mock

    from mobe.kernel import DaemonRequestError

    process, owner, _ = adopted_pair
    port = process.relay.carrier.submission_port
    assert port is not None
    binding = process.binding
    keys = (binding.actor, 'old-inbox-key')
    monkeypatch.setattr(owner.app, '_consumer_read_keys', lambda actor: keys if actor == binding.actor else (), raising=False)
    inbox = Mock()
    monkeypatch.setattr(owner, 'inbox', inbox)
    args = (binding.actor, binding.member, binding.launch_id, 'original')
    assert port.reserve('original', ('original', 'second'), 'signed-cursor', expected_attempt=2) is inbox.reserve_member_delivery.return_value
    inbox.reserve_member_delivery.assert_called_once_with(*args, ('original', 'second'), batch_cursor='signed-cursor', recipient_keys=keys, expected_attempt=2)
    assert port.confirm('original', 3, 'turn') is inbox.confirm_member_delivery.return_value
    inbox.confirm_member_delivery.assert_called_once_with(*args, 3, 'turn')
    own = {'seq': 11, 'member': binding.member, 'state': 'retry_authorized', 'attempt': 2}
    inbox.member_deliveries.return_value = [own]
    assert port.deliveries(after=10, limit=2) == [own]
    inbox.member_deliveries.assert_called_once_with(binding.actor, binding.member, after=10, limit=2)
    monkeypatch.setattr(process, '_current', lambda: None)
    with pytest.raises(DaemonRequestError):
        port.reserve('original', ('original',), 'signed-cursor')
    with pytest.raises(DaemonRequestError):
        port.confirm('original', 3, 'turn')
    with pytest.raises(DaemonRequestError):
        port.deliveries()
    assert len(inbox.method_calls) == 3


def test_bound_port_uses_the_real_inbox_key_and_retry_attempt(adopted_pair, monkeypatch):
    from mobe.core.domain.messaging.inbox.batch.service import capture_batch
    from tests.daemon.inbox.authority.full_writer.support import _message

    process, owner, _ = adopted_pair
    binding = process.binding
    inbox = owner.inbox
    keys = (binding.actor,)
    port = process.relay.carrier.submission_port
    monkeypatch.setattr(owner.app, '_consumer_read_keys', lambda actor: (actor,), raising=False)
    actor = binding.actor
    foreign = 'foreign-original-key'
    assert inbox.receive(replace(_message(foreign), recipient=actor)).accepted
    first = capture_batch(inbox, actor, keys=keys)
    assert inbox.reserve_member_delivery(actor, 'other', 'launch-a', foreign, (foreign,), batch_cursor=first.cursor,
                                         recipient_keys=keys)['reserved']
    assert inbox.retry_member_delivery(actor, 'other', foreign, 1)['authorized']
    assert inbox.receive(replace(_message('original'), recipient=actor)).accepted

    def worker(method, params):
        if method == 'message.pending.list':
            return {'ok': True, 'messages': [{'messageId': key} for key in (foreign, 'original')]}
        return capture_batch(inbox, actor, keys=keys, after_token=params.get('afterCursor'),
                             cursor_token=params.get('cursor')).response

    monkeypatch.setattr(process.relay, 'worker', worker)
    assert port.deliveries() == []
    request = process.relay.carrier.worker_request
    assert request('message.pending.list', {})['messages'] == [{'messageId': 'original'}]
    response = request('message.pending.batch', {})
    assert [row['messageId'] for row in response['items']] == ['original']
    assert foreign not in str(response) and first.cursor not in str(response)
    assert not request('message.pending.batch', {'cursor': first.cursor}).get('items')
    assert not port.reserve(foreign, (foreign,), first.cursor, expected_attempt=1)['reserved']
    batch = capture_batch(inbox, actor, keys=keys, cursor_token=response['cursor'])
    assert batch.cursor == response['cursor'] and batch.message_ids == ('original',)
    assert port.reserve('original', ('original',), batch.cursor) == {'reserved': True, 'attempt': 1}
    row, = port.deliveries()
    assert (row['member'], row['state'], row['deliveryId']) == (binding.member, 'unknown', 'original')
    assert not port.reserve('original', ('original',), batch.cursor)['reserved']
    assert inbox.retry_member_delivery(binding.actor, binding.member, 'original', 1)['authorized']
    assert not port.reserve('original', ('original',), batch.cursor)['reserved']
    assert port.reserve('original', ('original',), batch.cursor, expected_attempt=1) == {'reserved': True, 'attempt': 2}
    assert not port.confirm('original', 1, 'stale-turn')
    assert port.confirm('original', 2, 'current-turn')
    confirmed, = port.deliveries()
    assert (confirmed['state'], confirmed['turnId']) == ('confirmed', 'current-turn')


def test_stale_exit_does_not_remove_replacement_pair(rig, adopted_pair):
    from uuid import uuid4

    process, _, durable = adopted_pair
    generation = uuid4().hex
    new_rows = tuple(replace(r, ref='new-' + r.ref, launch_id=generation) for r in rig.host.rows)
    old_rows = tuple(replace(r, evidence=TerminalEvidence.PROGRAM_ENDED) for r in rig.host.rows)
    rig.host.rows = (*new_rows, *old_rows)
    assert not process.running and not rig.host.removed
    assert durable in rig.desired.load().harnesses


def test_registration_failure_preserves_adopted_pair_but_cleans_new_pair(rig, adopted_pair, monkeypatch):
    process, owner, durable = adopted_pair
    owner.close()
    replacement, launcher = rig.boot('codex', process.worker_channel.runtime_context)

    def fail_registration(process):
        raise RuntimeError('registration closed')

    monkeypatch.setattr(replacement, '_register', fail_registration)
    with pytest.raises(RuntimeError, match='registration closed'):
        launcher.start(durable)
    assert len(rig.host.rows) == 2
    assert process.directory.exists()

    rig.host.rows = ()
    fresh = replace(durable, session_ref=None)
    rig.desired.upsert_harness(fresh)
    with pytest.raises(RuntimeError, match='registration closed'):
        launcher.start(fresh)
    assert not rig.host.rows
    assert list(process.directory.parent.iterdir()) == [process.directory]


def test_failed_carrier_hello_releases_observers_before_retry(adopted_pair, monkeypatch):
    from mobe.core.app.terminals.connector.codex import _DaemonCarrier

    process, _, _ = adopted_pair
    relay = _DaemonCarrier(process, SimpleNamespace())
    stopped = []

    def unavailable():
        raise ConnectionError('hello failed')

    carrier = SimpleNamespace(start=unavailable, stop=lambda: stopped.append(True))
    monkeypatch.setattr(interface, 'create_member_carrier', lambda *args, **kwargs: carrier)
    with pytest.raises(ConnectionError, match='hello failed'):
        relay.start()
    assert stopped == [True] and relay.carrier is None


def test_native_thread_can_appear_after_cold_catalog_read(monkeypatch):
    from mobe.core.app.terminals.connector import codex

    clock = [0.0]

    def member_thread(*, expected):
        if clock[0] < 15.5:
            raise interface.CodexInteractiveResumePending('waiting for TUI')
        return 'native-id'

    def advance(interval):
        clock[0] += interval

    monkeypatch.setattr(codex, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(codex, 'sleep', advance)
    assert codex._thread(SimpleNamespace(member_thread=member_thread), None) == 'native-id'
