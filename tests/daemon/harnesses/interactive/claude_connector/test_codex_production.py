"""Codex pair ownership through the production connector and lifecycle confirmation."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.harness.codex import interface
from mobe.core.runtime.harness.runtime.ports import EnsureHarnessCommand, HarnessLaunchProjection
from mobe.core.runtime.ports import TerminalEvidence
from tests.daemon.harnesses.codex.whole_terminal.conftest import socket_root as socket_root
from tests.daemon.application.actors.model_configuration.test_coordinator import setup as setup
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.daemon.lifecycle.lifecycle.ports.support import _request
from tests.daemon.harnesses.interactive.claude_connector.test_production import rig as rig


@pytest.fixture
def codex_host(monkeypatch, tmp_path):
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
    return ctx, clients, carriers, session


@pytest.fixture
def adopted_pair(rig, codex_host, tmp_path, request):
    ctx, clients, carriers, session = codex_host
    member = getattr(request, 'param', rig.spec.member)
    spec = replace(rig.spec, harness='codex', member=member, command=(str(tmp_path / 'codex'),))
    request = _request('codex-fresh', 0, EnsureHarnessCommand('start', HarnessLaunchProjection(
        spec.harness, spec.name, False, member=spec.member, cwd=spec.cwd, command=spec.command)))
    provenance, _ = rig.desired.apply_harness_lifecycle(request)
    connector, launcher = rig.boot('codex', ctx)
    if member == spec.name:
        agent = SimpleNamespace(agent_id="durable-id", is_main=False, actor=member, entity_token="born",
                                uri="agent:owner:node:worker")
        connector.app.agents.get = connector.app.agents.require = lambda _: agent
    connector.app._logger = SimpleNamespace(bind=lambda **fields: fields)
    connector.app._canonical_harness_uri = lambda name, spec: 'agent:owner:node:worker'
    connector.app._agent_liveness = SimpleNamespace(binding=lambda actor: None)
    process = launcher.start(spec)
    assert process.session_ref == session and clients[0].expectations == [None]
    assert [row.key.role for row in rig.host.rows] == ['app-server', 'tui']
    expected_parent = connector.app.state_dir / 'hc' / 'codex' / 'durable-id' / member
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


@pytest.mark.parametrize(('harness', 'fault'), [
    ('claude', None), ('codex', None), ('codex', 'snapshot'), ('codex', 'stop'),
    ('codex', 'stopped-row'), ('codex', 'failed-row'),
])
def test_delete_stops_detached_member_before_clearing_home(rig, codex_host, tmp_path, monkeypatch, harness, fault):
    from mobe.core.app.actor_custody import standalone_actor_host_registry
    from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
    from mobe.core.app.processes.process_owner import own_process
    from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
    from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
    from mobe.core.runtime.harness.actor.facade import HarnessRuntimeFacade
    from mobe.core.runtime.harness.runtime.ports import RemoveHarnessCommand
    from mobe.core.runtime.ports import LifecycleMutationFailed
    from mobe.kernel import LifecycleMutationCompleted, PortAdmission
    from tests.daemon.lifecycle.lifecycle.ports.support import _Events
    from tests.identity.agents.registry.entity.support import _TEST_APPLICATIONS, application

    app = application(tmp_path / 'daemon')
    original_harnesses = app._harnesses
    app.handle('agent.create', {'name': 'worker'})
    agent = app.agents.require('worker')
    sentinel = Path(app.agents.resolve_workspace_path('worker')) / 'keep-until-stopped'
    sentinel.write_text('workspace contents', encoding='utf-8')
    spec = replace(rig.spec, harness=harness, command=(str(tmp_path / harness),))
    context = codex_host[0] if harness == 'codex' else None

    def boot():
        connector, launcher = rig.boot(harness, context)
        connector.app.agents = app.agents
        connector.app.desired_state = app.desired_state
        connector.desired = app.desired_state
        connector.app._logger = SimpleNamespace(bind=lambda **fields: fields)
        events = _Events()
        actor = HarnessRuntimeActor(
            launcher, event_sink=events, desired_state=app.desired_state,
            automatic_restore_allowed=connector.automatic_restore_allowed,
            actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort,
            orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process,
        )
        return connector, actor, HarnessRuntimeFacade(actor), events

    def effect(actor, events, request):
        assert actor.submit(request) is PortAdmission.ACCEPTED
        result = events._wait_for((LifecycleMutationCompleted, LifecycleMutationFailed),
                                  request.correlation_id, 4, 'lifecycle outcome')
        assert isinstance(result, LifecycleMutationCompleted), result
        return result.provenance

    try:
        connector, actor, facade, events = boot()
        try:
            request = _request('start-before-restart', 0, EnsureHarnessCommand('start', HarnessLaunchProjection(
                harness, 'worker', False, member=spec.member, cwd=spec.cwd, command=spec.command)))
            effect(actor, events, request)
            owned = rig.host.rows
            assert {row.key.role for row in owned} == ({'tui', 'app-server'} if harness == 'codex' else {'tui'})
            assert all(row.key.agent_id == agent.agent_id and row.evidence is TerminalEvidence.LIVE for row in owned)
        finally:
            facade.stop()
            connector.close()
        assert rig.host.rows == owned and not rig.host.removed

        foreign = replace(owned[0], key=replace(owned[0].key, agent_id='another-agent'), ref='foreign')
        rig.host.rows = (*owned, foreign)
        connector, actor, facade, events = boot()
        try:
            assert actor.read_harness(f'{harness}:{spec.member}') is None
            desired = app.desired_state.load().harnesses
            assert len(desired) == 1 and desired[0].status == 'running'
            monkeypatch.setattr(app, '_harnesses', SimpleNamespace(actor=actor))
            monkeypatch.setattr(app, '_member_terminal_supervisor', rig.host, raising=False)
            if fault == 'stopped-row':
                from mobe.core.app.terminals.members import launch_resource_token, shelve_member_launch

                server, tui = owned
                owned = (server, replace(tui, evidence=TerminalEvidence.PROGRAM_ENDED))
                rig.host.rows = (*owned, foreign)
                assert shelve_member_launch(app, desired[0], launch_resource_token(app.desired_state.load(), desired[0]))
                assert app.desired_state.load().harnesses[0].status == 'stopped'
                assert server in rig.host.rows and server.evidence is TerminalEvidence.LIVE
            elif fault == 'failed-row':
                assert app.desired_state.mark_harness_failed(harness, agent.actor, spec.member)
                assert app.desired_state.load().harnesses[0].status == 'failed'

            def lifecycle(operation):
                assert sentinel.is_file() and rig.host.rows == (foreign,)
                spec = operation.target.harness
                resource, = app.desired_state.load().lifecycle_resources
                request = _request('remove-after-restart', 1, RemoveHarnessCommand(
                    'remove', spec.harness, spec.name, member=spec.member), expected=resource.resource_token)
                assert effect(actor, events, request).changed

            monkeypatch.setattr(app, '_run_lifecycle_operation', lifecycle)
            stop_terminal = rig.host.stop_member_terminal

            def stop_role(row, *, ended_only=False):
                assert not ended_only
                return stop_terminal(row)

            monkeypatch.setattr(rig.host, 'stop_member_terminal', stop_role)
            if fault in ('snapshot', 'stop'):
                with monkeypatch.context() as patch:
                    if fault == 'snapshot':
                        patch.setattr(rig.host, 'member_roles_snapshot', lambda _keys: None)
                        expected_error = 'terminal service cannot be checked'
                    else:
                        def fail_stop(*args, **kwargs):
                            raise RuntimeError('Terminal stop was refused')

                        patch.setattr(rig.host, 'stop_member_terminal', fail_stop)
                        expected_error = 'Terminal stop was refused'
                    with pytest.raises(RuntimeError, match=expected_error):
                        app._destroy_agent('worker')
                plan, _ = app.agents.find_destroy_plan(agent.agent_id)
                assert plan.step == '1' and plan.last_error == 'Deletion stopped at step 1'
                assert sentinel.is_file() and app.desired_state.load().harnesses == desired
                assert rig.host.rows == (*owned, foreign) and not rig.host.removed

            assert app._destroy_agent('worker')['destroyed']
            assert rig.host.rows == (foreign,)
            assert set(rig.host.removed) == set(owned)
            assert not sentinel.exists() and not app.desired_state.load().harnesses
            assert app.agents.find_destroy_plan(agent.agent_id) is None
        finally:
            facade.stop()
            connector.close()
    finally:
        app._harnesses = original_harnesses
        app._member_terminal_supervisor = None
        app._close()
        app._close_home_lease()
        _TEST_APPLICATIONS.remove(app)


@pytest.fixture(autouse=True)
def terminal_agents(monkeypatch):
    """These cases start or save terminal Agents, which Windows refuses first (#2772)."""

    monkeypatch.setattr("mobe.core.app.application.model_binding.admission.terminal_agents_supported", lambda: True)
    monkeypatch.setattr("mobe.core.app.terminals.members.terminal_agents_supported", lambda: True)


@pytest.mark.parametrize(('change', 'refusal'), [
    ('same', None), ('revision', None), ('policy', 'binding differs'), ('model', 'configuration differs'),
    ('stale', 'revision-mismatch'), ('saved-row', 'configuration differs'), ('member', 'lifecycle resource'),
    ('both-digests', 'binding differs'), ('server-digest', 'Cannot verify'), ('tui-digest', 'Cannot verify'),
])
def test_logical_pair_adoption(rig, codex_host, setup, tmp_path, change, refusal):
    from contextlib import nullcontext
    from mobe.core.app.application.model_binding.admission import pin
    from mobe.core.app.application.model_binding.configure.service import gateway_binding
    from tests.daemon.application.actors.model_configuration.test_gateway import Provider
    from mobe.core.runtime.harness.worker_channel import WorkerAuthorityPolicy, build_worker_channel
    from mobe.core.runtime.ports import ModelExecution
    from mobe.kernel import DaemonRequestError

    context, clients, carriers, session = codex_host
    cell_app, agent, *_ = setup
    cell_app.desired_state = rig.desired
    cell_app.owner = agent.owner = 'owner'
    agent.uri = 'member'
    agent.is_main = False
    cell_app.model_provider = Provider()
    spec = replace(rig.spec, harness='codex', member='member')
    coordinator, _ = gateway_binding(cell_app, {'name': agent.actor}, supports=lambda *_: True)
    config = {'model': 'group/work', 'harness': 'codex', 'mode': 'interactive'}
    coordinator.configure_selection('first', 0, 1, config)
    connector, _ = rig.boot('codex', context)
    app = connector.app
    app.agents = SimpleNamespace(require=lambda _: agent, get=lambda _: agent, find_destroy_plan=lambda _: None)
    app._cell_runtime = cell_app._cell_runtime
    app._logger = SimpleNamespace(bind=lambda **fields: fields)
    app._agent_runtime_launch_custody = lambda _: nullcontext()
    spec = pin(app, spec)
    request = _request('codex-logical', 0, EnsureHarnessCommand('start', HarnessLaunchProjection(
        spec.harness, spec.name, False, member=spec.member, cwd=spec.cwd, command=spec.command,
        model=spec.model, model_binding=spec.model_binding)))
    provenance, _ = rig.desired.apply_harness_lifecycle(request)
    channel = build_worker_channel(actor='agent:owner:node:worker', session_ref=session, mobe_home=app.mobe_home,
                                   state_dir=app.state_dir, runtime_context=context)
    launch = SimpleNamespace(model_execution=ModelExecution(spec.model, 'http://127.0.0.1:9876'),
                             environment=SimpleNamespace(for_exec=lambda: {'MOBE_AGENT_DIR': str(tmp_path)}))
    process = connector(spec, channel, launch, {})
    durable = replace(spec, session_ref=process.session_ref)
    assert rig.desired.confirm_harness_lifecycle(request.attempt_token, provenance.resource_token, durable)
    connector.close()
    owner, _ = rig.boot('codex', context)
    if change != 'same':
        desired = config | {'model': 'group/other'} if change == 'model' else config
        coordinator.configure_selection('second', 1, cell_app._cell_runtime.lookup(agent.cell_id).revision, desired)
    current = durable if change == 'stale' else pin(app, replace(durable, model=None, model_binding=None))
    if change == 'policy':
        channel = replace(channel, authority=WorkerAuthorityPolicy({'allowedTools': ['Read']}, 2, 'changed-policy'))
    elif change == 'saved-row':
        rig.desired.upsert_harness(replace(durable, args=('--different',)))
    elif change == 'member':
        rig.desired.remove_harness('codex', spec.name, spec.member)
        rig.desired.upsert_harness(replace(durable, member='other'))
    elif change in ('both-digests', 'server-digest', 'tui-digest'):
        roles = {'server-digest': {'app-server'}, 'tui-digest': {'tui'}, 'both-digests': {'app-server', 'tui'}}
        rig.host.rows = tuple(replace(row, spec_digest='mismatched') if row.key.role in roles[change] else row
                              for row in rig.host.rows)
    if refusal is None:
        adopted = owner(current, channel, launch, {})
        assert adopted.binding == process.binding and clients[-1].expectations == [session]
        assert carriers[-1].started
    else:
        with pytest.raises((DaemonRequestError, RuntimeError), match=refusal):
            owner(current, channel, launch, {})
        assert len(clients) == 1
    assert len(rig.host.launches) == 2 and not rig.host.removed


@pytest.mark.parametrize('ended', ['tui', 'app-server'])
def test_confirm_native_thread_adopt_pair_and_retain_on_either_exit(rig, adopted_pair, ended):
    adopted, replacement, durable = adopted_pair
    launch = next(options for _, options in rig.host.launches if options['role'] == ended)
    evidence = TerminalEvidence.LIVE if launch.get('keep', False) else TerminalEvidence.PROGRAM_ENDED
    rig.host.rows = tuple(replace(r, evidence=evidence, process_pid=None) if r.key.role == ended else r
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


def test_handover_only_allows_daemon_to_check_the_original_codex_attempt(adopted_pair, monkeypatch):
    from unittest.mock import Mock

    from mobe.kernel import DaemonRequestError

    process, owner, _ = adopted_pair
    port = process.relay.carrier.submission_port
    binding = process.binding
    inbox = Mock()
    monkeypatch.setattr(owner, 'inbox', inbox)
    monkeypatch.setattr(process, '_can_dispatch', lambda: False)
    with pytest.raises(DaemonRequestError):
        port.reserve('new', ('new',), 'cursor')
    with pytest.raises(DaemonRequestError):
        port.request('message.pending.list', {})
    assert not inbox.method_calls
    assert port.deliveries() is inbox.member_deliveries.return_value
    assert port.confirm('old', 3, 'turn') is inbox.confirm_member_delivery.return_value
    inbox.confirm_member_delivery.assert_called_once_with(
        binding.actor, binding.member, binding.launch_id, 'old', 3, 'turn')
    monkeypatch.setattr(process, '_observed', lambda: TerminalEvidence.ABSENT)
    with pytest.raises(DaemonRequestError):
        port.deliveries()
    with pytest.raises(DaemonRequestError):
        port.confirm('old', 3, 'turn')
    assert len(inbox.method_calls) == 2


@pytest.fixture
def active_member_wire(adopted_pair, monkeypatch, socket_root, tmp_path):
    from mobe.core.app.application.actors.communications import Intent, Selections, Subject
    from mobe.core.app.application.messaging.inbox_surface.recovery import _MemberDeliveryRecoveryMixin
    from mobe.core.edge.adapters.harness.codex import carrier
    from mobe.core.runtime.harness.external import HostRoute
    from tests.daemon.harnesses.codex.whole_terminal.support import FakeAppServer, carrier_app_server
    from tests.daemon.inbox.authority.full_writer.support import _message

    process, owner, _ = adopted_pair
    actor, member = process.binding.actor, process.binding.member
    assert member == process.spec.name == "worker"
    subject = Subject("issuer", "uid", "owner", "node", actor, "born", member)
    route = HostRoute("installation", "member", "route", "grant-1")
    intent = Intent(subject, "switch", None, "native", subject.assignment(route, "new", bytes(32)))
    store = Selections(owner.app.state_dir)
    port = process.relay.carrier.submission_port
    monkeypatch.setattr(owner.app, "_consumer_read_keys", lambda _: (actor,), raising=False)
    inbox = owner.inbox
    assert inbox.receive(replace(_message("first"), recipient=actor)).accepted
    delivery = carrier.HarnessDelivery("first", "first", "from", actor, "hello", message_ids=("first",))
    operator = SimpleNamespace(owner="owner", node_id="node", state_dir=owner.app.state_dir,
                               agents=owner.app.agents, _inbox=inbox)

    def retry(key, attempt=1):
        return _MemberDeliveryRecoveryMixin.retry_delivery_to_member(
            operator, {"recipient": actor, "member": member, "deliveryId": key, "expectedAttempt": attempt},
        )

    server = FakeAppServer(socket_root / "app-server.sock")
    server.start()
    try:
        client = carrier_app_server(server.socket_path, cwd=tmp_path, external=True)
        try:
            yield SimpleNamespace(actor=actor, app=owner.app, inbox=inbox, port=port, delivery=delivery,
                                  selection=lambda: store.get(subject), retry=retry,
                                  pause=lambda: store.begin(intent, retire=True), server=server, client=client,
                                  submit=carrier.MemberSubmissions(port, process.binding))
        finally:
            client._socket.close()
    finally:
        server.stop()


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
@pytest.mark.parametrize("when", ["keys", "reserved", "encoding", "sent"])
def test_handover_orders_reservation_and_wire_submission(active_member_wire, monkeypatch, when):
    from mobe.core.app.application.actors.communications import DispatchBusy
    from mobe.core.edge.adapters.harness.codex.transport import connection
    from mobe.kernel import DaemonRequestError

    case = active_member_wire
    original = case.port.reserve
    write = case.inbox.reserve_member_delivery
    encode = connection.encode_app_server_message

    def keys(_):
        if when == "keys":
            case.pause()
        return (case.actor,)

    def persist(*args, **kwargs):
        with pytest.raises(DispatchBusy):
            case.pause()
        return write(*args, **kwargs)

    def reserve(*args, **kwargs):
        ticket = original(*args, **kwargs)
        if when == "reserved":
            case.pause()
        return ticket

    def frame(value):
        if when == "encoding" and value.get("method") == "turn/start":
            case.pause()
        return encode(value)

    monkeypatch.setattr(case.app, "_consumer_read_keys", keys)
    monkeypatch.setattr(case.inbox, "reserve_member_delivery", persist)
    monkeypatch.setattr(case.port, "reserve", reserve)
    monkeypatch.setattr(connection, "encode_app_server_message", frame)
    if when == "sent":
        wire = case.client._socket._socket
        send = wire.send_json

        def send_then_pause(value, **kwargs):
            send(value, **kwargs)
            if value.get("method") == "turn/start":
                case.pause()

        monkeypatch.setattr(wire, "send_json", send_then_pause)
        assert case.submit.start(case.client, case.delivery, lambda: False) == "turn-native-1"
    else:
        with pytest.raises((ConnectionError, DaemonRequestError)):
            case.submit.start(case.client, case.delivery, lambda: False)
    assert case.selection().phase == "stopping"
    assert case.server.start_request_ids == (["mobe:1:first"] if when == "sent" else [])
    rows = case.port.deliveries()
    if when == "keys":
        assert not rows
    else:
        row, = rows
        assert (row["deliveryId"], row["attempt"]) == ("first", 1)
        assert row["state"] == ("confirmed" if when == "sent" else "unknown")
        assert row["turnId"] == ("turn-native-1" if when == "sent" else None)
    with pytest.raises(DaemonRequestError):
        case.port.reserve("other", ("other",), None)


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
@pytest.mark.parametrize("prior", ["prior", "first"], ids=["different-delivery", "same-stale-attempt"])
def test_another_retry_cannot_strand_a_reserved_start(active_member_wire, monkeypatch, prior):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from mobe.core.app.application.actors.communications import DispatchBusy
    from mobe.core.edge.adapters.harness.codex.settlement import _MemberDelivery
    from mobe.kernel import DaemonRequestError, ipc_errors
    from tests.daemon.inbox.authority.full_writer.support import _message

    case = active_member_wire
    inbox = case.inbox
    delivery = case.delivery
    if prior != "first":
        assert inbox.receive(replace(_message(prior), recipient=case.actor)).accepted
    assert case.port.reserve(prior, (prior,), None)["reserved"]
    if prior == "first":
        assert case.retry("first")["authorized"]
        delivery = _MemberDelivery("first", "first", "from", case.actor, "hello", message_ids=("first",),
                                   expected_attempt=1)
    retry = inbox.retry_member_delivery
    reserved, retrying, release = Event(), Event(), Event()

    def hold_retry(*args):
        retrying.set()
        assert release.wait(5)
        return retry(*args)

    reserve = case.port.reserve

    def reserve_then_wait(*args, **kwargs):
        ticket = reserve(*args, **kwargs)
        if prior == "first":
            with pytest.raises(DaemonRequestError) as caught:
                case.retry("first", 2)
            assert caught.value.code == ipc_errors.SERVICE_UNAVAILABLE
        reserved.set()
        assert retrying.wait(5)
        return ticket

    monkeypatch.setattr(inbox, "retry_member_delivery", hold_retry)
    monkeypatch.setattr(case.port, "reserve", reserve_then_wait)
    with ThreadPoolExecutor(max_workers=2) as pool:
        sent = pool.submit(case.submit.start, case.client, delivery, lambda: False)
        try:
            assert reserved.wait(5)
            retrying_old = pool.submit(case.retry, prior)
            assert sent.result(timeout=5) == "turn-native-1"
            with pytest.raises(DispatchBusy):
                case.pause()
        finally:
            release.set()
        if prior == "first":
            with pytest.raises(DaemonRequestError) as caught:
                retrying_old.result(timeout=5)
            assert caught.value.data == {"reason": "attempt_mismatch"}
            assert case.server.start_request_ids == ["mobe:2:first"]
            assert not case.port.confirm("first", 1, "late-turn")
            row, = case.port.deliveries()
            assert (row["attempt"], row["state"], row["turnId"]) == (2, "confirmed", "turn-native-1")
            assert case.pause().phase == "stopping"
            return
        assert retrying_old.result(timeout=5)["authorized"]
    assert case.server.start_request_ids == ["mobe:1:first"]
    assert [(r["deliveryId"], r["attempt"], r["state"]) for r in case.port.deliveries()] == [
        ("prior", 1, "retry_authorized"), ("first", 1, "confirmed"),
    ]
    assert case.pause().phase == "stopping"


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
@pytest.mark.parametrize("when", ["before-write", "after-write", "confirm"])
def test_same_retry_is_refused_through_confirmation_without_blocking_pause(active_member_wire, monkeypatch, when):
    from mobe.kernel import DaemonRequestError, ipc_errors

    case = active_member_wire
    wire = case.client._socket._socket
    send, confirm = wire.send_json, case.port.confirm
    refused = []

    def check():
        with pytest.raises(DaemonRequestError) as caught:
            case.retry("first")
        refused.append(caught.value.code)
        if when != "before-write":
            assert case.pause().phase == "stopping"

    def around_send(value, **kwargs):
        if when == "before-write" and value.get("method") == "turn/start":
            check()
        send(value, **kwargs)
        if when == "after-write" and value.get("method") == "turn/start":
            check()

    def before_confirm(*args):
        if when == "confirm":
            check()
        return confirm(*args)

    monkeypatch.setattr(wire, "send_json", around_send)
    monkeypatch.setattr(case.port, "confirm", before_confirm)
    assert case.submit.start(case.client, case.delivery, lambda: False) == "turn-native-1"
    assert refused == [ipc_errors.SERVICE_UNAVAILABLE]
    assert case.server.start_request_ids == ["mobe:1:first"]
    row, = case.port.deliveries()
    assert (row["attempt"], row["state"], row["turnId"]) == (1, "confirmed", "turn-native-1")
    with pytest.raises(DaemonRequestError):
        case.retry("first")


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
def test_writer_rejects_another_launch_even_with_same_attempt(active_member_wire):
    case = active_member_wire
    ticket = case.inbox.reserve_member_delivery(
        case.actor, "worker", "prior-launch", "first", ("first",), expected_attempt=0,
    )
    assert ticket["reserved"] and ticket["attempt"] == 1
    with pytest.raises(ConnectionError, match="Inbox no longer grants"):
        with case.port.admission("first", 1):
            pytest.fail("an earlier launch granted admission")
    assert case.retry("first")["authorized"]


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
@pytest.mark.parametrize("state", ["retry_authorized", "confirmed", "superseded"])
def test_inbox_change_during_encoding_forbids_the_old_frame(active_member_wire, monkeypatch, state):
    from mobe.core.edge.adapters.harness.codex.transport import connection

    case = active_member_wire
    encode = connection.encode_app_server_message

    def changed(value):
        frame = encode(value)
        if value.get("method") == "turn/start":
            row, = case.port.deliveries()
            if state == "confirmed":
                assert case.port.confirm("first", 1, "prior-receipt")
            else:
                args = case.actor, row["member"]
                assert case.inbox.retry_member_delivery(*args, "first", 1)["authorized"]
                if state == "superseded":
                    assert case.inbox.reserve_member_delivery(
                        *args, row["launchId"], "first", ("first",), expected_attempt=1,
                    )["attempt"] == 2
        return frame

    monkeypatch.setattr(connection, "encode_app_server_message", changed)
    with pytest.raises(ConnectionError):
        case.submit.start(case.client, case.delivery, lambda: False)
    assert not case.server.start_request_ids
    row, = case.port.deliveries()
    assert (row["attempt"], row["state"]) == ((2, "unknown") if state == "superseded" else (1, state))
    assert row["turnId"] == ("prior-receipt" if state == "confirmed" else None)


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
def test_stalled_partial_frame_ends_before_pause_and_keeps_the_attempt(active_member_wire, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from mobe.core.app.application.actors.communications import DispatchBusy

    case = active_member_wire
    rpc = case.client._socket
    rpc.request("thread/read", {"threadId": "thread-whole-terminal"}, "ready")
    client, = case.server.clients
    paused, partial, finished = Event(), Event(), Event()
    loop = case.server._loop
    loop.call_soon_threadsafe(client.transport.pause_reading)
    loop.call_soon_threadsafe(paused.set)
    assert paused.wait(5)
    rpc.timeout = 1.0
    stream = rpc._socket.sock
    send = stream.sendall
    delivery = replace(case.delivery, message="x" * (900 * 1024))

    def write(data):
        send(data[:16])
        partial.set()
        try:
            send(data[16:])
        finally:
            with pytest.raises(DispatchBusy):
                case.pause()
            finished.set()

    with ThreadPoolExecutor(max_workers=1) as pool, monkeypatch.context() as patch:
        patch.setattr(stream, "sendall", write)
        submission = pool.submit(case.submit.start, case.client, delivery, lambda: False)
        try:
            assert partial.wait(5)
            assert finished.wait(4)
            with pytest.raises(TimeoutError):
                submission.result(timeout=2)
            assert submission.done()
            assert case.pause().phase == "stopping"
        finally:
            loop.call_soon_threadsafe(client.transport.resume_reading)
    row, = case.port.deliveries()
    assert (row["deliveryId"], row["state"], row["attempt"]) == ("first", "unknown", 1)
    assert not case.server.start_request_ids
    rpc._reader.join(timeout=3)
    assert rpc.closed and not rpc._reader.is_alive()
    with pytest.raises(ConnectionError):
        rpc.request("thread/read", {}, "stale")
    assert not case.port.confirm("first", 2, "wrong-attempt")
    assert case.port.deliveries()[0]["state"] == "unknown"


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
def test_expired_frame_budget_prevents_a_write_and_keeps_socket_usable(active_member_wire, monkeypatch):
    from mobe.core.edge.adapters.harness.codex.transport import connection

    case = active_member_wire
    rpc = case.client._socket
    now = [0.0]
    encode = connection.encode_app_server_message

    def expire(value):
        now[0] += rpc.timeout
        return encode(value)

    with monkeypatch.context() as patch:
        patch.setattr(connection, "time", SimpleNamespace(monotonic=lambda: now[0]))
        patch.setattr(connection, "encode_app_server_message", expire)
        with pytest.raises(TimeoutError, match="write deadline"):
            case.submit.start(case.client, case.delivery, lambda: False)
    assert rpc.request("thread/read", {"threadId": "thread-whole-terminal"}, "probe")["id"] == "probe"
    assert not case.server.start_request_ids
    assert case.port.deliveries()[0]["state"] == "unknown"
    assert case.retry("first")["authorized"]
    assert case.pause().phase == "stopping"


def test_socket_reader_retains_a_partial_header_across_write_timeouts():
    from mobe.core.edge.adapters.harness.codex.transport.connection import _UnixWebSocket

    wire = object.__new__(_UnixWebSocket)
    chunks = iter([b"\x81", None, b"\x02", b"{", None, b"}"])

    def read(size):
        chunk = next(chunks)
        if chunk is None:
            raise TimeoutError
        assert len(chunk) <= size
        return chunk

    wire.sock = SimpleNamespace(recv=read)
    assert wire.recv_json() == {}


@pytest.mark.parametrize("adopted_pair", ["worker"], indirect=True)
def test_same_attempt_cannot_be_reauthorized_during_write(active_member_wire, monkeypatch):
    from mobe.kernel import DaemonRequestError, ipc_errors

    case = active_member_wire
    stream = case.client._socket._socket.sock
    write = stream.sendall
    rejected = []

    def during_write(data):
        with pytest.raises(DaemonRequestError) as caught:
            case.retry("first")
        rejected.append(caught.value.code)
        write(data)

    with monkeypatch.context() as patch:
        patch.setattr(stream, "sendall", during_write)
        assert case.submit.start(case.client, case.delivery, lambda: False) == "turn-native-1"
    assert rejected == [ipc_errors.SERVICE_UNAVAILABLE]
    assert case.server.start_request_ids == ["mobe:1:first"]
    assert case.port.deliveries()[0]["state"] == "confirmed"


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


@pytest.mark.parametrize(('change', 'code'), [
    ('program-ended', 'SESSION_SUPERSEDED'),
    ('absent', 'SESSION_SUPERSEDED'),
    ('launch-replaced', 'SESSION_SUPERSEDED'),
    ('unknown', 'STALE_SESSION'),
    ('host-lost', 'STALE_SESSION'),
])
def test_carrier_verify_silences_a_launch_that_cannot_come_back(adopted_pair, monkeypatch, change, code):
    from mobe.core.app.terminals.connector.codex import _DaemonCarrier
    from mobe.kernel import DaemonRequestError, ipc_errors

    process, _, _ = adopted_pair
    relay = _DaemonCarrier(process, SimpleNamespace())
    relay._verify()
    evidence = {
        'program-ended': TerminalEvidence.PROGRAM_ENDED,
        'absent': TerminalEvidence.ABSENT,
        'unknown': TerminalEvidence.UNKNOWN,
        'host-lost': TerminalEvidence.HOST_LOST,
    }
    if change == 'launch-replaced':
        monkeypatch.setattr(process, 'token', 'replacement-launch')
    else:
        monkeypatch.setattr(process, '_observed', lambda: evidence[change])
    with pytest.raises(DaemonRequestError) as failure:
        relay._verify()
    assert failure.value.code == getattr(ipc_errors, code)


def test_carrier_requests_reach_the_application_relay(adopted_pair, monkeypatch):
    from mobe.core.edge.api.interface import WorkerRelayPort

    process, owner, _ = adopted_pair
    binding, forwarded, reply = process.binding, [], {'ok': True}

    def relay(params):
        forwarded.append(params)
        return reply

    monkeypatch.setattr(owner.app, WorkerRelayPort.dispatch_worker_relay.__name__, relay, raising=False)
    assert process.relay.worker('message.pending.list', {'limit': 2}) is reply
    envelope, = forwarded
    assert (envelope['actor'], envelope['sessionRef'], envelope['daemonEpoch']) == (
        binding.actor, binding.session_ref, owner.app.epoch)
    assert (envelope['request']['method'], envelope['request']['params']) == (
        'message.pending.list', {'limit': 2})
