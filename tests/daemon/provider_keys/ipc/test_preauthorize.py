"""preauthorize: every ipc caller reaches the service, Agent sessions included; no other origin does."""
from __future__ import annotations

import pytest

from mobe.core.edge.adapters.provider.provider_key_management import api
from mobe.core.edge.adapters.provider.provider_key_management.ipc import preauthorize
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors

from tests.daemon.ipc.owner_topology.support import MANAGED_PEER, OPERATOR_SHELL, place_peer

from .conftest import KEY_ID, SECRET

VALID = {
    api.USER_PROVIDER_LOGIN: {"provider": "anthropic", "kind": "api-key", "secret": SECRET},
    api.USER_PROVIDER_LIST: {},
    api.USER_PROVIDER_LOGOUT: {"provider": "sample", "keyId": KEY_ID},
}
METHODS = sorted(VALID)


def _refused(app, method, params, origin):
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin=origin)
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert SECRET not in str(caught.value)
    return caught.value


@pytest.fixture
def operator_app(app, monkeypatch):
    return place_peer(app, monkeypatch, OPERATOR_SHELL)


@pytest.mark.parametrize("method", METHODS)
def test_operator_over_ipc_reaches_the_service(operator_app, service, method):
    app = operator_app
    METHOD_REGISTRY.invoke(app, method, dict(VALID[method]), trusted_message_origin="ipc")
    assert len(service.calls) == 1


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("origin", [None, "daemon", "worker", "IPC", "http", ""])
def test_any_origin_other_than_ipc_is_refused(app, service, method, origin):
    _refused(app, method, dict(VALID[method]), origin)
    assert service.calls == []


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("key", ["actor", "sessionRef", "onBehalfOf"])
def test_identity_params_answer_the_closed_schema_not_admission(app, service, method, key):
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, {**VALID[method], key: "agent:alice:node:worker"}, trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert SECRET not in str(caught.value) and service.calls == []


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("peer", [MANAGED_PEER, None])
def test_an_agent_session_reaches_the_service(operator_app, service, method, peer):
    operator_app._ipc_peer.pid = peer
    METHOD_REGISTRY.invoke(operator_app, method, dict(VALID[method]), trusted_message_origin="ipc")
    assert len(service.calls) == 1


def test_preauthorize_reads_only_the_origin():
    preauthorize(api.USER_PROVIDER_LIST, None, {"actor": "agent:a"}, trusted_message_origin="ipc")
    with pytest.raises(DaemonRequestError) as caught:
        preauthorize(api.USER_PROVIDER_LIST, None, {}, trusted_message_origin="worker")
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED


@pytest.mark.parametrize("method", METHODS)
def test_handler_reruns_preauthorize(app, service, method):
    binding = METHOD_REGISTRY.get(method)
    with pytest.raises(DaemonRequestError) as caught:
        binding.handler(app, dict(VALID[method]), trusted_message_origin="worker")
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert service.calls == []


@pytest.mark.parametrize("method", METHODS)
def test_router_refuses_worker_origin(app, service, method):
    with pytest.raises(DaemonRequestError) as caught:
        app.handle(method, dict(VALID[method]), _trusted_message_origin="worker")
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert service.calls == []
