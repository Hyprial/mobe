"""Tests for daemon.proxy.test request catalog, schemas, examples, and adapter."""

from __future__ import annotations

import ipaddress
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.configuration.daemon_proxy import (
    ProxyUnavailableError,
    RevisionConflict,
    StoreUnavailable,
)
from mobe.core.app.configuration.daemon_proxy.requests import DaemonProxyRequests
from mobe.core.edge.api.request_catalog.daemon_proxy.examples import (
    EXAMPLES as DAEMON_PROXY_EXAMPLES,
)
from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY, daemon_openapi
from mobe.kernel import (
    DaemonRequestError,
    HttpBinding,
    IdentityBinding,
    IdempotencySpec,
    ipc_errors,
    validate_method_example_sets,
    validate_method_specs,
)

_SYNTHETIC_IPV4 = str(ipaddress.IPv4Address((203 << 24) | (113 << 8) | 10))
_SYNTHETIC_IPV6 = str(ipaddress.IPv6Address((0x2001 << 112) | (0x0DB8 << 96) | 1))


def _leg(status: str = "ok", ms: int = 20, proxy: bool = False, **extra: Any) -> dict[str, Any]:
    return {"status": status, "elapsedMs": ms, "usedProxy": proxy, **extra}


def _res(
    route: str,
    verdict: str,
    direct: dict[str, Any],
    *,
    revision: int = 1,
    through: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "revision": revision,
        "route": route,
        "direct": direct,
        "verdict": verdict,
        **extra,
    }
    if through is not None:
        body["through"] = through
    return body


@pytest.fixture
def operator_app():
    def _make(daemon_proxy: object, *, admitted: bool = True) -> SimpleNamespace:
        calls: list[tuple[dict[str, Any], str | None]] = []

        def is_local_operator(params: dict[str, Any], origin: str | None) -> bool:
            calls.append((dict(params), origin))
            return admitted and origin == "ipc"

        return SimpleNamespace(
            daemon_proxy=daemon_proxy,
            network_isolated=False,
            _is_local_operator=is_local_operator,
            _operator_calls=calls,
        )

    return _make


@pytest.fixture
def recording_port() -> tuple[SimpleNamespace, list[int]]:
    calls: list[int] = []
    return SimpleNamespace(test=lambda *, expected_revision: calls.append(expected_revision)), calls


def test_test_spec_migration_openapi_and_examples() -> None:
    assert "daemon.proxy.test" in MIGRATED_METHODS
    binding = METHOD_REGISTRY.get("daemon.proxy.test")
    assert binding is not None and binding.preauthorize is not None

    spec = binding.spec
    validate_method_specs((spec,), metaschema=True)
    assert (spec.owner, spec.mode, spec.mutates, spec.retry, spec.confirmation) == (
        "daemon.proxy",
        "unary",
        True,
        "never",
        "none",
    )
    assert spec.audience == ("local-operator",)
    assert spec.http_exposed is True
    assert spec.http_binding == HttpBinding(IdentityBinding("none"))
    assert spec.idempotency == IdempotencySpec(mode="never", scope="daemon-proxy-test")
    assert {err.code for err in spec.errors} == {
        ipc_errors.CALLER_NOT_AUTHORIZED,
        ipc_errors.INVALID_ARGUMENT,
        ipc_errors.PROXY_REVISION_CONFLICT,
        ipc_errors.SERVICE_UNAVAILABLE,
        ipc_errors.DAEMON_ERROR,
    }

    validated = {
        item.method: item
        for item in validate_method_example_sets(METHOD_REGISTRY.specs, DAEMON_PROXY_EXAMPLES)
    }
    get_custom = next(c for c in validated["daemon.proxy.get"].cases if c.name == "custom-configured")
    test_cases = validated["daemon.proxy.test"].cases
    mock_match = next(
        c
        for c in test_cases
        if c.kind == "success" and c.params == {"expectedRevision": get_custom.result["revision"]}
    )
    assert mock_match.params == {"expectedRevision": 3}
    assert mock_match.result is not None
    assert mock_match.result["route"] == "proxy"
    assert mock_match.result["verdict"] == "working"
    assert mock_match.result["through"]["usedProxy"] is True
    assert "exitAddress" not in mock_match.result["direct"]
    assert "exitAddress" not in mock_match.result["through"]

    success_results = [c.result for c in test_cases if c.kind == "success" and c.result is not None]
    assert {"direct", "working", "same_exit", "bypassed", "failed"} <= {
        r["verdict"] for r in success_results
    }
    assert any(
        r["route"] == "proxy"
        and r["direct"]["status"] == "ok"
        and r["through"]["status"] != "ok"
        and r["verdict"] == "failed"
        for r in success_results
    )
    assert all(
        "exitAddress" not in r["direct"] and "exitAddress" not in r.get("through", {})
        for r in success_results
    )
    assert "/daemon/request/daemon.proxy.test" in daemon_openapi()["paths"]


def test_preauthorize_rejects_unauthorized_before_schema(
    operator_app, recording_port: tuple[SimpleNamespace, list[int]]
) -> None:
    port, port_calls = recording_port
    bad_params = {"url": "https://example.test", "actor": "agent:demo"}

    for origin in (None, "worker", "relay", "http"):
        app = operator_app(port, admitted=True)
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                app, "daemon.proxy.test", bad_params, trusted_message_origin=origin
            )
        assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
        assert app._operator_calls == [(bad_params, origin)]

    def broken(_params: dict[str, Any], _origin: str | None) -> bool:
        raise RuntimeError("topology probe failed")

    for app, origin in (
        (operator_app(port, admitted=False), "ipc"),
        (SimpleNamespace(daemon_proxy=port), "ipc"),
        (SimpleNamespace(daemon_proxy=port, _is_local_operator=broken), "ipc"),
        (SimpleNamespace(daemon_proxy=port, _is_local_operator=lambda _p, _o: True), None),
    ):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                app, "daemon.proxy.test", bad_params, trusted_message_origin=origin
            )
        assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert port_calls == []


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"expectedRevision": -1},
        {"expectedRevision": True},
        {"expectedRevision": 1.5},
        {"expectedRevision": "0"},
        {"expectedRevision": 9007199254740992},
        {"expectedRevision": 0, "url": "https://example.test"},
        {"expectedRevision": 0, "extra": 1},
    ],
)
def test_schema_rejects_invalid_params_without_calling_port(
    operator_app, recording_port: tuple[SimpleNamespace, list[int]], params: dict[str, Any]
) -> None:
    port, port_calls = recording_port
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            operator_app(port), "daemon.proxy.test", params, trusted_message_origin="ipc"
        )
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert port_calls == []


@pytest.mark.parametrize(
    "result",
    [
        _res("direct", "direct", _leg("ok", 0, False, exitAddress=_SYNTHETIC_IPV4, location="US"), revision=0),
        _res("direct", "direct", _leg("ok", 5000, False, exitAddress=_SYNTHETIC_IPV6), revision=9007199254740991),
        _res("direct", "failed", _leg("timeout", 5000, False), revision=1),
        _res("proxy", "failed", _leg("ok", 40, False, location="US"), revision=2, through=_leg("tls_error", 120, True)),
        _res("proxy", "bypassed", _leg("http_error", 60, False), revision=2, through=_leg("ok", 70, False, location="US")),
        _res("proxy", "working", _leg("invalid_response", 90, False), revision=2, through=_leg("ok", 150, True, location="SG")),
        _res("proxy", "same_exit", _leg("ok", 45, False, location="US"), revision=2, through=_leg("ok", 95, True, location="US")),
    ],
)
def test_valid_results_pass_through_registry_and_adapter(
    operator_app, result: dict[str, Any]
) -> None:
    seen: list[int] = []

    def stub_test(*, expected_revision: int) -> dict[str, Any]:
        seen.append(expected_revision)
        return result

    app = operator_app(DaemonProxyRequests(SimpleNamespace(test=stub_test)))
    actual = METHOD_REGISTRY.invoke(
        app, "daemon.proxy.test", {"expectedRevision": result["revision"]}, trusted_message_origin="ipc"
    )
    assert actual == result
    assert seen == [result["revision"]]


@pytest.mark.parametrize(
    "bad_result",
    [
        _res("direct", "direct", _leg(), through=_leg(proxy=True)),
        _res("proxy", "working", _leg()),
        _res("direct", "direct", _leg(proxy=True)),
        _res("direct", "failed", _leg()),
        _res("direct", "direct", _leg("network_error")),
        _res("direct", "working", _leg()),
        _res("proxy", "working", _leg(), through=_leg("timeout", 5000, True)),
        _res("proxy", "working", _leg(), through=_leg("ok", 30, False)),
        _res("proxy", "bypassed", _leg(), through=_leg("ok", 30, True)),
        _res("proxy", "same_exit", _leg("timeout", 5000), through=_leg("ok", 30, True)),
        _res("proxy", "direct", _leg(), through=_leg("ok", 30, True)),
        _res("direct", "direct", _leg("ok", 5001)),
        _res("direct", "direct", _leg("ok", -1)),
        _res("direct", "failed", _leg("timeout", 5000, exitAddress=_SYNTHETIC_IPV4)),
        _res("direct", "failed", _leg("http_error", 100, location="US")),
        _res("direct", "direct", _leg("ok", 20, exitAddress="not-an-ip")),
        _res("direct", "direct", _leg("ok", 20, location="us")),
        _res("direct", "direct", _leg("ok", 20, raw="trace")),
        _res("direct", "direct", _leg(), endpoint="http://proxy.example.test:8080"),
    ],
)
def test_result_schema_rejects_inconsistent_or_unbounded_payloads(
    operator_app, bad_result: dict[str, Any]
) -> None:
    app = operator_app(SimpleNamespace(test=lambda *, expected_revision: bad_result))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "daemon.proxy.test", {"expectedRevision": 0}, trusted_message_origin="ipc"
        )
    assert caught.value.code == ipc_errors.DAEMON_ERROR


def test_adapter_typed_exception_mapping_and_missing_port(operator_app) -> None:
    for missing in (None, SimpleNamespace()):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                operator_app(missing), "daemon.proxy.test", {"expectedRevision": 0}, trusted_message_origin="ipc"
            )
        assert caught.value.code == ipc_errors.SERVICE_UNAVAILABLE

    def _raise(exc: BaseException):
        def _fn(*, expected_revision: int) -> dict[str, Any]:
            del expected_revision
            raise exc

        return _fn

    for exc, expected_code, expected_data in (
        (RevisionConflict(4), ipc_errors.PROXY_REVISION_CONFLICT, {"currentRevision": 4}),
        (RevisionConflict(-1), ipc_errors.DAEMON_ERROR, None),
        (ProxyUnavailableError("concurrent test busy for /private/secret"), ipc_errors.SERVICE_UNAVAILABLE, None),
        (StoreUnavailable("corrupt store at /private/secret"), ipc_errors.SERVICE_UNAVAILABLE, None),
        (ValueError("internal-secret-value"), ipc_errors.DAEMON_ERROR, None),
        (RuntimeError("sensitive-internal-detail"), ipc_errors.DAEMON_ERROR, None),
    ):
        app = operator_app(DaemonProxyRequests(SimpleNamespace(test=_raise(exc))))
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                app, "daemon.proxy.test", {"expectedRevision": 0}, trusted_message_origin="ipc"
            )
        assert caught.value.code == expected_code
        assert caught.value.data == expected_data
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert "sensitive-internal-detail" not in str(caught.value)
        assert "/private/secret" not in str(caught.value)
        assert "internal-secret-value" not in str(caught.value)


def test_unrelated_revision_conflict_class_name_produces_no_conflict_data(operator_app) -> None:
    class RevisionConflict(RuntimeError):
        def __init__(self, current_revision: int) -> None:
            self.current_revision = current_revision
            super().__init__("unrelated conflict with secret-token")

    def raise_fake(*, expected_revision: int) -> dict[str, Any]:
        del expected_revision
        raise RevisionConflict(99)

    for port in (DaemonProxyRequests(SimpleNamespace(test=raise_fake)), SimpleNamespace(test=raise_fake)):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                operator_app(port), "daemon.proxy.test", {"expectedRevision": 0}, trusted_message_origin="ipc"
            )
        assert caught.value.code == ipc_errors.DAEMON_ERROR
        assert caught.value.data is None
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert "secret-token" not in str(caught.value)


def test_isolated_operator_cannot_start_a_public_trace_request(operator_app, recording_port):
    port, calls = recording_port
    app = operator_app(port)
    app.network_isolated = True
    with pytest.raises(DaemonRequestError) as denied:
        METHOD_REGISTRY.invoke(app, "daemon.proxy.test", {"expectedRevision": 1}, trusted_message_origin="ipc")
    assert calls == []
    assert denied.value.code == ipc_errors.SERVICE_UNAVAILABLE
