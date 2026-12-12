"""A pending invite redemption must degrade startup, not abort it.

Red-first for brief-degraded-start (2026-11-03): when the resume of a pending
redemption cannot reach the invite authority, the daemon must still come up
serving, record the exact reason for doctor/status, and finish the redemption
later on a bounded-backoff retry without a restart. Every other membership
resume failure stays fatal.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

from mobe.core.app.composition.tailnet.startup import migrate_for_app
import pytest

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from tests.daemon.forwarding.membership.hardening.support import (
    LOCAL_DEVICE,
    OWNER,
    LegacyHome,
    _Supervisor,
    legacy_row,
)

LISTEN = ('unixsock-stream//tmp/hr-degraded-redemption.sock',)


class _QuietRuntime:
    def on_timer(self, _observed_at_ms: int | None = None) -> None:
        return None

    def stop(self) -> None:
        return None

INVITE = {'version': 2, 'tailnetId': 'space', 'inviteId': 'i1', 'owner': OWNER,
          'authority': {'owner': OWNER, 'deviceId': 'hq', 'masterPublic': 'm',
                        'serverPublic': 's', 'address': 'addr-hq', 'controlPort': 7448},
          'token': 'secret', 'expiresAtMs': 9999999999999}


def degraded_events(node: LegacyHome, name: str) -> list[dict[str, Any]]:
    return [fields for level, event, fields in node.events if event == name]


def seed_pending_redemption(node: LegacyHome, space: str, invite: dict) -> None:
    from mobe.core.edge.services.tailnet import receipt_path
    from mobe.kernel import atomic_json_write
    receipt = {'state': 'pending',
               'params': {'tailnetId': space, 'authority': invite['authority']},
               'redemption': {'operationId': 'redeem-' + invite['inviteId'], 'invite': invite},
               'diagnostics': {'source': 'invite-v2'}}
    atomic_json_write(receipt_path(node.home, space), receipt)


def seed_pending_import(node: LegacyHome, space: str) -> None:
    from mobe.core.edge.services.tailnet import receipt_path
    from mobe.kernel import atomic_json_write
    receipt = {'state': 'pending',
               'params': {'operationId': 'migration-x', 'tailnetId': space,
                          'authority': INVITE['authority'],
                          'migration': {'source': 'directory-0.5.5', 'sourceDigest': 'd', 'completed': True},
                          'members': []}}
    atomic_json_write(receipt_path(node.home, space), receipt)


def force_retry_due(node: LegacyHome) -> None:
    from mobe.core.edge.services.tailnet import degraded_redemption_path, read_degraded_redemption
    from mobe.kernel import atomic_json_write
    record = read_degraded_redemption(node.home)
    assert record is not None
    record['nextAttemptAtMs'] = 0
    atomic_json_write(degraded_redemption_path(node.home), record)


class _RetryApp:
    def __init__(self, node: LegacyHome):
        from mobe.core.app.composition.tailnet import build_tailnet_service

        self.mobe_home = node.home
        self._forwarding_supervisor = _Supervisor(node.sidecar)
        self.logs: list[tuple[str, str, str, dict[str, Any]]] = []
        self._tailnet_service = build_tailnet_service(self)

    def _log(self, level: str, domain: str, event: str, **fields: Any) -> None:
        self.logs.append((level, domain, event, fields))

    def retry(
        self,
        *,
        deadline: float | None = None,
        now_ms: int | None = None,
    ) -> bool:
        from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin

        return _ForwardingOpsMixin._retry_degraded_redemption_throttled(
            self,
            deadline=deadline,
            now_ms=now_ms,
        )

    def projection(self) -> dict[str, Any] | None:
        from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
        return _ForwardingOpsMixin._membership_redemption_projection(self)

    def named(self, event: str) -> list[dict[str, Any]]:
        return [fields for _level, _domain, name, fields in self.logs if name == event]


@pytest.fixture
def node(tmp_path):
    home = LegacyHome(tmp_path)
    yield home
    home.close()


def test_pending_redemption_resume_failure_does_not_abort_start(node):
    from mobe.core.edge.services.tailnet import read_degraded_redemption, receipt_path
    from mobe.core.app.composition.tailnet.startup import start_before_transport
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    seed_pending_redemption(node, 'space', INVITE)
    app = node.app()
    start_before_transport(app, listen=LISTEN, connect=())
    assert node.supervisor_starts == 1
    record = read_degraded_redemption(node.home)
    assert record is not None
    assert record['tailnetId'] == 'space'
    assert record['code'] == 'AUTHORITY_UNREACHABLE'
    assert record['error'] == 'Fake membership operation refused.'
    assert record['attempts'] == 1
    receipt = json.loads(receipt_path(node.home, 'space').read_text())
    assert receipt['state'] == 'pending'
    assert receipt['lastError']['code'] == 'AUTHORITY_UNREACHABLE'
    degraded = degraded_events(node, 'membership.redemption.degraded')
    assert degraded and degraded[0]['code'] == 'AUTHORITY_UNREACHABLE'
    assert degraded[0]['tailnetId'] == 'space'


def test_repeat_start_keeps_serving_and_counts_attempts(node):
    from mobe.core.edge.services.tailnet import read_degraded_redemption
    from mobe.core.app.composition.tailnet.startup import start_before_transport
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    seed_pending_redemption(node, 'space', INVITE)
    start_before_transport(node.app(), listen=LISTEN, connect=())
    start_before_transport(node.app(), listen=LISTEN, connect=())
    assert node.supervisor_starts == 2
    assert read_degraded_redemption(node.home)['attempts'] == 2


def test_non_redemption_resume_failure_stays_fatal(node):
    from mobe.core.app.composition.tailnet.startup import migrate_for_app
    space = node.seed_org('group-one', [legacy_row(OWNER, LOCAL_DEVICE)])
    node.sidecar.seed(space)
    node.sidecar.failures['membership-init'] = 'MEMBER_CONFLICT'
    seed_pending_import(node, space)
    with pytest.raises(ForwardingSidecarError) as caught:
        migrate_for_app(node.app())
    assert caught.value.code == 'MEMBER_CONFLICT'
    from mobe.core.edge.services.tailnet import read_degraded_redemption
    assert read_degraded_redemption(node.home) is None


def test_retry_completes_redemption_once_authority_is_reachable(node):
    from mobe.core.app.composition.tailnet.startup import migrate_for_app
    from mobe.core.edge.services.tailnet import read_degraded_redemption, receipt_path
    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    invite = created['invite']
    node.sidecar = node.sidecar.for_device('joining@example', 'joining-device')
    seed_pending_redemption(node, 'space', invite)
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    assert read_degraded_redemption(node.home) is not None
    del node.sidecar.failures['invite-redeem']
    force_retry_due(node)
    app = _RetryApp(node)
    app.retry()
    receipt = json.loads(receipt_path(node.home, 'space').read_text())
    assert receipt['state'] == 'complete'
    assert read_degraded_redemption(node.home) is None
    completed = app.named('membership.redemption.completed')
    assert completed and completed[0]['tailnetId'] == 'space'


def test_retry_holds_the_bounded_backoff_window(node):
    from mobe.core.app.composition.tailnet.startup import migrate_for_app
    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    seed_pending_redemption(node, 'space', created['invite'])
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    before = len(node.sidecar.calls)
    _RetryApp(node).retry()
    assert len(node.sidecar.calls) == before
    force_retry_due(node)
    del node.sidecar.failures['invite-redeem']
    _RetryApp(node).retry()
    assert len(node.sidecar.calls) > before


def test_retry_backoff_is_bounded_and_growing():
    from mobe.core.edge.services.tailnet import redemption_retry_delay_ms
    assert redemption_retry_delay_ms(1) == 30_000
    assert redemption_retry_delay_ms(2) == 60_000
    assert redemption_retry_delay_ms(10) == 600_000
    assert redemption_retry_delay_ms(1000) == 600_000
    delays = [redemption_retry_delay_ms(n) for n in range(1, 12)]
    assert delays == sorted(delays)


def test_retry_failure_records_next_attempt_and_exact_reason(node):
    from mobe.core.app.composition.tailnet.startup import migrate_for_app
    from mobe.core.edge.services.tailnet import read_degraded_redemption
    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    seed_pending_redemption(node, 'space', created['invite'])
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    force_retry_due(node)
    app = _RetryApp(node)
    app.retry()
    record = read_degraded_redemption(node.home)
    assert record['attempts'] == 2
    assert record['code'] == 'AUTHORITY_UNREACHABLE'
    assert record['nextAttemptAtMs'] > 0
    failed = app.named('membership.redemption.retry-failed')
    assert failed and failed[0]['code'] == 'AUTHORITY_UNREACHABLE'


def test_unexpected_retry_error_still_arms_the_backoff(node, monkeypatch):
    from mobe.core.edge.services import tailnet
    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    seed_pending_redemption(node, 'space', created['invite'])
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    force_retry_due(node)

    def explode(*args, **kwargs):
        raise RuntimeError('sidecar transport torn down mid-request')

    from mobe.core.edge.services.tailnet.lifecycle import join as tailnet_join

    monkeypatch.setattr(tailnet_join, 'initialize_once', explode)
    app = _RetryApp(node)
    app.retry()
    record = tailnet.read_degraded_redemption(node.home)
    assert record['attempts'] == 2
    assert record['code'] == 'RuntimeError'
    assert record['nextAttemptAtMs'] > node.sidecar.now_ms
    app.retry()
    assert tailnet.read_degraded_redemption(node.home)['attempts'] == 2


def test_ps_projection_carries_the_degraded_redemption(node):
    from mobe.core.edge.services.tailnet import record_degraded_redemption
    app = _RetryApp(node)
    assert app.projection() is None
    record_degraded_redemption(node.home, tailnet_id='space', invite_id='i1',
                               code='AUTHORITY_UNREACHABLE',
                               error='Tailnet membership command failed.')
    projection = app.projection()
    assert projection is not None
    assert projection['tailnetId'] == 'space'
    assert projection['code'] == 'AUTHORITY_UNREACHABLE'
    assert projection['error'] == 'Tailnet membership command failed.'


def test_degraded_record_lives_outside_the_receipt_glob(node):
    from mobe.core.edge.services.tailnet import degraded_redemption_path, read_receipts, receipt_path, record_degraded_redemption
    record = record_degraded_redemption(node.home, tailnet_id='space', invite_id=None,
                                        code='AUTHORITY_UNREACHABLE', error='x')
    assert record['tailnetId'] == 'space'
    assert degraded_redemption_path(node.home).parent != receipt_path(node.home, 'space').parent
    assert 'space' not in read_receipts(node.home)


def test_ps_daemon_block_carries_the_degraded_redemption() -> None:
    from mobe.core.edge.services.tailnet import record_degraded_redemption
    from tests.daemon.application.reconcile.test_daemon_reconcile_resilience import (
        _app, _ipc_ps, _wire,
    )
    from tests.support.runtime._tmp import mobe_test_tmp_root

    root = Path(tempfile.mkdtemp(prefix="mobe-dr-", dir=mobe_test_tmp_root()))
    app = _app(root)
    _wire(app, root)
    record_degraded_redemption(app.mobe_home, tailnet_id='space-1', invite_id='i1',
                               code='AUTHORITY_UNREACHABLE',
                               error='Tailnet membership command failed.')
    app._runtime = _QuietRuntime()
    app._start_server()
    dispatcher = threading.Thread(target=app._serve, daemon=True)
    dispatcher.start()
    try:
        response = _ipc_ps(app.socket_path)
        degraded = response["result"]["daemon"]["degradedRedemption"]
        assert degraded["tailnetId"] == "space-1"
        assert degraded["code"] == "AUTHORITY_UNREACHABLE"
    finally:
        app.stop_event.set()
        if app._server is not None:
            app._server.close()
        dispatcher.join(timeout=2.0)
        app._close()
        app.agents.close()
        shutil.rmtree(root, ignore_errors=True)


class _BrokenSupervisor:
    """A sidecar owner whose RPC fails with a plain (non-sidecar) exception."""

    def __init__(self) -> None:
        self.calls = 0

    def membership_request(self, op: str, params: dict) -> dict:
        self.calls += 1
        raise RuntimeError('decode failed')


def test_unexpected_retry_failure_rearms_the_bounded_backoff(node):
    from mobe.core.app.composition.tailnet.startup import migrate_for_app
    from mobe.core.edge.services.tailnet import read_degraded_redemption
    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    seed_pending_redemption(node, 'space', created['invite'])
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    force_retry_due(node)
    broken = _BrokenSupervisor()
    app = _RetryApp(node)
    app._forwarding_supervisor = broken
    app.retry()
    record = read_degraded_redemption(node.home)
    assert record['attempts'] == 2
    assert record['code'] == 'RuntimeError'
    assert record['error'] == 'decode failed'
    assert record['nextAttemptAtMs'] > 0
    failed = app.named('membership.redemption.retry-failed')
    assert failed and failed[0]['errorType'] == 'RuntimeError'
    assert failed[0]['attempts'] == 2
    assert failed[0]['nextRetryAtMs'] == record['nextAttemptAtMs']
    app.retry()
    assert broken.calls == 1
    assert read_degraded_redemption(node.home)['attempts'] == 2


def test_retry_stops_once_the_invite_is_permanently_refused(node):
    from mobe.core.app.composition.tailnet.startup import migrate_for_app
    from mobe.core.edge.services.tailnet import read_degraded_redemption, receipt_path
    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    seed_pending_redemption(node, 'space', created['invite'])
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    force_retry_due(node)
    node.sidecar.failures['invite-redeem'] = 'INVITE_EXPIRED'
    app = _RetryApp(node)
    app.retry()
    record = read_degraded_redemption(node.home)
    assert (record['code'], record['attempts']) == ('INVITE_EXPIRED', 2)
    assert record['retryable'] is False and record['nextAttemptAtMs'] is None
    assert app.named('membership.redemption.retry-failed')[0]['retryable'] is False
    redeems = sum(1 for call in node.sidecar.calls if call[0] == 'invite-redeem')
    del node.sidecar.failures['invite-redeem']
    app.retry()
    migrate_for_app(node.app())
    assert sum(1 for call in node.sidecar.calls if call[0] == 'invite-redeem') == redeems
    assert read_degraded_redemption(node.home) == record
    assert json.loads(receipt_path(node.home, 'space').read_text())['lastError']['code'] == 'INVITE_EXPIRED'
    held = degraded_events(node, 'membership.redemption.degraded')[-1]
    assert (held['code'], held['retryable'], held['replayed']) == ('INVITE_EXPIRED', False, False)


class _TimedSupervisor:
    def __init__(self, sidecar: Any) -> None:
        self._sidecar = sidecar
        self.timeouts: list[tuple[str, float | None]] = []

    def membership_request(
        self, op: str, params: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        self.timeouts.append((op, timeout))
        return self._sidecar.membership_request(op, params)


def test_forwarding_retry_uses_per_home_tailnet_service_and_forwards_deadline(node):
    from mobe.core.edge.services.tailnet import read_degraded_redemption, receipt_path
    from mobe.kernel import MEMBERSHIP_BUDGETS

    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    node.sidecar = node.sidecar.for_device('joining@example', 'joining-device')
    seed_pending_redemption(node, 'space', created['invite'])
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())

    timed = _TimedSupervisor(node.sidecar)
    app = _RetryApp(node)
    app._forwarding_supervisor = timed
    service_calls: list[tuple[float | None, int | None]] = []
    original_retry = app._tailnet_service.retry_degraded_redemption

    def spy_retry(*, deadline=None, now_ms=None, log=None):
        service_calls.append((deadline, now_ms))
        return original_retry(deadline=deadline, now_ms=now_ms, log=log)

    app._tailnet_service.retry_degraded_redemption = spy_retry

    assert app.retry(now_ms=1) is False
    assert timed.timeouts == []
    assert service_calls == [(MEMBERSHIP_BUDGETS['invite-redeem'].seconds, 1)]

    force_retry_due(node)
    assert app.retry() is False
    assert timed.timeouts == [('invite-redeem', MEMBERSHIP_BUDGETS['invite-redeem'].seconds)]
    failed = app.named('membership.redemption.retry-failed')
    assert failed and failed[0]['code'] == 'AUTHORITY_UNREACHABLE'

    force_retry_due(node)
    assert app.retry(deadline=999.0) is False
    assert timed.timeouts[-1] == ('invite-redeem', MEMBERSHIP_BUDGETS['invite-redeem'].seconds)

    del node.sidecar.failures['invite-redeem']
    force_retry_due(node)
    assert app.retry(deadline=12.0) is True
    assert timed.timeouts[-1] == ('invite-redeem', 12.0)
    assert json.loads(receipt_path(node.home, 'space').read_text())['state'] == 'complete'
    assert read_degraded_redemption(node.home) is None
    completed = app.named('membership.redemption.completed')
    assert completed and completed[0]['tailnetId'] == 'space'
    assert len(service_calls) == 4


def test_forwarding_retry_preserves_late_bound_logger_and_lazy_service(node):
    from types import SimpleNamespace
    from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
    from mobe.core.edge.services.tailnet import read_degraded_redemption

    assert _ForwardingOpsMixin._retry_degraded_redemption_throttled(SimpleNamespace(mobe_home=None)) is False

    node.sidecar.seed('space')
    created = node.sidecar.membership_request('invite-create', {
        'operationId': 'create-1', 'tailnetId': 'space', 'spaceId': 'space',
        'expiresAtMs': node.sidecar.now_ms + 60000})
    node.sidecar = node.sidecar.for_device('joining@example', 'joining-device')
    seed_pending_redemption(node, 'space', created['invite'])
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    force_retry_due(node)
    del node.sidecar.failures['invite-redeem']

    late_logs: list[tuple[str, str, str, dict[str, Any]]] = []
    app = _RetryApp(node)
    app._log = lambda level, domain, event, **fields: late_logs.append((level, domain, event, fields))
    assert app.retry() is True
    assert app.logs == []
    assert any(event == 'membership.redemption.completed' for _, _, event, _ in late_logs)
    assert read_degraded_redemption(node.home) is None

    seed_pending_redemption(node, 'space-lazy', created['invite'] | {'tailnetId': 'space-lazy', 'inviteId': 'i2'})
    node.sidecar.failures['invite-redeem'] = 'AUTHORITY_UNREACHABLE'
    migrate_for_app(node.app())
    force_retry_due(node)
    lazy_logs: list[tuple[str, str, str, dict[str, Any]]] = []
    lazy_app = SimpleNamespace(
        mobe_home=node.home,
        _forwarding_supervisor=_Supervisor(node.sidecar),
        _log=lambda level, domain, event, **fields: lazy_logs.append((level, domain, event, fields)),
    )
    assert _ForwardingOpsMixin._retry_degraded_redemption_throttled(lazy_app) is False
    assert getattr(lazy_app, '_tailnet_service', None) is not None
    assert any(event == 'membership.redemption.retry-failed' for _, _, event, _ in lazy_logs)
