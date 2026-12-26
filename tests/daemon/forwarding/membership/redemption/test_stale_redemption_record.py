"""The single degraded-redemption record across tailnets, stale and retryable.

Review follow-up for 0.5.5.3.4 (#2319 x #2484): a stale (``retryable: false``)
record must never clobber another tailnet's record, restarts must converge on
the same record whatever the receipt glob order, a redemption completed at
startup clears its tailnet's record, a stale record costs the reconcile tick
no disk read, and an upgraded stale receipt keeps its stage-tagged text.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.app.composition.tailnet.startup import build_tailnet_service, migrate_for_app
from mobe.core.edge.services import tailnet
from mobe.core.edge.services.tailnet import EXPIRED_REDEMPTION_TEXT, degraded_redemption_path
from mobe.core.edge.services.tailnet.lifecycle import join as tailnet_join
from mobe.core.edge.services.tailnet import durable_json_write
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError


def seed(home, tailnet_id, *, stale_code=None):
    invite = {'tailnetId': tailnet_id, 'inviteId': 'invite-' + tailnet_id, 'authority': {}}
    receipt = {'state': 'pending',
               'params': {'tailnetId': tailnet_id, 'authority': {}},
               'redemption': {'operationId': 'redeem-' + invite['inviteId'], 'invite': invite},
               'diagnostics': {'source': 'invite-v2'}}
    if stale_code is not None:
        receipt['lastError'] = {'code': stale_code, 'at': '2026-11-01T00:00:00+00:00'}
    durable_json_write(tailnet.receipt_path(home, tailnet_id), receipt)


class Authority:
    def __init__(self):
        self.reachable: set[str] = set()
        self.calls: list[str] = []

    def __call__(self, op, params):
        if op == 'membership-status':
            return {'tailnets': []}
        assert op == 'invite-redeem'
        tailnet_id = params['invite']['tailnetId']
        self.calls.append(tailnet_id)
        if tailnet_id not in self.reachable:
            raise ForwardingSidecarError('Tailnet membership command failed.', code='AUTHORITY_UNREACHABLE')
        return {}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr('mobe.core.edge.services.tailnet.DeviceKeyReader.read_device_identity', lambda self: object())
    return tmp_path


def ordered_receipts(home, monkeypatch, order):
    paths = [tailnet.receipt_path(home, key) for key in order]
    glob = Path.glob

    def ordered_glob(directory, pattern, **kwargs):
        found = glob(directory, pattern, **kwargs)
        if directory != paths[0].parent or pattern != '*.json':
            return found
        return iter(sorted(found, key=paths.index))

    monkeypatch.setattr(Path, 'glob', ordered_glob)


def app_for(home, authority):
    app = SimpleNamespace(mobe_home=home, _forwarding_supervisor=SimpleNamespace(membership_request=authority))
    app._tailnet_service = build_tailnet_service(app)
    return app


def due(home):
    record = tailnet.read_degraded_redemption(home)
    record['nextAttemptAtMs'] = 0
    durable_json_write(degraded_redemption_path(home), record)


@pytest.mark.parametrize('order', [('stale', 'live'), ('live', 'stale')])
def test_stale_record_never_clobbers_a_retryable_one(home, monkeypatch, order):
    ordered_receipts(home, monkeypatch, order)
    authority = Authority()
    app = app_for(home, authority)
    seed(home, 'stale', stale_code='INVITE_EXPIRED')
    migrate_for_app(app, plans=[])
    stale_record = tailnet.read_degraded_redemption(home)
    assert (stale_record['tailnetId'], stale_record['retryable']) == ('stale', False)
    seed(home, 'live')
    assert tuple(tailnet.read_receipts(home)) == order
    for attempt in (1, 2, 3):
        migrate_for_app(app, plans=[])
        record = tailnet.read_degraded_redemption(home)
        assert (record['tailnetId'], record['code'], record['retryable']) == ('live', 'AUTHORITY_UNREACHABLE', True)
        assert record['attempts'] == attempt
    assert authority.calls == ['live', 'live', 'live']
    authority.reachable.add('live')
    due(home)
    _ForwardingOpsMixin._retry_degraded_redemption_throttled(app)
    record = tailnet.read_degraded_redemption(home)
    assert (record['tailnetId'], record['code'], record['retryable']) == ('stale', 'INVITE_EXPIRED', False)
    assert record['attempts'] == 1
    assert authority.calls == ['live'] * 4


@pytest.mark.parametrize('order', [('a', 'b'), ('b', 'a')])
def test_restarts_converge_on_one_stale_record_whatever_the_glob_order(home, monkeypatch, order):
    ordered_receipts(home, monkeypatch, order)
    authority = Authority()
    seed(home, 'a', stale_code='INVITE_EXPIRED')
    seed(home, 'b', stale_code='INVITE_CONSUMED')
    assert tuple(tailnet.read_receipts(home)) == order
    app = app_for(home, authority)
    migrate_for_app(app, plans=[])
    first = tailnet.read_degraded_redemption(home)
    assert (first['tailnetId'], first['attempts']) == ('a', 1)
    for _ in range(3):
        migrate_for_app(app, plans=[])
        assert tailnet.read_degraded_redemption(home) == first
    assert authority.calls == []


def test_startup_completion_clears_its_tailnets_record(home):
    authority = Authority()
    app = app_for(home, authority)
    seed(home, 'space')
    migrate_for_app(app, plans=[])
    assert tailnet.read_degraded_redemption(home)['tailnetId'] == 'space'
    authority.reachable.add('space')
    migrate_for_app(app, plans=[])
    assert tailnet.read_degraded_redemption(home) is None
    assert tailnet.read_receipts(home)['space']['state'] == 'complete'


def test_stale_record_costs_the_tick_no_disk_read(home, monkeypatch):
    seed(home, 'space', stale_code='INVITE_EXPIRED')
    app = app_for(home, Authority())
    migrate_for_app(app, plans=[])
    assert tailnet.read_degraded_redemption(home)['retryable'] is False
    reads = []
    monkeypatch.setattr(tailnet_join, 'read_receipt', lambda home, tailnet_id: reads.append(tailnet_id) or None)
    monkeypatch.setattr(tailnet_join, 'read_receipts', lambda home: reads.append(home) or {})
    for _ in range(100):
        _ForwardingOpsMixin._retry_degraded_redemption_throttled(app)
    assert reads == []


@pytest.mark.parametrize('code', ['INVITE_EXPIRED', 'INVITE_CONSUMED'])
def test_upgraded_stale_receipt_keeps_the_stage_tagged_reason(home, code):
    seed(home, 'space', stale_code=code)
    migrate_for_app(app_for(home, Authority()), plans=[])
    record = tailnet.read_degraded_redemption(home)
    assert record['code'] == code and 'stage=invite-redemption' in record['error']
    assert code in record['error'] or record['error'] == EXPIRED_REDEMPTION_TEXT
    if code == 'INVITE_EXPIRED':
        assert record['error'] == EXPIRED_REDEMPTION_TEXT


@pytest.mark.parametrize("code", ["MEMBER_CONFLICT", "INVITE_WITHDRAWN", "OPERATION_CONFLICT"])
def test_old_rejected_join_stops_replaying_without_claiming_success(home, code):
    seed(home, "space", stale_code=code)
    durable_json_write(degraded_redemption_path(home), {
        "tailnetId": "space", "inviteId": "invite-space", "code": code,
        "attempts": 2, "retryable": True, "nextAttemptAtMs": 0,
    })
    authority = Authority()
    app = app_for(home, authority)
    for _ in range(2):
        migrate_for_app(app, plans=[])
        app._tailnet_service.retry_degraded_redemption(now_ms=10**15)
    assert authority.calls == []
    record = tailnet.read_degraded_redemption(home)
    assert record["code"] == code
    assert record["retryable"] is False and record["nextAttemptAtMs"] is None
    assert tailnet.read_receipts(home)["space"]["state"] == "pending"
