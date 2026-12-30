"""Owner methods admit every local IPC caller and refuse every other origin (#1637).

Each family is called through the real application dispatch, so an
undeclared refusal code would surface as ``DAEMON_ERROR`` here.  An Agent
session (a peer the daemon manages, with or without the identity it carries)
passes admission like the operator's shell.  The bare application has no
domain services, so an admitted call fails later in its schema or handler,
which is not an admission refusal.  Device approval, pairing, delivery retry
and the owner profile are covered with real domain state in
``cells/user/devices/test_operator_topology.py``, ``test_member_delivery.py``
and ``cells/user/test_profile.py``.
"""

from __future__ import annotations

import os

import pytest

from mobe.core.edge.api.request_catalog.mobile import LEGACY_MOBILE_STREAM_WHITELIST, LEGACY_MOBILE_WHITELIST
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, WORKER_CHANNEL_METHODS

from .support import (
    AGENT_IDENTITY, LOCAL_OPERATOR_REQUIRED, MANAGED_PEER, OPERATOR_SHELL, REMOTE_ORIGINS,
    bare_application, place_peer,
)

ADMISSION_CODES = {LOCAL_OPERATOR_REQUIRED, "CALLER_NOT_AUTHORIZED"}

INTERNAL_TOO = (
    ("userKey.status", {}),
    ("userKey.sign", {"purpose": "org.join", "payload": {}}),
    ("agent.destroy.preview", {"name": "worker"}),
    ("agent.destroy", {"operationId": "op-unknown"}),
    ("agent.reset.preview", {"name": "worker"}),
    ("agent.reset", {"operationId": "op-unknown"}),
    ("management.adapter.remove.preview", {"name": "lark-main"}),
    ("management.adapter.remove", {"operationId": "op-unknown"}),
)
IPC_ONLY = (
    ("user.provider.list", {}),
    ("user.provider.catalog", {}),
    ("agent.model.configure", {}),
    ("agent.model.status", {}),
    ("agent.model.cancel", {}),
    ("doctor.model-catalog", {}),
    ("daemon.proxy.get", {}),
    ("daemon.proxy.set", {"expectedRevision": 0, "mode": "auto", "noProxy": []}),
    ("daemon.proxy.test", {"expectedRevision": 0}),
    ("autoupdate.configure", {"enabled": True}),
    ("autoupdate.check", {}),
    ("config.get", {}),
)
CALLS = (*INTERNAL_TOO, *IPC_ONLY)
REAL_STATE = (
    ("message.member_delivery.retry", {}),
    ("user.profile.get", {}),
    ("user.profile.set", {"displayName": "Alice", "expectedRevision": 1}),
    ("user.device.approve", {}),
    ("user.device.registerLocal", {}),
    ("user.device.status", {}),
    ("user.device.pairing.propose", {}),
    ("user.device.pairing.confirm", {}),
    ("user.device.pairing.join", {}),
    ("user.device.receiver.vote", {}),
    ("user.device.receiver.select", {}),
)


def _call(app, method, params, origin="ipc"):
    return app.handle(method, dict(params), _trusted_message_origin=origin)


@pytest.mark.parametrize("identity", [{}, AGENT_IDENTITY, {"onBehalfOf": "agent:alice:node:worker"}],
                         ids=["plain", "agent-session", "on-behalf"])
@pytest.mark.parametrize("peer", [OPERATOR_SHELL, MANAGED_PEER, os.getpid(), None],
                         ids=["operator", "managed", "daemon", "no-pid"])
@pytest.mark.parametrize(("method", "params"), CALLS)
def test_every_local_ipc_caller_passes_admission(tmp_path, monkeypatch, peer, method, params, identity):
    app = place_peer(bare_application(tmp_path), monkeypatch, peer)
    try:
        _call(app, method, {**params, **identity})
    except DaemonRequestError as error:
        assert error.code not in ADMISSION_CODES, (method, error.code, str(error))
    except Exception:
        pass


@pytest.mark.parametrize("origin", REMOTE_ORIGINS)
@pytest.mark.parametrize(("method", "params"), (*CALLS, *REAL_STATE))
def test_every_other_origin_is_refused(tmp_path, monkeypatch, method, params, origin):
    app = place_peer(bare_application(tmp_path), monkeypatch, OPERATOR_SHELL)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, method, params, origin)
    assert refused.value.code == LOCAL_OPERATOR_REQUIRED


@pytest.mark.parametrize(("method", "params"), (*IPC_ONLY, *REAL_STATE))
def test_a_call_without_an_origin_is_refused(tmp_path, monkeypatch, method, params):
    app = place_peer(bare_application(tmp_path), monkeypatch, OPERATOR_SHELL)
    with pytest.raises(DaemonRequestError) as refused:
        _call(app, method, params, None)
    assert refused.value.code == LOCAL_OPERATOR_REQUIRED


@pytest.mark.parametrize("method", sorted({method for method, _ in (*CALLS, *REAL_STATE)}))
def test_phone_and_worker_relays_never_list_an_owner_method(method):
    assert METHOD_REGISTRY.get(method) is not None
    assert method not in LEGACY_MOBILE_WHITELIST and method not in LEGACY_MOBILE_STREAM_WHITELIST
    assert method not in WORKER_CHANNEL_METHODS
