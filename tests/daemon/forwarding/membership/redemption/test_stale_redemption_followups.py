"""Degraded-record follow-ups from the 0.5.5.3.4 review: no retryable record may
outlive a permanently refused receipt, and pre-``retryable`` records are read honestly."""

from __future__ import annotations

import json
from types import SimpleNamespace

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.composition.tailnet import build_tailnet_service
from mobe.core.edge.services import tailnet
from mobe.core.edge.services.tailnet import degraded_redemption_path
from mobe.core.edge.services.tailnet.lifecycle import join as tailnet_join


def _receipt(home, tailnet_id: str, invite_id: str, code: str | None) -> None:
    path = tailnet.receipt_path(home, tailnet_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    invite = {'tailnetId': tailnet_id, 'inviteId': invite_id, 'authority': {}, 'token': 'secret'}
    receipt = {
        'state': 'pending',
        'params': {'tailnetId': tailnet_id, 'authority': {}},
        'redemption': {'operationId': 'redeem-' + invite_id, 'invite': invite},
        'diagnostics': {'source': 'invite-v2'},
    }
    if code is not None:
        receipt['lastError'] = {'code': code, 'at': '2026-11-07T00:00:00+00:00'}
    path.write_text(json.dumps(receipt))


def _app(home, calls: list[str]):
    def rpc(op, params):
        calls.append(op)
        raise AssertionError('a stale invite must not be replayed')

    app = SimpleNamespace(mobe_home=home, _forwarding_supervisor=SimpleNamespace(membership_request=rpc))
    app._tailnet_service = build_tailnet_service(app)
    return app


def test_a_retryable_record_over_a_stale_receipt_turns_stale_after_one_tick(tmp_path, monkeypatch):
    """A transient degrade, then an explicit join of the same inviteId refused permanently."""
    tailnet.record_degraded_redemption(tmp_path, tailnet_id='space', invite_id='old',
                                         code='AUTHORITY_UNREACHABLE', error='unreachable')
    record = tailnet.read_degraded_redemption(tmp_path)
    assert record['retryable'] is True
    record['nextAttemptAtMs'] = 0
    degraded_redemption_path(tmp_path).write_text(json.dumps(record))
    _receipt(tmp_path, 'space', 'old', 'INVITE_EXPIRED')
    calls: list[str] = []
    app = _app(tmp_path, calls)

    _ForwardingOpsMixin._retry_degraded_redemption_throttled(app)
    held = tailnet.read_degraded_redemption(tmp_path)
    assert held['code'] == 'INVITE_EXPIRED' and held['retryable'] is False
    assert held['nextAttemptAtMs'] is None

    reads = []
    original_read_receipt = tailnet_join.read_receipt
    original_read_receipts = tailnet_join.read_receipts
    monkeypatch.setattr(
        tailnet_join,
        'read_receipt',
        lambda home, tailnet_id: reads.append(('one', tailnet_id)) or original_read_receipt(home, tailnet_id),
    )
    monkeypatch.setattr(
        tailnet_join,
        'read_receipts',
        lambda home: reads.append(('all', home)) or original_read_receipts(home),
    )
    for _ in range(20):
        _ForwardingOpsMixin._retry_degraded_redemption_throttled(app)
    assert reads == [] and calls == []


def test_a_start_rewrites_a_retryable_record_whose_receipt_is_stale(tmp_path):
    tailnet.record_degraded_redemption(tmp_path, tailnet_id='space', invite_id='old',
                                         code='AUTHORITY_UNREACHABLE', error='unreachable')
    _receipt(tmp_path, 'space', 'old', 'INVITE_EXPIRED')
    calls: list[str] = []
    tailnet.hold_stale_redemptions(tmp_path, tailnet.read_receipts(tmp_path), None)
    record = tailnet.read_degraded_redemption(tmp_path)
    assert record['retryable'] is False and record['code'] == 'INVITE_EXPIRED'
    assert calls == []


def test_a_record_written_before_retryable_existed_is_read_by_its_code(tmp_path, monkeypatch):
    path = degraded_redemption_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'tailnetId': 'space', 'inviteId': 'old', 'code': 'INVITE_EXPIRED',
                                'error': 'expired', 'attempts': 3, 'nextAttemptAtMs': 0}))
    record = tailnet.read_degraded_redemption(tmp_path)
    assert record['retryable'] is False and record['nextAttemptAtMs'] is None

    reads = []
    monkeypatch.setattr(tailnet_join, 'read_receipt', lambda home, tailnet_id: reads.append(tailnet_id) or None)
    monkeypatch.setattr(tailnet_join, 'read_receipts', lambda home: reads.append(home) or {})
    _ForwardingOpsMixin._retry_degraded_redemption_throttled(_app(tmp_path, []))
    assert reads == []

    path.write_text(json.dumps({'tailnetId': 'space', 'inviteId': 'old', 'code': 'AUTHORITY_UNREACHABLE',
                                'error': 'unreachable', 'attempts': 1, 'nextAttemptAtMs': 5}))
    legacy_transient = tailnet.read_degraded_redemption(tmp_path)
    assert legacy_transient['retryable'] is True and legacy_transient['nextAttemptAtMs'] == 5
