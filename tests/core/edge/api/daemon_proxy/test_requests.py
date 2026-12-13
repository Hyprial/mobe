"""Tests for daemon proxy settings and link diagnostics through the request catalog."""

from __future__ import annotations

import ipaddress
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.configuration.daemon_proxy import (
    DaemonProxy,
    OutcomeUnknown,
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
from mobe.error import codes as error_codes
from mobe.gui.request.request_http.errors import RETRYABLE_CODES, STATUS_BY_CODE
from mobe.kernel import (
    WORKER_CHANNEL_METHODS,
    DaemonRequestError,
    HttpBinding,
    IdentityBinding,
    IdempotencySpec,
    ipc_errors,
    validate_method_example_sets,
    validate_method_specs,
)

ROOT = Path(__file__).resolve().parents[5]
SYNTHETIC_PROXY = "http://proxy.example.test:8080"


def _private_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    os.chmod(home, 0o700)
    return home


def _operator_app(daemon_proxy: object, *, admitted: bool = True) -> SimpleNamespace:
    calls: list[tuple[dict, str | None]] = []

    def is_local_operator(params, origin):
        calls.append((dict(params), origin))
        return admitted and origin == "ipc"

    return SimpleNamespace(
        daemon_proxy=daemon_proxy,
        _is_local_operator=is_local_operator,
        _operator_calls=calls,
    )


def _wrapped_proxy(
    home: Path,
    *,
    environ: dict[str, str] | None = None,
    system_map: dict[str, str] | None = None,
) -> DaemonProxyRequests:
    env_copy = {} if environ is None else dict(environ)
    sys_copy = {} if system_map is None else dict(system_map)
    return DaemonProxyRequests(
        DaemonProxy(home, environ=env_copy, system=lambda: dict(sys_copy)),
        network_isolated=lambda: False,
    )


def test_specs_migration_error_codes_http_mappings_and_examples() -> None:
    proxy_methods = {"daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"}
    assert proxy_methods <= MIGRATED_METHODS
    assert proxy_methods.isdisjoint(WORKER_CHANNEL_METHODS)
    assert set(METHOD_REGISTRY.names) == MIGRATED_METHODS

    get_binding = METHOD_REGISTRY.get("daemon.proxy.get")
    set_binding = METHOD_REGISTRY.get("daemon.proxy.set")
    assert get_binding is not None and set_binding is not None
    assert get_binding.preauthorize is not None and set_binding.preauthorize is not None

    get_spec, set_spec = get_binding.spec, set_binding.spec
    probe = METHOD_REGISTRY.get("daemon.proxy.test")
    assert probe is not None and probe.preauthorize is not None
    test_spec = probe.spec
    validate_method_specs((get_spec, set_spec, test_spec), metaschema=True)
    assert test_spec.owner == "daemon.proxy" and test_spec.confirmation == "none"
    assert test_spec.idempotency == IdempotencySpec(mode="never", scope="daemon-proxy-test")
    assert {err.code for err in test_spec.errors} == {
        ipc_errors.CALLER_NOT_AUTHORIZED, ipc_errors.INVALID_ARGUMENT,
        ipc_errors.PROXY_REVISION_CONFLICT, ipc_errors.SERVICE_UNAVAILABLE, ipc_errors.DAEMON_ERROR,
    }

    for spec, mutates, retry in ((get_spec, False, "safe"), (set_spec, True, "never"), (test_spec, True, "never")):
        assert spec.mode == "unary"
        assert spec.mutates is mutates
        assert spec.retry == retry
        assert spec.audience == ("local-operator",)
        assert spec.http_exposed is True
        assert spec.http_binding == HttpBinding(IdentityBinding("none"))
        assert spec.params_schema["additionalProperties"] is False

    assert dict(get_spec.params_schema["properties"]) == {}
    assert set(set_spec.params_schema["properties"]) == {
        "expectedRevision",
        "mode",
        "noProxy",
        "endpoint",
    }

    assert error_codes.PROXY_REVISION_CONFLICT == "PROXY_REVISION_CONFLICT"
    assert error_codes.PROXY_REVISION_CONFLICT in error_codes.ALL_CODES
    assert ipc_errors.PROXY_REVISION_CONFLICT == error_codes.PROXY_REVISION_CONFLICT
    assert STATUS_BY_CODE[ipc_errors.PROXY_REVISION_CONFLICT] == 409
    assert ipc_errors.PROXY_REVISION_CONFLICT not in RETRYABLE_CODES

    http_contract = json.loads(
        (ROOT / "contract/http-request/http-contract.v1.json").read_text(encoding="utf-8")
    )
    envelope = json.loads(
        (ROOT / "contract/daemon-request/http-envelope.schema.json").read_text(encoding="utf-8")
    )
    assert http_contract["statusByCode"]["PROXY_REVISION_CONFLICT"] == 409
    assert envelope["x-mobe-status-by-code"]["PROXY_REVISION_CONFLICT"] == 409

    conflict_err = next(
        err for err in set_spec.errors if err.code == ipc_errors.PROXY_REVISION_CONFLICT
    )
    assert conflict_err.data_schema is not None
    assert conflict_err.data_schema["additionalProperties"] is False
    assert set(conflict_err.data_schema["properties"]) == {"currentRevision"}
    assert list(conflict_err.data_schema["required"]) == ["currentRevision"]

    validated = {
        item.method: item
        for item in validate_method_example_sets(METHOD_REGISTRY.specs, DAEMON_PROXY_EXAMPLES)
    }
    assert set(validated) == {"daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"}
    assert {"success", "unconfigured", "invalid-params", "domain-error"} <= {
        case.kind for case in validated["daemon.proxy.get"].cases
    }
    assert {"success", "invalid-params", "domain-error"} <= {
        case.kind for case in validated["daemon.proxy.set"].cases
    }

    results = [c.result for c in validated["daemon.proxy.test"].cases if c.kind == "success"]
    assert {r["verdict"] for r in results} == {"direct", "working", "same_exit", "bypassed", "failed"}
    custom = next(c.result for c in validated["daemon.proxy.get"].cases if c.name == "custom-configured")
    assert any(
        r["revision"] == custom["revision"] == 3 and r["verdict"] == "working" and r["through"]["usedProxy"]
        for r in results
    )
    assert any(r["verdict"] == "failed" and r["direct"]["status"] == "ok" for r in results)
    assert all("exitAddress" not in r["direct"] and "exitAddress" not in r.get("through", {}) for r in results)

    paths = daemon_openapi()["paths"]
    assert "/daemon/request/daemon.proxy.get" in paths
    assert "/daemon/request/daemon.proxy.set" in paths
    assert "/daemon/request/daemon.proxy.test" in paths


@pytest.mark.parametrize("method", ["daemon.proxy.get", "daemon.proxy.set", "daemon.proxy.test"])
def test_preauthorize_rejects_unauthorized_and_fails_closed_before_schema(
    method: str,
) -> None:
    port_calls: list[str] = []
    port = SimpleNamespace(
        get=lambda: port_calls.append("get"),
        set=lambda **kwargs: port_calls.append("set"),
        test=lambda **kwargs: port_calls.append("test"),
    )
    bad_params = {"unexpected": True, "actor": "agent:demo"}

    for origin in (None, "worker", "relay", "http"):
        app = _operator_app(port, admitted=True)
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(app, method, bad_params, trusted_message_origin=origin)
        assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
        assert app._operator_calls == [(bad_params, origin)]

    def broken(_params, _origin):
        raise RuntimeError("topology probe failed")

    for app, origin in (
        (_operator_app(port, admitted=False), "ipc"),
        (SimpleNamespace(daemon_proxy=port), "ipc"),
        (SimpleNamespace(daemon_proxy=port, _is_local_operator=broken), "ipc"),
        (
            SimpleNamespace(
                daemon_proxy=port, _is_local_operator=lambda _p, _o: True
            ),
            None,
        ),
    ):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(app, method, bad_params, trusted_message_origin=origin)
        assert caught.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert port_calls == []


@pytest.mark.parametrize(
    "method,params",
    [
        ("daemon.proxy.get", {"extra": True}),
        ("daemon.proxy.test", {}),
        *(("daemon.proxy.test", {"expectedRevision": rev}) for rev in (-1, True, 1.5, "0", 2**53)),
        ("daemon.proxy.test", {"expectedRevision": 0, "url": "https://example.test"}),
        ("daemon.proxy.test", {"expectedRevision": 0, "extra": 1}),
        ("daemon.proxy.set", {"mode": "auto", "noProxy": []}),
        ("daemon.proxy.set", {"expectedRevision": -1, "mode": "auto", "noProxy": []}),
        ("daemon.proxy.set", {"expectedRevision": True, "mode": "auto", "noProxy": []}),
        ("daemon.proxy.set", {"expectedRevision": 0, "mode": "direct", "noProxy": []}),
        (
            "daemon.proxy.set",
            {"expectedRevision": 0, "mode": "auto", "noProxy": [], "endpoint": SYNTHETIC_PROXY},
        ),
        (
            "daemon.proxy.set",
            {"expectedRevision": 0, "mode": "off", "noProxy": [], "endpoint": SYNTHETIC_PROXY},
        ),
        ("daemon.proxy.set", {"expectedRevision": 0, "mode": "custom", "noProxy": []}),
        (
            "daemon.proxy.set",
            {
                "expectedRevision": 0,
                "mode": "custom",
                "noProxy": [],
                "endpoint": "http://proxy.example.test:" + ("8" * 500),
            },
        ),
        (
            "daemon.proxy.set",
            {
                "expectedRevision": 0,
                "mode": "auto",
                "noProxy": [f"h{i}.example.test" for i in range(129)],
            },
        ),
        ("daemon.proxy.set", {"expectedRevision": 0, "mode": "auto", "noProxy": ["a" * 256]}),
        ("daemon.proxy.set", {"expectedRevision": 0, "mode": "auto", "noProxy": [], "extra": 1}),
    ],
)
def test_schema_rejects_invalid_params_without_calling_port(method: str, params: dict) -> None:
    port_calls: list[str] = []
    port = SimpleNamespace(
        get=lambda: port_calls.append("get"),
        set=lambda **kwargs: port_calls.append("set"),
        test=lambda **kwargs: port_calls.append("test"),
    )
    app = _operator_app(port)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert port_calls == []


def test_real_wrapped_service_roundtrip_and_conflict(tmp_path: Path) -> None:
    home = _private_home(tmp_path)
    app = _operator_app(
        _wrapped_proxy(home, environ={"HTTPS_PROXY": SYNTHETIC_PROXY}, system_map={})
    )

    initial = METHOD_REGISTRY.invoke(app, "daemon.proxy.get", {}, trusted_message_origin="ipc")
    assert initial == {
        "revision": 0,
        "mode": "auto",
        "source": "environment",
        "noProxy": [],
    }

    custom = METHOD_REGISTRY.invoke(
        app,
        "daemon.proxy.set",
        {
            "expectedRevision": 0,
            "mode": "custom",
            "endpoint": "http://CUSTOM.EXAMPLE.TEST:8080/",
            "noProxy": [".Example.Test", ".example.test"],
        },
        trusted_message_origin="ipc",
    )
    assert custom == {
        "revision": 1,
        "mode": "custom",
        "source": "custom",
        "endpoint": "http://custom.example.test:8080",
        "noProxy": [".example.test"],
    }

    noop = METHOD_REGISTRY.invoke(
        app,
        "daemon.proxy.set",
        {
            "expectedRevision": 1,
            "mode": "custom",
            "endpoint": "http://custom.example.test:8080",
            "noProxy": [".example.test"],
        },
        trusted_message_origin="ipc",
    )
    assert noop["revision"] == 1

    off = METHOD_REGISTRY.invoke(
        app,
        "daemon.proxy.set",
        {"expectedRevision": 1, "mode": "off", "noProxy": ["api.example.test"]},
        trusted_message_origin="ipc",
    )
    assert off == {
        "revision": 2,
        "mode": "off",
        "source": "direct",
        "noProxy": ["api.example.test"],
    }

    reset = METHOD_REGISTRY.invoke(
        app,
        "daemon.proxy.set",
        {"expectedRevision": 2, "mode": "auto", "noProxy": []},
        trusted_message_origin="ipc",
    )
    assert reset == {
        "revision": 3,
        "mode": "auto",
        "source": "environment",
        "noProxy": [],
    }

    with pytest.raises(DaemonRequestError) as conflict:
        METHOD_REGISTRY.invoke(
            app,
            "daemon.proxy.set",
            {"expectedRevision": 1, "mode": "off", "noProxy": []},
            trusted_message_origin="ipc",
        )
    assert conflict.value.code == ipc_errors.PROXY_REVISION_CONFLICT
    assert conflict.value.data == {"currentRevision": 3}
    assert conflict.value.__cause__ is None and conflict.value.__context__ is None


@pytest.mark.parametrize(
    "environ,system_map,expected_source",
    [
        ({}, {}, "direct"),
        ({"HTTPS_PROXY": SYNTHETIC_PROXY}, {}, "environment"),
        ({}, {"https": SYNTHETIC_PROXY}, "system"),
        ({}, {"pac": "http://pac.example.test/proxy.pac"}, "unavailable"),
        ({"HTTPS_PROXY": "http://user:secret-token@proxy.example.test:8080"}, {}, "unavailable"),
    ],
)
def test_get_distinguishes_auto_sources_without_leaking_inherited_address(
    tmp_path: Path,
    environ: dict[str, str],
    system_map: dict[str, str],
    expected_source: str,
) -> None:
    app = _operator_app(
        _wrapped_proxy(_private_home(tmp_path), environ=environ, system_map=system_map)
    )
    result = METHOD_REGISTRY.invoke(app, "daemon.proxy.get", {}, trusted_message_origin="ipc")
    assert result == {
        "revision": 0,
        "mode": "auto",
        "source": expected_source,
        "noProxy": [],
    }
    assert "endpoint" not in result
    assert "secret-token" not in json.dumps(result)


@pytest.mark.parametrize(
    "params,sentinel",
    [
        (
            {
                "expectedRevision": 0,
                "mode": "custom",
                "endpoint": "http://user:top-secret-value@proxy.example.test:8080",
                "noProxy": [],
            },
            "top-secret-value",
        ),
        (
            {
                "expectedRevision": 0,
                "mode": "custom",
                "endpoint": "socks5://proxy.example.test:1080",
                "noProxy": [],
            },
            "socks5",
        ),
        (
            {"expectedRevision": 0, "mode": "auto", "noProxy": ["*.example.test"]},
            "*.example.test",
        ),
    ],
)
def test_semantic_validation_errors_do_not_echo_input(
    tmp_path: Path, params: dict, sentinel: str
) -> None:
    app = _operator_app(_wrapped_proxy(_private_home(tmp_path)))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "daemon.proxy.set", params, trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert caught.value.data is None
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert sentinel not in str(caught.value)


def test_corrupt_store_maps_to_service_unavailable_without_path_leak(tmp_path: Path) -> None:
    home = _private_home(tmp_path)
    corrupt = home / "daemon-proxy.json"
    corrupt.write_text("{corrupt", encoding="utf-8")
    os.chmod(corrupt, 0o600)
    app = _operator_app(_wrapped_proxy(home))

    for method, params in (
        ("daemon.proxy.get", {}),
        ("daemon.proxy.set", {"expectedRevision": 0, "mode": "off", "noProxy": []}),
    ):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="ipc")
        assert caught.value.code == ipc_errors.SERVICE_UNAVAILABLE
        assert caught.value.data is None
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert str(home) not in str(caught.value)


def test_adapter_typed_exception_mapping_and_missing_port() -> None:
    missing_port_app = _operator_app(None)
    for method, params in (
        ("daemon.proxy.get", {}),
        ("daemon.proxy.set", {"expectedRevision": 0, "mode": "off", "noProxy": []}),
    ):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                missing_port_app, method, params, trusted_message_origin="ipc"
            )
        assert caught.value.code == ipc_errors.SERVICE_UNAVAILABLE

    def _raise(exc: BaseException):
        def _fn(**_kwargs):
            raise exc

        return _fn

    for exc, expected_code, expected_data in (
        (RevisionConflict(7), ipc_errors.PROXY_REVISION_CONFLICT, {"currentRevision": 7}),
        (ValueError("bad secret-token"), ipc_errors.INVALID_ARGUMENT, None),
        (StoreUnavailable("lock busy at /private/secret"), ipc_errors.SERVICE_UNAVAILABLE, None),
        (OutcomeUnknown("commit failed at /private/secret"), ipc_errors.SUBMIT_OUTCOME_UNKNOWN, None),
        (RuntimeError("sensitive-internal-detail"), ipc_errors.DAEMON_ERROR, None),
    ):
        adapter = DaemonProxyRequests(SimpleNamespace(set=_raise(exc)), network_isolated=lambda: False)
        app = _operator_app(adapter)
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                app,
                "daemon.proxy.set",
                {"expectedRevision": 0, "mode": "off", "noProxy": []},
                trusted_message_origin="ipc",
            )
        assert caught.value.code == expected_code
        assert caught.value.data == expected_data
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert "sensitive-internal-detail" not in str(caught.value)
        assert "/private/secret" not in str(caught.value)
        assert "secret-token" not in str(caught.value)


@pytest.mark.parametrize(("method", "params"), [
    ("daemon.proxy.set", {"expectedRevision": 0, "mode": "off", "noProxy": []}),
    ("daemon.proxy.test", {"expectedRevision": 0}),
])
def test_unrelated_revision_conflict_class_name_produces_no_conflict_data(method, params) -> None:
    class RevisionConflict(RuntimeError):
        def __init__(self, current_revision: int) -> None:
            self.current_revision = current_revision
            super().__init__("unrelated conflict with secret-token")

    def raise_fake(**_kwargs):
        raise RevisionConflict(99)

    stub = SimpleNamespace(set=raise_fake, test=raise_fake)
    for port in (DaemonProxyRequests(stub, network_isolated=lambda: False), stub):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(_operator_app(port), method, params, trusted_message_origin="ipc")
        assert caught.value.code == ipc_errors.DAEMON_ERROR
        assert caught.value.data is None
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert "secret-token" not in str(caught.value)


@pytest.mark.parametrize(
    "bad_result",
    [
        {"revision": 0, "mode": "auto", "source": "direct", "noProxy": [], "version": 1},
        {
            "revision": 0,
            "mode": "auto",
            "source": "environment",
            "noProxy": [],
            "endpoint": SYNTHETIC_PROXY,
        },
        {"revision": 1, "mode": "custom", "source": "custom", "noProxy": []},
        {"revision": 1, "mode": "off", "source": "environment", "noProxy": []},
    ],
)
def test_result_schema_rejects_internal_or_inconsistent_fields(bad_result: dict) -> None:
    app = _operator_app(SimpleNamespace(get=lambda: bad_result))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "daemon.proxy.get", {}, trusted_message_origin="ipc")
    assert caught.value.code == ipc_errors.DAEMON_ERROR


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
    result: dict[str, Any]
) -> None:
    seen: list[int] = []

    def stub_test(*, expected_revision: int) -> dict[str, Any]:
        seen.append(expected_revision)
        return result

    app = _operator_app(DaemonProxyRequests(SimpleNamespace(test=stub_test), network_isolated=lambda: False))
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
    bad_result: dict[str, Any]
) -> None:
    app = _operator_app(SimpleNamespace(test=lambda *, expected_revision: bad_result))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "daemon.proxy.test", {"expectedRevision": 0}, trusted_message_origin="ipc"
        )
    assert caught.value.code == ipc_errors.DAEMON_ERROR


def test_diagnostic_error_mapping_and_missing_port() -> None:
    for missing in (None, SimpleNamespace()):
        with pytest.raises(DaemonRequestError) as caught:
            METHOD_REGISTRY.invoke(
                _operator_app(missing), "daemon.proxy.test", {"expectedRevision": 0}, trusted_message_origin="ipc"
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
        app = _operator_app(DaemonProxyRequests(SimpleNamespace(test=_raise(exc)), network_isolated=lambda: False))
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
