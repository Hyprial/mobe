"""Model account reads must carry the caller's service policy across both session paths."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.app.composition import build_provider_accounts
from mobe.core.edge.adapters.provider.magpie import admin, service
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import DaemonRequestError, ipc_errors

READS = (
    ("list", {"provider": "example"}),
    ("catalog", {"includeDirectory": True}),
    ("models", {"harness": "codex"}),
)


def invoke(accounts, method, params, origin="ipc"):
    return METHOD_REGISTRY.invoke(
        SimpleNamespace(provider_accounts=accounts),
        "user.provider." + method,
        params,
        trusted_message_origin=origin,
    )


def forbidden(*_args, **_kwargs):
    pytest.fail("unexpected service, credential or account operation")


@pytest.mark.parametrize(("method", "params"), READS)
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (b"the magpie service isn't installed", ("daemon", "install", "--no-web")),
        (b"the magpie service is not running", ("daemon", "start")),
    ],
)
def test_offline_reads_never_take_service_lock_or_issue_commands(
    tmp_path, monkeypatch, method, params, status, expected,
):
    accounts = build_provider_accounts(tmp_path)
    calls = []

    def command(*args):
        calls.append(args)
        if args == ("daemon", "status"):
            return status
        raise ModelProviderError("service_unavailable")

    monkeypatch.setattr(service, "_online", lambda: None)
    monkeypatch.setattr(service, "command", command)
    monkeypatch.setattr(admin, "command", forbidden)
    with monkeypatch.context() as guard:
        guard.setattr(service, "locked", forbidden)
        with pytest.raises(DaemonRequestError) as refused:
            invoke(accounts, method, {**params, "connectOnly": True})
    assert (refused.value.code, refused.value.data) == (
        ipc_errors.SERVICE_UNAVAILABLE, {"reason": "gateway-offline"},
    )
    assert calls == []
    with pytest.raises(DaemonRequestError) as failed:
        invoke(accounts, method, params)
    assert failed.value.data == {"reason": "service-unavailable"}
    assert calls == [("daemon", "status"), expected]


@pytest.mark.parametrize(("method", "params"), READS)
def test_connection_loss_does_not_fall_back_to_starting(
    tmp_path, monkeypatch, method, params,
):
    gateway = SimpleNamespace(url="http://127.0.0.1:1", pid=17)
    probes = []

    def online():
        probes.append(True)
        return gateway, ()

    def disconnected(*, require_receipt):
        assert require_receipt
        raise ModelProviderError("gateway_offline")

    monkeypatch.setattr(service, "_online", online)
    monkeypatch.setattr(service, "command", forbidden)
    monkeypatch.setattr(admin, "discover", disconnected)
    monkeypatch.setattr(admin, "command", forbidden)
    with pytest.raises(DaemonRequestError) as refused:
        invoke(build_provider_accounts(tmp_path), method, {**params, "connectOnly": True})
    assert refused.value.data == {"reason": "gateway-offline"}
    assert probes == [True]
    assert not list(tmp_path.rglob("admin.json"))


def test_an_explicit_start_in_flight_does_not_grant_permission_to_another_read(
    tmp_path, monkeypatch,
):
    accounts = build_provider_accounts(tmp_path)
    starting, release = Event(), Event()
    calls = []

    def command(*args):
        calls.append(args)
        if args == ("daemon", "status"):
            return b"the magpie service is not running"
        starting.set()
        if not release.wait(6):
            pytest.fail("the automatic read waited on the service lock")
        raise ModelProviderError("service_unavailable")

    monkeypatch.setattr(service, "_online", lambda: None)
    monkeypatch.setattr(service, "command", command)
    monkeypatch.setattr(admin, "command", forbidden)
    with ThreadPoolExecutor(max_workers=1) as pool:
        permitted = pool.submit(invoke, accounts, "list", {})
        try:
            assert starting.wait(4)
            with pytest.raises(DaemonRequestError) as denied:
                invoke(accounts, "models", {"harness": "pi", "connectOnly": True})
            assert denied.value.data == {"reason": "gateway-offline"}
        finally:
            release.set()
        with pytest.raises(DaemonRequestError) as failed:
            permitted.result(timeout=5)
        assert failed.value.data == {"reason": "service-unavailable"}
    assert calls == [("daemon", "status"), ("daemon", "start")]


@pytest.mark.parametrize(("method", "params"), READS)
def test_only_literal_true_is_accepted_for_local_reads(method, params):
    received = []

    def read(*args, **kwargs):
        received.append((args, kwargs))
        return {
            "list": {"providers": []},
            "catalog": {"choices": [], "capabilities": []},
            "models": {"models": []},
        }[method]

    accounts = SimpleNamespace(list_accounts=read, catalog=read, model_choices=read)
    for invalid in [False, 1, 0, None, "true", [], {}]:
        with pytest.raises(DaemonRequestError) as bad:
            invoke(accounts, method, {**params, "connectOnly": invalid})
        assert bad.value.code == ipc_errors.INVALID_ARGUMENT
    request = {**params, "connectOnly": True}
    with pytest.raises(DaemonRequestError) as refused:
        invoke(accounts, method, request, "worker")
    assert refused.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert not received
    invoke(accounts, method, request)
    assert received == [{
        "list": (("example",), {"connect_only": True}),
        "catalog": ((), {"include_directory": True, "connect_only": True}),
        "models": (("codex",), {"connect_only": True}),
    }[method]]


def test_other_provider_methods_do_not_accept_a_service_policy():
    for name in METHOD_REGISTRY.names:
        if name.startswith("user.provider.") and name.split(".", 2)[2] not in {"list", "catalog", "models"}:
            schema = METHOD_REGISTRY.get(name).spec.params_schema
            assert "connectOnly" not in schema["properties"]
            assert schema["additionalProperties"] is False
