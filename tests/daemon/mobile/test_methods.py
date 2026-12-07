'''Registry-level tests for mobile.pair.create, status, confirm, and revoke.'''

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.request_catalog.mobile import (
    DEFAULT_MOBILE_PORT, MOBILE_PAIR_CONFIRM_SPEC, MOBILE_PAIR_CREATE_SPEC,
    MOBILE_PAIR_REVOKE_SPEC, MOBILE_PAIR_STATUS_SPEC, derive_target_host,
    parse_intro_code, parse_pairing_code,
)
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.edge.services.forwarding.authority import ForwardingControllerAuthority
from mobe.kernel import DaemonRequestError, ipc_errors as E
from tests.support.runtime._owned_applications import owned_applications as owned_applications

from .support import (
    CLIENT_PUBLIC_A as CP_A, CLIENT_PUBLIC_B as CP_B, FakeDaemonApp as App,
    FakeForwardingSupervisor as Sup, TEST_ISSUER, TEST_OWNER, TEST_OWNER_UID, TEST_USER_ID,
    VECTOR_ADDRESS as ADDR, VECTOR_SERVER_PUBLIC as PUB, bind_home_identity,
)

_inv = METHOD_REGISTRY.invoke


def _err(app: Any, method: str, params: dict[str, Any], code: str, cls: type[DaemonRequestError] = DaemonRequestError) -> None:
    with pytest.raises(cls) as e:
        _inv(app, method, params)
    assert e.value.code == code


def test_mobile_method_specs_match_frozen_metadata() -> None:
    for spec in (MOBILE_PAIR_CREATE_SPEC, MOBILE_PAIR_CONFIRM_SPEC, MOBILE_PAIR_REVOKE_SPEC):
        assert spec.name in METHOD_REGISTRY
        assert (spec.audience, spec.http_exposed, spec.mode, spec.confirmation, spec.mutates, spec.retry) == (('internal',), False, 'unary', 'none', True, 'never')
        assert all(err.code != 'SERVICE_NOT_READY' for err in spec.errors)
    s = MOBILE_PAIR_STATUS_SPEC
    assert s.name in METHOD_REGISTRY and (s.audience, s.http_exposed, s.mutates, s.retry) == (('internal',), False, False, 'safe')
    assert all(err.code != 'SERVICE_NOT_READY' for err in s.errors)


def test_pair_create_refuses_when_forwarding_not_ready_without_creating_record(tmp_path: Path) -> None:
    bind_home_identity(tmp_path)
    for sup in (None, Sup(state='stopped'), Sup(has_backend=False), Sup(server_public='bad'), Sup(), Sup(address='not-a-tailcat-addr')):
        app = App(mobe_home=tmp_path, forwarding_supervisor=sup)
        _err(app, 'mobile.pair.create', {}, 'FORWARDING_UNAVAILABLE')
        assert app.mobile_access_store().status_snapshot(owner_uid=TEST_OWNER_UID).pending is None


def test_mobile_methods_require_restore_done_and_trusted_owner_uid(tmp_path: Path) -> None:
    sup = Sup(address=ADDR)
    calls = (('mobile.pair.create', {}), ('mobile.pair.status', {}), ('mobile.pair.confirm', {'clientPublic': CP_A}), ('mobile.pair.revoke', {'bindingId': 'mb_missing'}))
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
    assert intro.address == ADDR and intro.port == DEFAULT_MOBILE_PORT
    assert pairing.target_host == th and pairing.expires_at_ms == created['expiresAtMs']
    log_blob = json.dumps(app.logs, ensure_ascii=False)
    assert ADDR not in log_blob and pairing.secret not in log_blob and created['shortCode'] not in log_blob
    _err(app, 'mobile.pair.confirm', {}, E.INVALID_ARGUMENT)

    store = app.mobile_access_store()
    store.handle_pair_request(target_host=th, secret=pairing.secret, client_public=CP_A, installation_name='Work Phone', tunnel_public=CP_A, expected_target_host=th)
    waiting = _inv(app, 'mobile.pair.status', {})
    assert waiting['pending'] == {'status': 'PENDING_CONFIRM', 'targetHost': th, 'expiresAtMs': created['expiresAtMs'], 'clientPublic': CP_A, 'installationName': 'Work Phone'}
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
    first._forwarding_supervisor = SimpleNamespace(state='running', endpoints=lambda: SimpleNamespace(controller=auth), close=lambda: None)
    assert first.mobile_forwarding_server_public() == PUB and first.mobile_forwarding_intro() is None
    addr_file.parent.mkdir(parents=True, exist_ok=True)
    addr_file.write_text(ADDR + '\n', encoding='utf-8')
    assert first.mobile_forwarding_intro() == (ADDR, PUB)
    assert _inv(first, 'mobile.pair.create', {})['targetHost'] == derive_target_host(uid, PUB)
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
