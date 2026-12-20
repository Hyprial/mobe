"""preauthorize: only an ipc-origin, non-agent caller from the local operator topology reaches the service."""
from __future__ import annotations

from types import SimpleNamespace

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
    assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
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
@pytest.mark.parametrize("key", ["actor", "sessionRef"])
def test_actor_or_session_param_is_refused_before_schema(app, service, method, key):
    params = {**VALID[method], key: "agent:alice:node:worker"}
    _refused(app, method, params, "ipc")
    _refused(app, method, {key: 7, "unknown": object()}, "ipc")
    assert service.calls == []


@pytest.mark.parametrize("method", METHODS)
def test_managed_peer_is_refused_and_operator_peer_is_admitted(operator_app, service, method):
    app = operator_app
    app._ipc_peer.pid = MANAGED_PEER
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, dict(VALID[method]), trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert SECRET not in str(caught.value) and service.calls == []
    app._ipc_peer.pid = OPERATOR_SHELL
    METHOD_REGISTRY.invoke(app, method, dict(VALID[method]), trusted_message_origin="ipc")
    assert len(service.calls) == 1


def test_a_stored_interactive_row_no_longer_marks_the_peer(operator_app, service):
    """S9 layer F (2026-12-09): the router no longer reads interactive session
    rows, so a row whose pid matches the peer does not refuse it."""
    app = operator_app
    session = SimpleNamespace(process_pid=OPERATOR_SHELL, process_identity=object())
    app.desired_state = SimpleNamespace(load=lambda: SimpleNamespace(interactive_sessions=[session]))
    METHOD_REGISTRY.invoke(app, api.USER_PROVIDER_LIST, {}, trusted_message_origin="ipc")
    assert [name for name, _ in service.calls] == ["list_accounts"]


def test_preauthorize_is_callable_directly_and_fails_closed_without_peer_check(tmp_path, monkeypatch):
    from .conftest import make_app

    bare = SimpleNamespace(_ipc_peer=SimpleNamespace(pid=99))
    with pytest.raises(DaemonRequestError) as caught:
        preauthorize(api.USER_PROVIDER_LIST, bare, {}, trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    with pytest.raises(DaemonRequestError) as no_peer:
        preauthorize(api.USER_PROVIDER_LIST, make_app(tmp_path), {}, trusted_message_origin="ipc")
    assert no_peer.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    operator = place_peer(make_app(tmp_path), monkeypatch, OPERATOR_SHELL)
    preauthorize(api.USER_PROVIDER_LIST, operator, {}, trusted_message_origin="ipc")


@pytest.mark.parametrize("method", METHODS)
def test_handler_reruns_preauthorize(app, service, method):
    binding = METHOD_REGISTRY.get(method)
    with pytest.raises(DaemonRequestError) as caught:
        binding.handler(app, dict(VALID[method]), trusted_message_origin="worker")
    assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert service.calls == []


@pytest.mark.parametrize("method", METHODS)
def test_router_refuses_worker_origin(app, service, method):
    with pytest.raises(DaemonRequestError) as caught:
        app.handle(method, dict(VALID[method]), _trusted_message_origin="worker")
    assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert service.calls == []
