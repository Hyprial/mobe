'''State-machine, persistence, rate-limit and authorization tests for MobileAccessStore.'''

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mobe.core.edge.api.request_catalog.mobile import (
    MAX_PAIR_ATTEMPTS, MAX_PAIR_STATUS_POLLS, PAIRING_TTL_MS, MobileAccessError,
    MobileAccessStore, mobile_access_store_path, sha256_hex, short_code_to_secret,
)
from mobe.core.edge.api.request_catalog.mobile import state as mobile_state
from mobe.kernel import ipc_errors as E

from .support import CLIENT_PUBLIC_A as CP_A, CLIENT_PUBLIC_B as CP_B, FakeClock, VECTOR_OWNER_UID as UID, VECTOR_TARGET_HOST as HOST


def _new(tmp: Path, clock: FakeClock | None = None) -> tuple[MobileAccessStore, Path, FakeClock]:
    c, p = clock or FakeClock(), mobile_access_store_path(tmp)
    return MobileAccessStore(p, clock_ms=c), p, c


def _mk(s: MobileAccessStore, uid: str = UID) -> Any:
    return s.create(owner_uid=uid, target_host=HOST)


def _req(s: MobileAccessStore, sec: str, cp: str = CP_A, *, name: str = 'Phone A', tp: str | None = None, th: str = HOST, eth: str = HOST) -> Any:
    return s.handle_pair_request(target_host=th, secret=sec, client_public=cp, installation_name=name, tunnel_public=cp if tp is None else tp, expected_target_host=eth)


def _stat(s: MobileAccessStore, sec: str, cp: str = CP_A, *, tp: str | None = None, th: str = HOST, eth: str = HOST) -> Any:
    return s.handle_pair_status(target_host=th, secret=sec, client_public=cp, tunnel_public=cp if tp is None else tp, expected_target_host=eth)


def _auth(s: MobileAccessStore, bearer: str, cp: str = CP_A, *, owner: str = UID, th: str = HOST) -> Any:
    return s.authenticate_bearer(bearer=bearer, tunnel_public=cp, current_owner_uid=owner, expected_target_host=th)


def _err(fn: Callable[[], Any], code: str | None = None, reason: str | None = None) -> None:
    with pytest.raises(MobileAccessError) as e:
        fn()
    if code is not None:
        assert e.value.code == code
    if reason is not None:
        assert e.value.data == {'reason': reason}


def _pair(s: MobileAccessStore, cp: str, name: str, uid: str = UID) -> tuple[str, str]:
    c = _mk(s, uid)
    _req(s, c.secret, cp, name=name)
    s.confirm(owner_uid=uid, client_public=cp)
    i = _stat(s, c.secret, cp)
    assert i.bearer is not None and i.binding_id is not None
    return i.binding_id, i.bearer


def _logs() -> tuple[list[tuple[str, str, str, dict[str, object]]], Callable[..., None]]:
    out: list[tuple[str, str, str, dict[str, object]]] = []
    return out, lambda lvl, comp, ev, **kw: out.append((lvl, comp, ev, kw))


def test_full_pairing_lifecycle_qr_and_short_code_with_hash_only_storage(tmp_path: Path) -> None:
    s, path, _ = _new(tmp_path)
    c = _mk(s)
    assert c.target_host == HOST and c.generation == 0
    raw = path.read_text(encoding='utf-8')
    assert c.secret not in raw and c.short_code not in raw and short_code_to_secret(c.short_code) not in raw
    assert sha256_hex(c.secret) in raw and sha256_hex(short_code_to_secret(c.short_code)) in raw
    if os.name == 'posix':
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    assert _req(s, short_code_to_secret(c.short_code), name='  Alice Phone  ').status == 'pending'
    ps = _stat(s, c.secret)
    assert ps.status == 'pending' and ps.bearer is None
    conf = s.confirm(owner_uid=UID, client_public=CP_A)
    assert conf.client_public == CP_A and conf.installation_name == 'Alice Phone'

    _err(lambda: _stat(s, c.secret, CP_B), E.CALLER_NOT_AUTHORIZED, 'tunnel-mismatch')
    i = _stat(s, c.secret)
    assert i.status == 'confirmed' and i.bearer is not None and i.generation == 1
    raw_after = path.read_text(encoding='utf-8')
    assert i.bearer not in raw_after and sha256_hex(i.bearer) in raw_after
    _err(lambda: _stat(s, c.secret), E.PREVIEW_EXPIRED, 'pairing-expired')
    b = _auth(MobileAccessStore(path), i.bearer)
    assert b.owner_uid == UID and b.status == 'ACTIVE'


def test_repair_revokes_prior_binding_and_revoke_by_client_public_clears_all(tmp_path: Path) -> None:
    s, path, _ = _new(tmp_path)
    b1, t1 = _pair(s, CP_A, 'Phone A')
    b2, t2 = _pair(s, CP_A, 'Phone A v2')
    assert b1 != b2 and _auth(s, t2).binding_id == b2
    _err(lambda: _auth(s, t1), reason='binding-revoked')

    data = json.loads(path.read_text(encoding='utf-8'))
    for x in data['bindings']:
        x['status'], x['revokedAtMs'] = 'ACTIVE', None
    path.write_text(json.dumps(data), encoding='utf-8')
    rel = MobileAccessStore(path)
    assert rel.revoke(owner_uid=UID, client_public=CP_A).binding_id == b2
    for tok in (t1, t2):
        _err(lambda tok=tok: _auth(rel, tok), reason='binding-revoked')


def test_pending_confirm_locks_first_client_and_blocks_hijack(tmp_path: Path) -> None:
    s, _, _ = _new(tmp_path)
    c = _mk(s)
    assert _req(s, c.secret, CP_A, name='Phone A').status == 'pending'
    assert _req(s, c.secret, CP_A, name='Phone A Renamed').status == 'pending'
    _err(lambda: _req(s, c.secret, CP_B, name='Attacker'), E.CALLER_NOT_AUTHORIZED, 'tunnel-mismatch')
    _err(lambda: s.confirm(owner_uid=UID, client_public=CP_B), E.TARGET_NOT_FOUND)
    conf = s.confirm(owner_uid=UID, client_public=CP_A)
    assert conf.client_public == CP_A and conf.installation_name == 'Phone A'
    _err(lambda: s.confirm(owner_uid=UID), E.INVALID_ARGUMENT)
    _err(lambda: s.confirm(owner_uid=UID, client_public=CP_A, request_id=CP_A[8:16]), E.INVALID_ARGUMENT)


def test_confirm_by_request_id_still_requires_a_live_waiting_request(tmp_path: Path) -> None:
    s, _, clk = _new(tmp_path)
    _err(lambda: s.confirm(owner_uid=UID, request_id=CP_A[8:16]), E.PREVIEW_EXPIRED, 'pairing-expired')
    c = _mk(s)
    _err(lambda: s.confirm(owner_uid=UID, request_id=CP_A[8:16]), E.TARGET_NOT_FOUND)
    assert _req(s, c.secret, CP_A, name='Phone A').status == 'pending'
    _err(lambda: s.confirm(owner_uid=UID, request_id=CP_B[8:16]), E.TARGET_NOT_FOUND)
    clk.advance_ms(PAIRING_TTL_MS)
    _err(lambda: s.confirm(owner_uid=UID, request_id=CP_A[8:16]), E.PREVIEW_EXPIRED, 'pairing-expired')
    _err(lambda: s.confirm(owner_uid=UID, request_id=CP_A[8:16]), E.PREVIEW_EXPIRED, 'pairing-expired')


def test_request_id_that_matches_two_waiting_phones_is_refused_not_guessed() -> None:
    twin = 'nodekey:' + CP_A[8:16] + 'c' * 56
    assert mobile_state.match_request_id([CP_A], CP_A[8:16]) == CP_A
    assert mobile_state.match_request_id([CP_A, CP_B], CP_B[8:16]) == CP_B
    _err(lambda: mobile_state.match_request_id([CP_B], CP_A[8:16]), E.TARGET_NOT_FOUND)
    _err(lambda: mobile_state.match_request_id([CP_A, twin], CP_A[8:16]), E.AMBIGUOUS_TARGET, 'request-id-ambiguous')


def test_tombstoned_secrets_return_preview_expired_without_burning_new_budget(tmp_path: Path) -> None:
    s, path, clk = _new(tmp_path)
    first, second = _mk(s), _mk(s)
    rel = MobileAccessStore(path, clock_ms=clk)
    for dead in (first.secret, short_code_to_secret(first.short_code)):
        for _ in range(MAX_PAIR_ATTEMPTS + 2):
            _err(lambda d=dead: _req(rel, d), E.PREVIEW_EXPIRED, 'pairing-expired')
            _err(lambda d=dead: _stat(rel, d), E.PREVIEW_EXPIRED, 'pairing-expired')
    assert _req(rel, second.secret).status == 'pending'
    clk.advance_ms(PAIRING_TTL_MS)
    _err(lambda: _req(rel, second.secret), E.PREVIEW_EXPIRED)


def test_required_security_arguments_cannot_be_omitted(tmp_path: Path) -> None:
    s, _, _ = _new(tmp_path)
    _, bearer = _pair(s, CP_A, 'Phone A')
    c, a = _mk(s), s
    any_s: Any = a
    for call in (
        lambda: any_s.handle_pair_request(target_host=HOST, secret=c.secret, client_public=CP_A, installation_name='Phone A', tunnel_public=CP_A),
        lambda: any_s.handle_pair_status(target_host=HOST, secret=c.secret, client_public=CP_A, tunnel_public=CP_A),
        lambda: any_s.authenticate_bearer(bearer=bearer, tunnel_public=CP_A, expected_target_host=HOST),
        lambda: any_s.authenticate_bearer(bearer=bearer, tunnel_public=CP_A, current_owner_uid=UID),
    ):
        with pytest.raises(TypeError):
            call()
    _err(lambda: _auth(s, bearer, th='h.' + ('a' * 26)), E.TARGET_NOT_FOUND, 'target-mismatch')


def test_validation_order_target_and_tunnel_mismatch_do_not_consume_attempts(tmp_path: Path) -> None:
    s, _, _ = _new(tmp_path)
    c, wh, ws = _mk(s), 'h.' + ('a' * 26), 'B' * 43
    for _ in range(MAX_PAIR_ATTEMPTS + 2):
        _err(lambda: _req(s, ws, th=wh), E.TARGET_NOT_FOUND, 'target-mismatch')
        _err(lambda: _req(s, ws, tp=CP_B), E.CALLER_NOT_AUTHORIZED, 'tunnel-mismatch')
    assert _req(s, c.secret).status == 'pending'


def test_sixth_pair_attempt_invalidates_record_and_tombstones_secret(tmp_path: Path) -> None:
    s, _, _ = _new(tmp_path)
    c = _mk(s)
    for i in range(MAX_PAIR_ATTEMPTS):
        bad = f'code:{11111111 + i}' if i % 2 == 0 else ('C' * 43)
        _err(lambda b=bad: _req(s, b), reason='pairing-secret')
    _err(lambda: _req(s, c.secret), E.RATE_LIMITED)
    fresh = _mk(s)
    _err(lambda: _req(s, c.secret), E.PREVIEW_EXPIRED)
    assert _req(s, fresh.secret).status == 'pending'


def test_pair_status_poll_cap_does_not_burn_pair_attempts(tmp_path: Path) -> None:
    s, _, _ = _new(tmp_path)
    c = _mk(s)
    for _ in range(MAX_PAIR_STATUS_POLLS):
        st = _stat(s, c.secret)
        assert st.status == 'pending' and st.bearer is None
    _err(lambda: _stat(s, c.secret), E.RATE_LIMITED)
    assert _req(s, c.secret).status == 'pending'


def test_revoke_is_isolated_and_generation_is_monotonic_across_lifecycle(tmp_path: Path) -> None:
    s, _, _ = _new(tmp_path)
    ba, ta = _pair(s, CP_A, 'Phone A')
    ga = s.generation
    _, tb = _pair(s, CP_B, 'Phone B')
    assert s.generation == ga + 1
    assert s.revoke(owner_uid=UID, binding_id=ba).binding_id == ba and s.generation == ga + 2
    _err(lambda: _auth(s, ta, CP_A), reason='binding-revoked')
    assert _auth(s, tb, CP_B).client_public == CP_B
    _err(lambda: _auth(s, tb, CP_B, owner='u:other'), reason='owner-changed')
    _err(lambda: _auth(s, tb, CP_A), reason='tunnel-mismatch')
    assert s.bump_generation() == ga + 3


def test_corrupt_and_invalid_utf8_state_files_start_empty_without_raising(tmp_path: Path) -> None:
    path = mobile_access_store_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    logged, log = _logs()
    path.write_bytes(b'\xff\xfe{garbage')
    assert MobileAccessStore(path, log=log).generation == 0 and logged and logged[-1][0] == 'warn'
    for payload in ('{not valid json', '[' * 2000 + ']' * 2000, json.dumps({'schemaVersion': 999})):
        path.write_text(payload, encoding='utf-8')
        assert MobileAccessStore(path, log=log).generation == 0


def test_persist_failure_rolls_back_in_memory_mutations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s, _, _ = _new(tmp_path)
    bid, bearer = _pair(s, CP_A, 'Phone A')
    _req(s, _mk(s).secret, CP_B, name='Phone B')
    gen = s.generation
    monkeypatch.setattr(mobile_state, 'atomic_json_write', lambda *_a, **_k: (_ for _ in ()).throw(OSError('disk full')))
    for act in (lambda: _mk(s), lambda: s.confirm(owner_uid=UID, client_public=CP_B), lambda: s.revoke(owner_uid=UID, binding_id=bid)):
        with pytest.raises(OSError):
            act()
    snap = s.status_snapshot(owner_uid=UID)
    assert s.generation == gen and snap.pending is not None and snap.pending.status == 'PENDING_CONFIRM' and snap.pending.client_public == CP_B
    assert _auth(s, bearer).status == 'ACTIVE'


def test_bump_generation_skips_disk_when_absent_and_survives_directory_conflict(tmp_path: Path) -> None:
    s, path, _ = _new(tmp_path)
    assert not path.exists() and s.bump_generation() == 1 and not path.exists()
    conflict = tmp_path / 'conflict' / 'mobile-access.json'
    conflict.mkdir(parents=True, exist_ok=True)
    logged, log = _logs()
    assert MobileAccessStore(conflict, log=log).bump_generation() == 0
    assert any(ev == 'mobile.access_store.bump_failed' for _, _, ev, _ in logged)


def test_rejection_is_specific_to_the_request_and_never_revokes_a_binding(tmp_path: Path) -> None:
    s, path, clock = _new(tmp_path)
    binding, bearer = _pair(s, CP_B, 'Phone B')
    first = _mk(s)
    _req(s, first.secret)
    _err(lambda: s.reject(owner_uid='different', client_public=CP_A, pairing_id=first.pairing_id), E.TARGET_NOT_FOUND)
    s.reject(owner_uid=UID, client_public=CP_A, pairing_id=first.pairing_id)
    restored = MobileAccessStore(path, clock_ms=clock)
    assert _auth(restored, bearer, CP_B).binding_id == binding
    second = _mk(restored)
    for invalid in (first.secret, short_code_to_secret(first.short_code)):
        for _ in range(MAX_PAIR_ATTEMPTS + 1):
            _err(lambda: _req(restored, invalid), E.PREVIEW_EXPIRED, 'pairing-expired')
            _err(lambda: _stat(restored, invalid), E.PREVIEW_EXPIRED, 'pairing-rejected')
        _err(lambda: _stat(restored, invalid, CP_B), E.PREVIEW_EXPIRED, 'pairing-expired')
        _err(lambda: _stat(restored, invalid, tp=CP_B), E.CALLER_NOT_AUTHORIZED, 'tunnel-mismatch')
    assert _req(restored, second.secret).status == 'pending'
    clock.advance_ms(PAIRING_TTL_MS)
    _err(lambda: _stat(restored, first.secret), E.PREVIEW_EXPIRED, 'pairing-expired')
    _err(lambda: restored.reject(owner_uid=UID, client_public=CP_A, pairing_id=second.pairing_id), E.PREVIEW_EXPIRED)


def test_rejected_or_active_short_code_is_not_recycled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s, path, _ = _new(tmp_path)
    first = _mk(s)
    before = path.read_bytes()
    monkeypatch.setattr(mobile_state, 'generate_short_code', lambda: first.short_code)
    _err(lambda: _mk(s), E.DAEMON_ERROR)
    assert path.read_bytes() == before
    _req(s, first.secret)
    s.reject(owner_uid=UID, client_public=CP_A, pairing_id=first.pairing_id)
    alt = '11111111' if first.short_code != '11111111' else '22222222'
    candidates = iter((first.short_code, alt))
    monkeypatch.setattr(mobile_state, 'generate_short_code', lambda: next(candidates))
    assert _mk(s).short_code == alt


def test_a_repeated_qr_is_discarded_before_the_mobile_change_is_published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s, _, _ = _new(tmp_path)
    first = _mk(s)
    replacement = mobile_state.generate_pairing_secret()
    other_code = '11111111' if first.short_code != '11111111' else '22222222'
    monkeypatch.setattr(mobile_state, 'generate_short_code', lambda: other_code)
    candidates = iter((first.secret, replacement))
    monkeypatch.setattr(mobile_state, 'generate_pairing_secret', lambda: next(candidates))
    assert _mk(s).secret == replacement
    _err(lambda: _req(s, first.secret), E.PREVIEW_EXPIRED, 'pairing-expired')


def test_legacy_round_migration_and_rejection_are_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s, path, clock = _new(tmp_path)
    first = _mk(s)
    _req(s, first.secret)
    data = json.loads(path.read_bytes())
    data['pendingPairing'].pop('pairingId', None)
    path.write_text(json.dumps(data), encoding='utf-8')
    legacy = MobileAccessStore(path, clock_ms=clock)
    with monkeypatch.context() as bad_disk:
        bad_disk.setattr(mobile_state, 'atomic_json_write', lambda *_a, **_k: (_ for _ in ()).throw(OSError('disk full')))
        with pytest.raises(OSError):
            legacy.status_snapshot(owner_uid=UID)
    migrated = legacy.status_snapshot(owner_uid=UID).pending
    assert migrated is not None and migrated.pairing_id
    restored = MobileAccessStore(path, clock_ms=clock)
    assert restored.status_snapshot(owner_uid=UID).pending == migrated
    with monkeypatch.context() as bad_disk:
        bad_disk.setattr(mobile_state, 'atomic_json_write', lambda *_a, **_k: (_ for _ in ()).throw(OSError('disk full')))
        with pytest.raises(OSError):
            restored.reject(owner_uid=UID, client_public=CP_A, pairing_id=migrated.pairing_id)
    assert restored.status_snapshot(owner_uid=UID).pending == migrated
    assert _stat(restored, first.secret).status == 'pending'
