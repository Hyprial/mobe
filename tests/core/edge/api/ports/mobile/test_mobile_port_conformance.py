"""Application conformance and the wire behavior of absent mobile capabilities."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.mobile import (
    INTERFACE_VERSION,
    WIRE_PROTOCOL,
    desired_mobile_exposure_for_app,
    handle_hello,
    handle_pair_frame,
    handle_pair_status_frame,
    handle_rpc_request,
    serve_stream_request,
)
from mobe.kernel import DaemonRequestError, ipc_errors as E
from tests.daemon.mobile.stream.test_mobile_stream import (
    CAPABILITY_SERVER_STREAM,
    _BufferStream,
    _decode_first_frame_and_tail,
    _hello,
    _open_event,
    _paired_app,
    _stream_req,
)
from tests.daemon.mobile.support import CLIENT_PUBLIC_A, VECTOR_ADDRESS, FakeDaemonApp, FakeForwardingSupervisor
from tests.daemon.mobile.test_wire_admission import _rpc


@pytest.fixture
def paired(tmp_path):
    app, uid, target_host, bearer = _paired_app(tmp_path)
    hello = _hello(target_host, bearer, capabilities=[CAPABILITY_SERVER_STREAM])
    session, _ = handle_hello(app, hello, peer_public=CLIENT_PUBLIC_A)
    assert session is not None
    return app, uid, target_host, hello, session


@pytest.mark.parametrize(
    ('member', 'method', 'code', 'message'),
    [
        ('trusted_owner_uid', 'status', E.TARGET_UNRESOLVED, 'serving daemon has no trusted owner uid binding'),
        ('mobile_access_store', 'status', E.DAEMON_ERROR, 'mobile access store is not configured'),
        ('mobile_forwarding_intro', 'create', 'FORWARDING_UNAVAILABLE', 'forwarding sidecar is not ready'),
        ('mobile_expose', 'create', 'FORWARDING_UNAVAILABLE', 'forwarding sidecar is not ready'),
        ('mobile_ingress_target', 'create', 'FORWARDING_UNAVAILABLE', 'mobile admission listener is not configured'),
    ],
)
def test_missing_local_capability(tmp_path, monkeypatch, member, method, code, message):
    app, *_ = _paired_app(tmp_path)
    app.forwarding_supervisor = FakeForwardingSupervisor(address=VECTOR_ADDRESS)
    monkeypatch.setattr(app, member, None)
    with pytest.raises(DaemonRequestError, match=message) as error:
        METHOD_REGISTRY.invoke(app, f'mobile.pair.{method}', {})
    assert error.value.code == code


def test_an_active_port_conflict_is_refused_before_a_missing_expose(paired, monkeypatch):
    app, *_ = paired
    app.forwarding_supervisor = FakeForwardingSupervisor(address=VECTOR_ADDRESS)
    monkeypatch.setattr(app, 'mobile_expose', None)
    with pytest.raises(DaemonRequestError) as error:
        METHOD_REGISTRY.invoke(app, 'mobile.pair.create', {'port': 7555})
    assert error.value.code == E.INVALID_ARGUMENT


def test_missing_restore_check_defaults_to_ready(paired, monkeypatch):
    app, _, target_host, hello, _ = paired
    app.restore_done = False
    monkeypatch.setattr(app, 'is_restore_complete', None)
    assert METHOD_REGISTRY.invoke(app, 'mobile.pair.status', {})['targetHost'] == target_host
    session, reply = handle_hello(app, hello, peer_public=CLIENT_PUBLIC_A)
    assert session is not None and reply['ok'] is True
    status = next(method for method in reply['methods'] if method['name'] == 'daemon.status')
    assert (status['state'], status['callable']) == ('available', True)


@pytest.mark.parametrize('member', ['mobile_ingress_target', 'trusted_owner_uid', 'mobile_access_store'])
def test_missing_capability_leaves_nothing_to_reexpose(paired, monkeypatch, member):
    app, *_ = paired
    assert desired_mobile_exposure_for_app(app) is not None
    monkeypatch.setattr(app, member, None)
    assert desired_mobile_exposure_for_app(app) is None


def test_missing_unexpose_still_revokes_and_clears_port(paired, monkeypatch):
    app, uid, _, _, session = paired
    store = app.mobile_access_store()
    store.set_exposed_port(7555)
    monkeypatch.setattr(app, 'mobile_unexpose', None)
    revoked = METHOD_REGISTRY.invoke(app, 'mobile.pair.revoke', {'bindingId': session.binding_id})
    assert (revoked['revoked'], revoked['bindingId']) == (True, session.binding_id)
    assert store.exposed_port() is None
    assert store.status_snapshot(owner_uid=uid).bindings[0].status == 'REVOKED'


@pytest.mark.parametrize(
    ('member', 'pair_code', 'code', 'reason'),
    [
        ('trusted_owner_uid', E.TARGET_NOT_FOUND, E.CALLER_NOT_AUTHORIZED, 'owner-changed'),
        ('mobile_forwarding_server_public', E.TARGET_NOT_FOUND, E.TARGET_NOT_FOUND, 'target-mismatch'),
        ('mobile_access_store', E.DAEMON_ERROR, E.DAEMON_ERROR, None),
    ],
)
def test_missing_wire_capability(paired, monkeypatch, member, pair_code, code, reason):
    app, _, target_host, hello, session = paired
    monkeypatch.setattr(app, member, None)
    credentials = {
        'wire': WIRE_PROTOCOL, 'requestId': 'p_' + 'A' * 22, 'interfaceVersion': INTERFACE_VERSION,
        'targetHost': target_host, 'secret': 'B' * 43, 'clientPublic': CLIENT_PUBLIC_A,
    }
    pair = handle_pair_frame(
        app, {**credentials, 'type': 'pair', 'installationName': 'Test Phone'}, peer_public=CLIENT_PUBLIC_A,
    )
    status = handle_pair_status_frame(app, {**credentials, 'type': 'pair-status'}, peer_public=CLIENT_PUBLIC_A)
    for result in (pair, status):
        assert result['code'] == pair_code
        assert result.get('data') == ({'reason': 'target-mismatch'} if pair_code == E.TARGET_NOT_FOUND else None)
    new_session, hello_error = handle_hello(app, hello, peer_public=CLIENT_PUBLIC_A)
    assert new_session is None
    rpc_error, close = handle_rpc_request(app, session, _rpc('daemon.status', {}))
    assert close is False
    stream = _BufferStream()
    serve_stream_request(app, session, _stream_req('daemon.subscribe', {}), stream=stream)
    stream_error, sse = _decode_first_frame_and_tail(bytes(stream.written))
    assert sse == b''
    for result in (hello_error, rpc_error, stream_error):
        assert result['code'] == code
        assert result.get('data') == ({'reason': reason} if reason else None)
    if member == 'mobile_forwarding_server_public':
        assert METHOD_REGISTRY.invoke(app, 'mobile.pair.status', {})['targetHost'] is None
        resolved, reply = handle_hello(
            app, hello, peer_public=CLIENT_PUBLIC_A, expected_target_host_resolver=lambda _app, _uid: target_host,
        )
        assert resolved is not None and reply['ok'] is True


def test_missing_owner_blocks_selector_rpc_and_stream(paired, monkeypatch):
    app, uid, _, _, session = paired
    monkeypatch.setattr(app, 'trusted_owner_uid', lambda: uid)
    monkeypatch.setattr(app, 'owner', None)
    rpc_error, close = handle_rpc_request(app, session, _rpc('conversations.list', {}))
    assert close is False
    stream = _BufferStream()
    serve_stream_request(app, session, _stream_req('daemon.subscribe', {}), stream=stream)
    stream_error, sse = _decode_first_frame_and_tail(bytes(stream.written))
    assert sse == b''
    for result in (rpc_error, stream_error):
        assert result['code'] == E.CALLER_NOT_AUTHORIZED
        assert result['data'] == {'reason': 'owner-changed'}


def test_missing_subscription_is_advertised_but_not_ready(paired, monkeypatch):
    app, _, _, hello, _ = paired
    monkeypatch.setattr(app, 'open_subscription', None, raising=False)
    session, reply = handle_hello(app, hello, peer_public=CLIENT_PUBLIC_A)
    assert session is not None
    assert reply['capabilities'] == [CAPABILITY_SERVER_STREAM]
    entry = next(method for method in reply['methods'] if method['name'] == 'daemon.subscribe')
    assert (entry['state'], entry['callable']) == ('not-ready', False)
    stream = _BufferStream()
    serve_stream_request(app, session, _stream_req('daemon.subscribe', {}), stream=stream)
    error, sse = _decode_first_frame_and_tail(bytes(stream.written))
    assert (error['code'], error['dispatch'], sse) == (E.DAEMON_NOT_READY, 'not-dispatched', b'')


@pytest.mark.parametrize('member', ['owner', 'trusted_owner_uid', 'mobile_access_store', 'mobile_forwarding_server_public'])
def test_missing_live_capability_stops_open_stream(paired, monkeypatch, member):
    app, uid, _, _, session = paired
    monkeypatch.setattr(app, 'trusted_owner_uid', lambda: uid)

    observed: list[bool] = []

    class Subscription:
        first = True

        def next_frame(self, cancelled: Callable[[], bool]) -> dict[str, Any] | None:
            if self.first:
                self.first = False
                return {'result': _open_event()}
            if observed:
                return None
            monkeypatch.setattr(app, member, None)
            observed.append(cancelled())
            return {'result': {'type': 'catalog', 'seq': 2, 'epoch': 'ep-1', 'phase': 'serving'}}

    @contextmanager
    def open_subscription(params: dict[str, Any], *, authorize: Callable[[], bool]) -> Iterator[Subscription]:
        assert authorize()
        yield Subscription()

    monkeypatch.setattr(app, 'open_subscription', open_subscription, raising=False)
    stream = _BufferStream()
    assert serve_stream_request(app, session, _stream_req('daemon.subscribe', {}), stream=stream)
    reply, sse = _decode_first_frame_and_tail(bytes(stream.written))
    assert observed == [True]
    assert reply['ok'] is True and b'"type":"catalog"' not in sse


def test_real_application_and_fake_satisfy_mobile_port(tmp_path: Path) -> None:
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.daemon_wiring import daemon_dependencies
    from mobe.core.edge.api.interface import MobilePort
    from tests.support.application_port.node.mobile import FakeMobilePort

    app = DaemonApplication(
        state_dir=tmp_path / 'state', socket_path=tmp_path / 'daemon.sock',
        node_id='node-port-check', mobe_home=tmp_path, owner='owner', **daemon_dependencies(),
    )
    try:
        assert isinstance(app, MobilePort)
        for member in (
            'is_restore_complete', 'trusted_owner_uid', 'mobile_access_store',
            'mobile_forwarding_server_public', 'mobile_forwarding_intro', 'mobile_ingress_target',
            'mobile_expose', 'mobile_unexpose', 'open_subscription',
        ):
            assert callable(getattr(app, member)), member
        assert isinstance(FakeMobilePort(), MobilePort)
        assert isinstance(FakeDaemonApp(tmp_path), MobilePort)
    finally:
        app._close()
        app._close_home_lease()
