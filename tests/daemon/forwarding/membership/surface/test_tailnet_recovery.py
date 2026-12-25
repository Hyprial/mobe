"""Exercise existing daemon interfaces across interrupted membership operations."""

import json

import pytest

from mobe.core.app.application.messaging.orgfs_binding import TailnetDeviceOwners
from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_create
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.kernel import DaemonRequestError
from tests.daemon.org.network.test_org_network_ipc import app
from tests.support.org_keys import create_params, org_key

__all__ = ['app']


def test_org_create_retries_the_same_init_after_lost_reply(app, monkeypatch):  # noqa: F811
    sidecar = app._forwarding_supervisor
    request = sidecar.membership_request
    attempts = []

    def lose_first_init_reply(op, params, *, timeout=None):
        result = request(op, params, timeout=timeout)
        if op == 'membership-init':
            attempts.append(params)
            if len(attempts) == 1:
                raise ForwardingSidecarError(
                    'Lost reply', code='AUTHORITY_UNREACHABLE', cause='pipe-closed'
                )
        return result

    monkeypatch.setattr(sidecar, 'membership_request', lose_first_init_reply)
    with pytest.raises(DaemonRequestError) as lost:
        ipc_org_create(app, create_params(org_key("retry")))
    assert lost.value.code == 'SUBMIT_OUTCOME_UNKNOWN'
    assert str(lost.value) == (
        'The organization was saved, but creation did not finish (AUTHORITY_UNREACHABLE: Lost reply). '
        'Repeat with the same spaceId, name and parent.'
    )
    assert lost.value.data == {'commitState': 'saved'}
    assert not hasattr(lost.value, 'cause')
    path, = (app.mobe_home / 'tailnet' / 'migration').glob('*.json')
    assert json.loads(path.read_text())['state'] == 'pending'
    result = ipc_org_create(app, create_params(org_key("retry")))
    assert list(sidecar.tailnets) == [result['spaceId']]
    assert result['tailnetInitialized'] is True
    assert json.loads(path.read_text())['state'] == 'complete'
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert attempts[0]['operationId'] == 'create-' + result['spaceId']


def test_failed_roster_read_does_not_cache_a_successful_empty_result():
    reads = []

    def status():
        reads.append(1)
        if len(reads) == 1:
            raise RuntimeError('sidecar restarting')
        return {'tailnets': []}

    now = 0.0
    owners = TailnetDeviceOwners(status, clock=lambda: now)
    assert owners('node-a') is None
    assert owners('node-a') is None
    assert len(reads) == 1
    now = 1.0
    assert owners('node-a') is None
    assert owners('node-a') is None
    assert len(reads) == 2
