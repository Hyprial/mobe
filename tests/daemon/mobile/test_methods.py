'''Registry-level tests for mobile.pair.create, status, confirm, reject, and revoke.'''

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support as cli_support
from mobe.cli.commands.common.root import app as cli_root_app
from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.request_catalog.mobile import (
    DEFAULT_MOBILE_PORT, MOBILE_PAIR_CONFIRM_SPEC, LEGACY_MOBILE_STREAM_WHITELIST, LEGACY_MOBILE_WHITELIST, MOBILE_PAIR_CREATE_SPEC,
    MAX_PAIR_ATTEMPTS, MOBILE_PAIR_REJECT_SPEC, MOBILE_PAIR_REVOKE_SPEC, MOBILE_PAIR_STATUS_SPEC, PAIRING_TTL_MS,
    MobileAdmissionServer, SIDECAR_EXPOSE_UNSUPPORTED,
    derive_target_host, desired_mobile_exposure_for_app,
    parse_intro_code, parse_pairing_code, parse_pairing_link,
)
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.edge.services.forwarding import ForwardingSidecarError
from mobe.core.edge.services.forwarding.authority import ForwardingControllerAuthority
from mobe.kernel import DaemonRequestError, ipc_errors as E
from tests.daemon.ipc.owner_topology.support import MANAGED_PEER, place_peer
from tests.support.runtime._owned_applications import owned_applications as owned_applications

from .support import (
    CLIENT_PUBLIC_A as CP_A, CLIENT_PUBLIC_B as CP_B, FAKE_MOBILE_INGRESS_TARGET, FakeClock,
    FakeDaemonApp as App, FakeForwardingSupervisor as Sup, TEST_ISSUER, TEST_OWNER,
    TEST_OWNER_UID, TEST_USER_ID, VECTOR_ADDRESS as ADDR, VECTOR_SERVER_PUBLIC as PUB,
    bind_home_identity,
)

_inv = METHOD_REGISTRY.invoke


def _err(app: Any, method: str, params: dict[str, Any], code: str, cls: type[DaemonRequestError] = DaemonRequestError) -> None:
    with pytest.raises(cls) as e:
        _inv(app, method, params)
    assert e.value.code == code


def test_mobile_method_specs_match_frozen_metadata() -> None:
    for spec in (MOBILE_PAIR_CREATE_SPEC, MOBILE_PAIR_CONFIRM_SPEC, MOBILE_PAIR_REJECT_SPEC, MOBILE_PAIR_REVOKE_SPEC):
        assert spec.name in METHOD_REGISTRY
        assert (spec.audience, spec.http_exposed, spec.mode, spec.confirmation, spec.mutates, spec.retry) == (('local-operator', 'internal'), True, 'unary', 'none', True, 'never')
        assert spec.http_binding is not None and spec.http_binding.identity.mode == 'none'
        assert all(err.code != 'SERVICE_NOT_READY' for err in spec.errors)
    s = MOBILE_PAIR_STATUS_SPEC
    assert s.name in METHOD_REGISTRY and (s.audience, s.http_exposed, s.mutates, s.retry) == (('local-operator', 'internal'), True, False, 'safe')
    assert s.http_binding is not None and s.http_binding.identity.mode == 'none'
    assert all(err.code != 'SERVICE_NOT_READY' for err in s.errors)


def test_mobile_pair_methods_stay_off_the_phone_whitelists() -> None:
    names = {spec.name for spec in (MOBILE_PAIR_CREATE_SPEC, MOBILE_PAIR_STATUS_SPEC, MOBILE_PAIR_CONFIRM_SPEC, MOBILE_PAIR_REJECT_SPEC, MOBILE_PAIR_REVOKE_SPEC)}
    assert names.isdisjoint(LEGACY_MOBILE_WHITELIST) and names.isdisjoint(LEGACY_MOBILE_STREAM_WHITELIST)


def test_pair_create_refuses_when_forwarding_not_ready_without_creating_record(tmp_path: Path) -> None:
    bind_home_identity(tmp_path)
    for sup in (None, Sup(state='stopped'), Sup(has_backend=False), Sup(server_public='bad'), Sup(), Sup(address='not-a-tailcat-addr')):
        app = App(mobe_home=tmp_path, forwarding_supervisor=sup)
        _err(app, 'mobile.pair.create', {}, 'FORWARDING_UNAVAILABLE')
        assert app.mobile_access_store().status_snapshot(owner_uid=TEST_OWNER_UID).pending is None


def test_mobile_methods_require_restore_done_and_trusted_owner_uid(tmp_path: Path) -> None:
    sup = Sup(address=ADDR)
    calls = (
        ('mobile.pair.create', {}), ('mobile.pair.status', {}), ('mobile.pair.confirm', {'clientPublic': CP_A}),
        ('mobile.pair.reject', {'clientPublic': CP_A, 'pairingId': 'a' * 32}), ('mobile.pair.revoke', {'bindingId': 'mb_missing'}),
    )
    restoring = App(mobe_home=tmp_path, restore_done=False, forwarding_supervisor=sup)
    for m, p in calls:
        _err(restoring, m, p, E.DAEMON_RESTORING, E.DaemonRestoringError)
    for app in (App(tmp_path, owner=None, user_id=None, forwarding_supervisor=sup), App(tmp_path, owner='测试用户', user_id=None, forwarding_supervisor=sup), App(tmp_path, owner=TEST_OWNER, user_id=TEST_USER_ID, forwarding_supervisor=sup)):
        for m, p in calls:
            _err(app, m, p, E.TARGET_UNRESOLVED)


def test_registry_create_status_confirm_revoke_flow_and_redaction(tmp_path: Path) -> None:
    th = derive_target_host(bind_home_identity(tmp_path), PUB)
    app = App(mobe_home=tmp_path, forwarding_supervisor=Sup(server_public=PUB, address=ADDR))
    assert _inv(app, 'mobile.pair.status', {}) == {'targetHost': th, 'generation': 1, 'pending': None, 'bindings': []}

    created = _inv(app, 'mobile.pair.create', {})
    assert created['targetHost'] == th
    intro, pairing = parse_intro_code(created['introCode']), parse_pairing_code(created['pairingCode'])
    assert parse_pairing_link(created['pairingLink']) == (intro, pairing)
    assert intro.address == ADDR and intro.port == DEFAULT_MOBILE_PORT
    assert pairing.target_host == th and pairing.expires_at_ms == created['expiresAtMs']
    log_blob = json.dumps(app.logs, ensure_ascii=False)
    assert ADDR not in log_blob and pairing.secret not in log_blob and created['shortCode'] not in log_blob and created['pairingLink'] not in log_blob
    _err(app, 'mobile.pair.confirm', {}, E.INVALID_ARGUMENT)

    store = app.mobile_access_store()
    store.handle_pair_request(target_host=th, secret=pairing.secret, client_public=CP_A, installation_name='Work Phone', tunnel_public=CP_A, expected_target_host=th)
    waiting = _inv(app, 'mobile.pair.status', {})
    assert waiting['pending'] == {
        'status': 'PENDING_CONFIRM', 'targetHost': th, 'expiresAtMs': created['expiresAtMs'], 'clientPublic': CP_A,
        'installationName': 'Work Phone', 'requestId': CP_A[8:16], 'pairingId': created['pairingId'],
    }
    wb = json.dumps(waiting, ensure_ascii=False)
    assert ADDR not in wb and pairing.secret not in wb

    conf = _inv(app, 'mobile.pair.confirm', {'clientPublic': CP_A})
    assert conf['status'] == 'confirmed' and conf['installationName'] == 'Work Phone'
    issued = store.handle_pair_status(target_host=th, secret=pairing.secret, client_public=CP_A, tunnel_public=CP_A, expected_target_host=th)
    assert issued.bearer is not None and issued.binding_id is not None

    active = _inv(app, 'mobile.pair.status', {})
    assert active['pending'] is None and len(active['bindings']) == 1
    assert active['bindings'][0]['bindingId'] == issued.binding_id and active['bindings'][0]['status'] == 'ACTIVE'
    assert issued.bearer not in json.dumps(active, ensure_ascii=False)

    rev = _inv(app, 'mobile.pair.revoke', {'bindingId': issued.binding_id})
    assert rev['revoked'] is True and rev['bindingId'] == issued.binding_id
    after = _inv(app, 'mobile.pair.status', {})
    assert after['bindings'][0]['status'] == 'REVOKED' and after['bindings'][0]['revokedAtMs'] is not None

    _err(app, 'mobile.pair.revoke', {}, E.INVALID_ARGUMENT)
    _err(app, 'mobile.pair.revoke', {'clientPublic': CP_B}, E.TARGET_NOT_FOUND)
    app.forwarding_supervisor = None
    assert _inv(app, 'mobile.pair.status', {})['targetHost'] is None


@pytest.mark.parametrize('variable', ['MOBE_WORKER_ACTOR', 'MOBE_WORKER_SESSION_REF', 'MOBE_MANAGED_WORKER'])
def test_an_agent_session_confirms_another_phone_from_the_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str) -> None:
    """MP-Q5 (#1637): neither the CLI nor the daemon stops the main Agent on this computer."""
    th = derive_target_host(bind_home_identity(tmp_path), PUB)
    app = App(mobe_home=tmp_path, forwarding_supervisor=Sup(server_public=PUB, address=ADDR))
    pairing = parse_pairing_code(_inv(app, 'mobile.pair.create', {})['pairingCode'])
    app.mobile_access_store().handle_pair_request(target_host=th, secret=pairing.secret, client_public=CP_A, installation_name='Work Phone', tunnel_public=CP_A, expected_target_host=th)
    place_peer(app, monkeypatch, MANAGED_PEER)
    monkeypatch.setenv(variable, 'agent:alice:node:mobe')
    seen: list[str] = []

    def request(method: str, params: dict[str, Any] | None = None, **_kw: Any) -> Any:
        seen.append(method)
        return _inv(app, method, dict(params or {}), trusted_message_origin='ipc')

    monkeypatch.setattr(cli_support, '_daemon_request', request)
    result = CliRunner().invoke(cli_root_app, ['mobile', 'confirm', CP_A[8:16], '--json'])
    assert result.exit_code == 0, result.output
    assert seen == ['mobile.pair.confirm'] and json.loads(result.stdout)['installationName'] == 'Work Phone'
    assert _inv(app, 'mobile.pair.status', {})['pending']['status'] == 'CONFIRMED'


def test_confirm_accepts_the_short_request_id_from_status_and_nothing_ambiguous(tmp_path: Path) -> None:
    th = derive_target_host(bind_home_identity(tmp_path), PUB)
    app = App(mobe_home=tmp_path, forwarding_supervisor=Sup(server_public=PUB, address=ADDR))
    created = _inv(app, 'mobile.pair.create', {})
    pairing = parse_pairing_code(created['pairingCode'])
    store = app.mobile_access_store()
    _err(app, 'mobile.pair.confirm', {'requestId': CP_A[8:16]}, E.TARGET_NOT_FOUND)
    store.handle_pair_request(target_host=th, secret=pairing.secret, client_public=CP_A, installation_name='Work Phone', tunnel_public=CP_A, expected_target_host=th)
    request_id = _inv(app, 'mobile.pair.status', {})['pending']['requestId']
    assert request_id == CP_A[8:16]
    _err(app, 'mobile.pair.confirm', {'clientPublic': CP_A, 'requestId': request_id}, E.INVALID_ARGUMENT)
    _err(app, 'mobile.pair.confirm', {'requestId': request_id[:6]}, E.INVALID_ARGUMENT)
    _err(app, 'mobile.pair.confirm', {'requestId': CP_B[8:16]}, E.TARGET_NOT_FOUND)
    conf = _inv(app, 'mobile.pair.confirm', {'requestId': request_id})
    assert conf['status'] == 'confirmed' and conf['clientPublic'] == CP_A and conf['installationName'] == 'Work Phone'


def test_ambiguous_request_id_reaches_the_wire_as_ambiguous_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mobe.core.edge.api.request_catalog.mobile import state as mobile_state

    bind_home_identity(tmp_path)
    app = App(mobe_home=tmp_path, forwarding_supervisor=Sup(server_public=PUB, address=ADDR))
    store = app.mobile_access_store()
    twin = 'nodekey:' + CP_A[8:16] + 'c' * 56
    monkeypatch.setattr(store, 'confirm', lambda **kw: mobile_state.match_request_id([CP_A, twin], kw['request_id']))
    with pytest.raises(DaemonRequestError) as e:
        _inv(app, 'mobile.pair.confirm', {'requestId': CP_A[8:16]})
    assert e.value.code == E.AMBIGUOUS_TARGET and e.value.data == {'reason': 'request-id-ambiguous'}


def test_real_daemon_application_wires_mobile_store_and_trusted_owner_uid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home, state = tmp_path / 'home', tmp_path / 'home' / 'state'
    for k, v in (('MOBE_HOME', str(home)), ('HARNESS_STATE_DIR', str(tmp_path / 'harness-state')), ('MOBE_PEER_DISCOVERY', '0')):
        monkeypatch.setenv(k, v)
    for k in ('MOBE_OWNER', 'MOBE_USER_ID'):
        monkeypatch.delenv(k, raising=False)

    def _mk(sock: str, node: str, sd: Path, mh: Path, **kw: Any) -> DaemonApplication:
        return DaemonApplication(state_dir=sd, socket_path=tmp_path / sock, node_id=node, mobe_home=mh, **kw, **daemon_dependencies())

    uid = bind_home_identity(home, owner=TEST_OWNER, user_id=TEST_USER_ID, issuer=TEST_ISSUER)
    first = _mk('d1.sock', 'node-mobile-1', state, home)
    assert first.trusted_owner_uid() == uid and first.mobile_access_store().generation == 1 and not (state / 'mobile-access.json').exists()
    assert first.is_restore_complete() is True and first.mobile_forwarding_server_public() is None and first.mobile_forwarding_intro() is None
    assert _inv(first, 'mobile.pair.status', {})['generation'] == 1
    auth = object.__new__(ForwardingControllerAuthority)
    addr_file = home / 'tailcat' / 'address'
    auth._controller = SimpleNamespace(server_public=PUB, _up={'addressFile': str(addr_file)})
    first._forwarding_supervisor = SimpleNamespace(
        state='running',
        endpoints=lambda: SimpleNamespace(controller=auth),
        mobile_expose_capable=True,
        mobile_exposed_port=None,
        mobile_expose=lambda port, target: {'port': port, 'target': target, 'proxyProtocol': 'v2'},
        mobile_unexpose=lambda port: None,
        close=lambda: None,
    )
    assert first.mobile_forwarding_server_public() == PUB and first.mobile_forwarding_intro() is None
    addr_file.parent.mkdir(parents=True, exist_ok=True)
    addr_file.write_text(ADDR + '\n', encoding='utf-8')
    assert first.mobile_forwarding_intro() == (ADDR, PUB)
    try:
        first._start_mobile_admission()
        assert _inv(first, 'mobile.pair.create', {})['targetHost'] == derive_target_host(uid, PUB)
    finally:
        if first._mobile_admission_server is not None:
            first._mobile_admission_server.close()
    assert (state / 'mobile-access.json').exists()
    auth._controller = SimpleNamespace(server_public=PUB, address='  ' + ADDR + '\n')
    assert auth.live_address() == ADDR
    auth._controller = SimpleNamespace(server_public=PUB, live_address=lambda: ADDR)
    assert auth.live_address() == ADDR

    assert _mk('d2.sock', 'node-mobile-1', state, home).mobile_access_store().generation == 2

    cs = tmp_path / 'conflict-state'
    (cs / 'mobile-access.json').mkdir(parents=True, exist_ok=True)
    assert _mk('d-conflict.sock', 'node-mobile-3', cs, tmp_path / 'conflict-home', owner=TEST_OWNER).mobile_access_store().generation == 0

    unbound = _mk('d3.sock', 'node-mobile-2', tmp_path / 'unbound-state', tmp_path / 'unbound-home', owner='测试用户')
    unbound._restore_done.set()
    assert unbound.trusted_owner_uid() is None
    _err(unbound, 'mobile.pair.status', {}, E.TARGET_UNRESOLVED)


def _pair_binding(app: App, created: dict[str, object], client_public: str, name: str) -> str:
    store, pairing, host = app.mobile_access_store(), parse_pairing_code(str(created['pairingCode'])), str(created['targetHost'])
    store.handle_pair_request(
        target_host=host, secret=pairing.secret, client_public=client_public,
        installation_name=name, tunnel_public=client_public, expected_target_host=host,
    )
    _inv(app, 'mobile.pair.confirm', {'clientPublic': client_public})
    issued = store.handle_pair_status(
        target_host=host, secret=pairing.secret, client_public=client_public,
        tunnel_public=client_public, expected_target_host=host,
    )
    assert issued.binding_id is not None
    return issued.binding_id


def test_pair_create_wires_mobile_expose_and_rejects_unsupported_or_busy(tmp_path: Path) -> None:
    bind_home_identity(tmp_path)
    expected_target = FAKE_MOBILE_INGRESS_TARGET

    for app, expected_code in (
        (App(mobe_home=tmp_path, forwarding_supervisor=Sup(address=ADDR, mobile_expose_capable=False)), SIDECAR_EXPOSE_UNSUPPORTED),
        (App(mobe_home=tmp_path, forwarding_supervisor=Sup(address=ADDR, fail_mobile_expose=ForwardingSidecarError('PORT_IN_USE', code='PORT_IN_USE'))), 'FORWARDING_UNAVAILABLE'),
        (App(mobe_home=tmp_path, forwarding_supervisor=Sup(address=ADDR), has_mobile_admission=False), 'FORWARDING_UNAVAILABLE'),
    ):
        _err(app, 'mobile.pair.create', {}, expected_code)
        assert app.mobile_access_store().status_snapshot(owner_uid=TEST_OWNER_UID).pending is None

    clock, sup = FakeClock(), Sup(address=ADDR)
    app = App(mobe_home=tmp_path, forwarding_supervisor=sup, clock_ms=clock)
    created_default = _inv(app, 'mobile.pair.create', {})
    assert parse_intro_code(created_default['introCode']).port == 7449
    assert sup.mobile_expose_calls == [(7449, expected_target)] and sup.mobile_exposed_port == 7449

    _err(app, 'mobile.pair.create', {'port': 7555}, E.INVALID_ARGUMENT)
    assert sup.mobile_exposed_port == 7449 and sup.mobile_unexpose_calls == []

    clock.advance_ms(PAIRING_TTL_MS)
    sup._fail_mobile_unexpose = RuntimeError('busy')
    _err(app, 'mobile.pair.create', {'port': 7555}, 'FORWARDING_UNAVAILABLE')
    assert sup.mobile_exposed_port == 7449 and sup.mobile_expose_calls == [(7449, expected_target)]
    sup._fail_mobile_unexpose = None
    created_custom = _inv(app, 'mobile.pair.create', {'port': 7555})
    assert parse_intro_code(created_custom['introCode']).port == 7555
    assert sup.mobile_exposed_port == 7555 and sup.mobile_unexpose_calls == [7449]

    bid_a = _pair_binding(app, created_custom, CP_A, 'Phone A')
    _err(app, 'mobile.pair.create', {'port': 7556}, E.INVALID_ARGUMENT)
    assert sup.mobile_exposed_port == 7555 and sup.mobile_unexpose_calls == [7449]

    created_second = _inv(app, 'mobile.pair.create', {})
    assert parse_intro_code(created_second['introCode']).port == 7555
    assert sup.mobile_unexpose_calls == [7449]
    bid_b = _pair_binding(app, created_second, CP_B, 'Phone B')

    _inv(app, 'mobile.pair.revoke', {'bindingId': bid_a})
    assert sup.mobile_exposed_port == 7555 and app.mobile_access_store().exposed_port() == 7555
    _inv(app, 'mobile.pair.revoke', {'bindingId': bid_b})
    assert sup.mobile_exposed_port is None and sup.mobile_unexpose_calls == [7449, 7555]
    assert app.mobile_access_store().exposed_port() is None


def test_restart_daemon_replays_persisted_custom_port_and_logs_unexpose_warn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, state_dir = tmp_path / 'home', tmp_path / 'home' / 'state'
    for k, v in (('MOBE_HOME', str(home)), ('HARNESS_STATE_DIR', str(tmp_path / 'harness-state')), ('MOBE_PEER_DISCOVERY', '0')):
        monkeypatch.setenv(k, v)
    for k in ('MOBE_OWNER', 'MOBE_USER_ID'):
        monkeypatch.delenv(k, raising=False)

    bind_home_identity(home, owner=TEST_OWNER, user_id=TEST_USER_ID, issuer=TEST_ISSUER)

    app = App(mobe_home=home, forwarding_supervisor=Sup(address=ADDR))
    created = _inv(app, 'mobile.pair.create', {'port': 7555})
    binding_id = _pair_binding(app, created, CP_A, 'Phone A')
    persisted = json.loads((state_dir / 'mobile-access.json').read_text(encoding='utf-8'))
    assert persisted['exposedPort'] == 7555

    restarted = DaemonApplication(
        state_dir=state_dir, socket_path=tmp_path / 'd-restart.sock',
        node_id='node-mobile-restart', mobe_home=home, **daemon_dependencies(),
    )
    sup_restarted = Sup()
    restarted._forwarding_supervisor = sup_restarted
    try:
        restarted._start_mobile_admission()
        restarted_target = restarted.mobile_ingress_target()
        assert restarted_target is not None and restarted_target.startswith('local:') and len(restarted_target) == 38
        assert desired_mobile_exposure_for_app(restarted) == (7555, restarted_target)
        assert sup_restarted.mobile_expose_calls == [(7555, restarted_target)]
        sup_restarted._fail_mobile_unexpose = RuntimeError('busy')
        assert restarted.mobile_unexpose() is False and sup_restarted.mobile_exposed_port == 7555
        sup_restarted._fail_mobile_unexpose = None
        assert restarted.mobile_unexpose() is True and sup_restarted.mobile_exposed_port is None
    finally:
        if restarted._mobile_admission_server is not None:
            restarted._mobile_admission_server.close()

    persisted.pop('exposedPort', None)
    (state_dir / 'mobile-access.json').write_text(json.dumps(persisted), encoding='utf-8')
    legacy = DaemonApplication(
        state_dir=state_dir, socket_path=tmp_path / 'd-legacy.sock',
        node_id='node-mobile-legacy', mobe_home=home, **daemon_dependencies(),
    )
    sup_legacy = Sup()
    legacy._forwarding_supervisor = sup_legacy
    try:
        assert legacy.mobile_access_store().exposed_port() is None
        legacy._start_mobile_admission()
        legacy_target = legacy.mobile_ingress_target()
        assert legacy_target is not None and legacy_target.startswith('local:') and len(legacy_target) == 38
        assert legacy_target != restarted_target
        assert desired_mobile_exposure_for_app(legacy) == (DEFAULT_MOBILE_PORT, legacy_target)
        assert sup_legacy.mobile_expose_calls == [(DEFAULT_MOBILE_PORT, legacy_target)]
    finally:
        if legacy._mobile_admission_server is not None:
            legacy._mobile_admission_server.close()

    sup_fail = Sup(fail_mobile_unexpose=RuntimeError('sidecar busy'))
    sup_fail.mobile_exposed_port = 7555
    warn_app = App(mobe_home=home, forwarding_supervisor=sup_fail)
    _inv(warn_app, 'mobile.pair.revoke', {'bindingId': binding_id})
    assert any(
        lvl == 'warn' and ev == 'mobile.expose.unexpose_failed' and kw.get('port') == 7555
        for lvl, _comp, ev, kw in warn_app.logs
    )


def test_mobile_methods_reject_non_canonical_ingress_targets(tmp_path: Path) -> None:
    bind_home_identity(tmp_path)
    app = App(mobe_home=tmp_path, forwarding_supervisor=Sup(address=ADDR))
    created = _inv(app, 'mobile.pair.create', {})
    _pair_binding(app, created, CP_A, 'Phone A')
    bad_targets = (
        '',
        'unix:/tmp/mobe.sock',
        'pipe:' + ('a' * 32),
        'tcp:127.0.0.1:7449',
        'local:' + ('A' * 32),
        'local:' + ('a' * 31),
        'local:' + ('a' * 32) + '\n',
        'local:../' + ('a' * 29),
    )
    for bad in bad_targets:
        app.mobile_ingress_target = lambda value=bad: value  # type: ignore[method-assign]
        assert desired_mobile_exposure_for_app(app) is None
        _err(app, 'mobile.pair.create', {}, 'FORWARDING_UNAVAILABLE')


def test_refuse_current_pair_and_retry_same_phone_without_reusing_decisions(tmp_path: Path) -> None:
    host = derive_target_host(bind_home_identity(tmp_path), PUB)
    clock, sup = FakeClock(), Sup(address=ADDR)
    app = App(mobe_home=tmp_path, forwarding_supervisor=sup, clock_ms=clock)
    store = app.mobile_access_store()
    original = _inv(app, 'mobile.pair.create', {'port': 7555})
    previous = {'clientPublic': CP_A, 'pairingId': original['pairingId']}
    _err(app, 'mobile.pair.reject', previous, E.TARGET_NOT_FOUND)
    first = parse_pairing_code(original['pairingCode'])
    args = dict(target_host=host, client_public=CP_A, tunnel_public=CP_A, expected_target_host=host)
    store.handle_pair_request(secret=first.secret, installation_name='Phone A', **args)
    _err(app, 'mobile.pair.reject', {'clientPublic': CP_A}, E.INVALID_ARGUMENT)
    _err(app, 'mobile.pair.reject', {**previous, 'clientPublic': CP_B}, E.TARGET_NOT_FOUND)
    assert _inv(app, 'mobile.pair.reject', previous) == {'rejected': True, 'pairingId': original['pairingId']}
    assert _inv(app, 'mobile.pair.status', {})['pending'] is None
    assert desired_mobile_exposure_for_app(app) == (7555, FAKE_MOBILE_INGRESS_TARGET)
    _err(app, 'mobile.pair.confirm', previous, E.PREVIEW_EXPIRED)
    _err(app, 'mobile.pair.create', {'port': 7556}, E.INVALID_ARGUMENT)
    another = _inv(app, 'mobile.pair.create', {})
    assert another['pairingId'] != original['pairingId']
    assert another['expiresAtMs'] == original['expiresAtMs']
    second = parse_pairing_code(another['pairingCode'])
    store.handle_pair_request(secret=second.secret, installation_name='Phone A', **args)
    for method in ('mobile.pair.confirm', 'mobile.pair.reject'):
        _err(app, method, previous, E.TARGET_NOT_FOUND)
    assert store.handle_pair_status(secret=second.secret, **args).bearer is None
    current = {**previous, 'pairingId': another['pairingId']}
    _err(app, 'mobile.pair.confirm', {'requestId': CP_A[8:16], 'pairingId': another['pairingId']}, E.INVALID_ARGUMENT)
    assert _inv(app, 'mobile.pair.confirm', current)['status'] == 'confirmed'
    _err(app, 'mobile.pair.confirm', current, E.TARGET_NOT_FOUND)
    _err(app, 'mobile.pair.reject', current, E.TARGET_NOT_FOUND)
    assert store.handle_pair_status(secret=second.secret, **args).bearer is not None
    clock.advance_ms(PAIRING_TTL_MS)
    MobileAdmissionServer(app)._retire_expired_exposure()
    assert sup.mobile_unexpose_calls == []
    assert desired_mobile_exposure_for_app(app) == (7555, FAKE_MOBILE_INGRESS_TARGET)


def test_expiring_a_rejection_preserves_a_new_request_and_another_binding(tmp_path: Path) -> None:
    host = derive_target_host(bind_home_identity(tmp_path), PUB)
    clock, sup = FakeClock(), Sup(address=ADDR)
    app = App(mobe_home=tmp_path, forwarding_supervisor=sup, clock_ms=clock)
    store = app.mobile_access_store()
    binding = _pair_binding(app, _inv(app, 'mobile.pair.create', {'port': 7555}), CP_B, 'Phone B')
    first = _inv(app, 'mobile.pair.create', {})
    args = dict(target_host=host, client_public=CP_A, tunnel_public=CP_A, expected_target_host=host)
    secret = parse_pairing_code(first['pairingCode']).secret
    store.handle_pair_request(secret=secret, installation_name='Phone A', **args)
    _inv(app, 'mobile.pair.reject', {'clientPublic': CP_A, 'pairingId': first['pairingId']})
    assert _inv(app, 'mobile.pair.status', {})['bindings'][0]['status'] == 'ACTIVE'
    _inv(app, 'mobile.pair.revoke', {'bindingId': binding})
    assert sup.mobile_unexpose_calls == [] and store.exposed_port() == 7555
    clock.advance_ms(1000)
    second = _inv(app, 'mobile.pair.create', {})
    clock.advance_ms(PAIRING_TTL_MS - 1000)
    MobileAdmissionServer(app)._retire_expired_exposure()
    assert sup.mobile_unexpose_calls == []
    assert desired_mobile_exposure_for_app(app) == (7555, FAKE_MOBILE_INGRESS_TARGET)
    assert _inv(app, 'mobile.pair.status', {})['pending']['pairingId'] == second['pairingId']
    assert not any('rejectedClient' in item for item in json.loads(store.path.read_bytes())['tombstones'])


@pytest.mark.parametrize('reason', ['expired', 'rate-limit'])
def test_exposure_cleanup_retries_after_the_store_forgets_the_port(tmp_path: Path, reason: str) -> None:
    host = derive_target_host(bind_home_identity(tmp_path), PUB)
    clock, sup = FakeClock(), Sup(address=ADDR, fail_mobile_unexpose=RuntimeError('busy'))
    app = App(mobe_home=tmp_path, forwarding_supervisor=sup, clock_ms=clock)
    server, store = MobileAdmissionServer(app), app.mobile_access_store()
    first = _inv(app, 'mobile.pair.create', {'port': 7555})
    args = dict(target_host=host, client_public=CP_A, tunnel_public=CP_A, expected_target_host=host)
    store.handle_pair_request(secret=parse_pairing_code(first['pairingCode']).secret, installation_name='Phone A', **args)
    _inv(app, 'mobile.pair.reject', {'clientPublic': CP_A, 'pairingId': first['pairingId']})
    clock.advance_ms(1000)
    second = _inv(app, 'mobile.pair.create', {})
    clock.advance_ms(PAIRING_TTL_MS - 1000)
    server._retire_expired_exposure()
    assert not app.logs and sup.mobile_exposed_port == 7555
    if reason == 'expired':
        clock.advance_ms(1000)
        with pytest.raises(DaemonRequestError) as error:
            store.handle_pair_status(secret=parse_pairing_code(second['pairingCode']).secret, **args)
        assert error.value.code == E.PREVIEW_EXPIRED
    else:
        for _ in range(MAX_PAIR_ATTEMPTS + 1):
            with pytest.raises(DaemonRequestError) as error:
                store.handle_pair_request(secret='X' * 43, installation_name='Phone A', **args)
        assert error.value.code == E.RATE_LIMITED
    assert store.exposed_port() is None
    server._retire_expired_exposure()
    assert any(ev == 'mobile.expose.unexpose_failed' for _, _, ev, _ in app.logs)
    assert sup.mobile_exposed_port == 7555
    sup._fail_mobile_unexpose = None
    server._retire_expired_exposure()
    server._retire_expired_exposure()
    assert sup.mobile_unexpose_calls == [7555] and sup.mobile_exposed_port is None


def test_creation_disk_failure_retires_only_an_unneeded_exposure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mobe.core.edge.api.request_catalog.mobile import state as mobile_state

    bind_home_identity(tmp_path)
    sup = Sup(address=ADDR)
    app = App(mobe_home=tmp_path, forwarding_supervisor=sup)
    for active in (False, True):
        if active:
            _pair_binding(app, _inv(app, 'mobile.pair.create', {'port': 7555}), CP_B, 'Phone B')
        with monkeypatch.context() as bad_disk:
            bad_disk.setattr(mobile_state, 'atomic_json_write', lambda *_a, **_k: (_ for _ in ()).throw(OSError('disk full')))
            with pytest.raises((OSError, DaemonRequestError)):
                _inv(app, 'mobile.pair.create', {'port': 7555})
        assert sup.mobile_unexpose_calls == [7555]
        assert sup.mobile_exposed_port == (7555 if active else None)


def test_other_owner_binding_does_not_keep_this_owner_ingress_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bind_home_identity(tmp_path)
    sup = Sup(address=ADDR)
    app = App(mobe_home=tmp_path, forwarding_supervisor=sup)
    _pair_binding(app, _inv(app, 'mobile.pair.create', {'port': 7555}), CP_B, 'Phone B')
    monkeypatch.setattr(app, 'trusted_owner_uid', lambda: 'u.another')
    assert desired_mobile_exposure_for_app(app) is None
    MobileAdmissionServer(app)._retire_expired_exposure()
    assert sup.mobile_unexpose_calls == [7555] and sup.mobile_exposed_port is None


def test_disk_failure_cleanup_waits_for_new_pairing_and_leaves_idle_listener_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mobe.core.edge.api.request_catalog.mobile import state as mobile_state

    bind_home_identity(tmp_path)
    clock, sup = FakeClock(), Sup(address=ADDR, fail_mobile_unexpose=RuntimeError('busy'))
    app = App(mobe_home=tmp_path, forwarding_supervisor=sup, clock_ms=clock)
    server = MobileAdmissionServer(app)
    with monkeypatch.context() as bad_disk:
        bad_disk.setattr(mobile_state, 'atomic_json_write', lambda *_a, **_k: (_ for _ in ()).throw(OSError('disk full')))
        with pytest.raises((OSError, DaemonRequestError)):
            _inv(app, 'mobile.pair.create', {'port': 7555})
    assert any(ev == 'mobile.expose.unexpose_failed' for _, _, ev, _ in app.logs)
    sup._fail_mobile_unexpose = None
    store = app.mobile_access_store()
    create = store.create

    def during_create(**kwargs: Any) -> Any:
        assert store.exposure_lock.locked()
        server._retire_expired_exposure()
        assert sup.mobile_unexpose_calls == []
        return create(**kwargs)

    with monkeypatch.context() as concurrent:
        concurrent.setattr(store, 'create', during_create)
        _inv(app, 'mobile.pair.create', {'port': 7555})
    server._retire_expired_exposure()
    assert sup.mobile_exposed_port == 7555 and sup.mobile_unexpose_calls == []
    clock.advance_ms(PAIRING_TTL_MS)
    server._retire_expired_exposure()
    assert sup.mobile_unexpose_calls == [7555] and sup.mobile_exposed_port is None
    monkeypatch.setattr(app, 'mobile_unexpose', lambda: pytest.fail('idle cleanup invoked forwarding'))
    monkeypatch.setattr(app, 'trusted_owner_uid', lambda: pytest.fail('idle cleanup read identity'))
    monkeypatch.setattr(mobile_state, 'atomic_json_write', lambda *_a, **_k: pytest.fail('idle cleanup wrote to disk'))
    server._retire_expired_exposure()
