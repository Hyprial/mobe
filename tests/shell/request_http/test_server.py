"""Startup handshake, epoch retry, stale contracts and ready/not-ready states."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from mobe import __version__
from mobe.core.edge.api.interface import daemon_openapi as local_openapi
from mobe.core.edge.api.interface import daemon_catalog as local_catalog
from mobe.gui.request.http_contract import project_catalog
from mobe.gui.request.request_http.config import (
    Budgets,
    RequestHttpConfig,
)
from mobe.gui.request.request_http.errors import HttpFailure
from mobe.gui.request.request_http.server import RequestHttpServer, StartupRefusal

from tests.shell.request_http.support import raw_request, request

OWNER = "h01-owner"
ACTOR = f"user:{OWNER}"


def _config(tmp_path: Path) -> RequestHttpConfig:
    return RequestHttpConfig(
        socket_path=Path("/tmp/daemon.sock"),
        owner=OWNER,
        actor=ACTOR,
        allowed_hosts=("127.0.0.1",),
        budgets=Budgets(15.0, 5.0, 262144, 8388608, 8, 5.0),
    )


def _entries(state: str = "available") -> list[dict]:
    entries = []
    for entry in local_catalog()["methods"]:
        item = dict(entry)
        item["declared"] = True
        item["state"] = state if entry["httpExposed"] else "disabled"
        item["callable"] = item["state"] == "available"
        item["reason"] = None if item["state"] == "available" else "SERVICE_NOT_READY"
        entries.append(item)
    return entries


def _fake(entries: list[dict], *, ping_epoch: str = "epoch-1", catalog_epoch: str = "epoch-1", phase: str = "serving", version: str = __version__):
    calls = {"count": 0}

    def request_once(method: str, params: dict, **_kwargs):
        calls["count"] += 1
        if method == "ping":
            return {
                "version": version,
                "nodeId": "h01-node",
                "owner": OWNER,
                "epoch": ping_epoch,
                "phase": phase,
                "restorePending": phase == "restoring",
            }
        return {
            "schemaVersion": 1,
            "catalogVersion": "1",
            "epoch": catalog_epoch,
            "packageVersion": __version__,
            "methods": entries,
        }

    return request_once, calls


def test_epoch_inconsistency_is_retried_then_refused(tmp_path: Path) -> None:
    entries = _entries()
    request_once, calls = _fake(entries, ping_epoch="a", catalog_epoch="b")
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    with pytest.raises(StartupRefusal, match="do not share one epoch") as failure:
        server.start()
    assert failure.value.code == "CATALOG_MISMATCH"
    assert failure.value.reason == "EPOCH_INCONSISTENT"
    assert calls["count"] == 6
    assert not (tmp_path / "runtime" / "server.json").exists()


def test_version_mismatch_refuses_at_startup(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries(), version="9.9.9")
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    with pytest.raises(StartupRefusal) as failure:
        server.start()
    assert failure.value.code == "VERSION_MISMATCH"


def test_contract_change_after_start_is_stale(tmp_path: Path) -> None:
    entries = _entries()
    request_once, _ = _fake(entries)
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        for entry in entries:
            if entry["name"] == "conversations.list":
                entry["owner"] = "daemon.changed"
        with pytest.raises(HttpFailure) as failure:
            server.refresh(force=True)
        assert failure.value.code == "CATALOG_STALE"
        assert failure.value.dispatch == "not-dispatched"
    finally:
        server.shutdown()
    assert not (tmp_path / "runtime" / "server.json").exists()


@pytest.mark.parametrize("declarations_changed", [False, True], ids=["same-contract", "new-contract"])
def test_an_updated_daemon_is_named_as_the_reason(tmp_path: Path, declarations_changed: bool) -> None:
    """A new version always asks for a reopened GUI; the same version with another contract does not."""
    entries = _entries()
    before, _ = _fake(entries)
    changed = deepcopy(entries)
    if declarations_changed:
        next(entry for entry in changed if entry["name"] == "conversations.list")["owner"] = "daemon.changed"
    after, _ = _fake(changed, version="9.9.9", ping_epoch="epoch-2", catalog_epoch="epoch-2")
    current = {"daemon": before}
    server = RequestHttpServer(
        _config(tmp_path), request_once=lambda *args, **options: current["daemon"](*args, **options))
    server.start()
    try:
        current["daemon"] = after
        for _ in range(2):
            with pytest.raises(HttpFailure) as updated:
                server.refresh(force=False)
            assert (updated.value.code, updated.value.dispatch) == ("CATALOG_STALE", "not-dispatched")
            assert updated.value.data == {"reason": "DAEMON_UPDATED"}
        current["daemon"] = _fake(deepcopy(changed))[0] if declarations_changed else before
        if declarations_changed:
            with pytest.raises(HttpFailure) as drift:
                server.refresh(force=True)
            assert drift.value.data == {"reason": "DECLARATION_MISMATCH"}
        else:
            server.refresh(force=True)
    finally:
        server.shutdown()


def test_a_restart_of_the_same_version_is_not_an_update(tmp_path: Path) -> None:
    entries = _entries()
    current = {"daemon": _fake(entries)[0]}
    server = RequestHttpServer(
        _config(tmp_path), request_once=lambda *args, **options: current["daemon"](*args, **options))
    server.start()
    try:
        current["daemon"] = _fake(deepcopy(entries), ping_epoch="epoch-2", catalog_epoch="epoch-2")[0]
        server.refresh(force=True)
    finally:
        server.shutdown()


def test_not_ready_route_is_refused_before_the_daemon_call(tmp_path: Path) -> None:
    entries = _entries()
    request_once, calls = _fake(entries)
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        for entry in entries:
            if entry["name"] == "conversations.list":
                entry["state"] = "not-ready"
                entry["callable"] = False
                entry["reason"] = "SERVICE_NOT_READY"
        before = calls["count"]
        envelope = server._invoke("conversations.list", "http-1", time.monotonic(), {}, None)
        assert envelope.status == 503
        assert envelope.payload["code"] == "HTTP_NOT_READY"
        assert envelope.payload["dispatch"] == "not-dispatched"
        assert calls["count"] == before + 3
    finally:
        server.shutdown()


def test_restoring_phase_is_not_ready(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries(), phase="restoring")
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        envelope = server._ready("http-1", time.monotonic())
        assert envelope.status == 503
        assert envelope.payload["ready"] is False
        assert envelope.payload["code"] == "DAEMON_RESTORING"
    finally:
        server.shutdown()


def _http(server: RequestHttpServer, method: str, path: str, *, body: object = None, token: str | None = None, timeout: float = 5) -> tuple[int, dict[str, str], bytes]:
    payload = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    response = request(server, method, path, headers=headers, content=payload, timeout=timeout)
    return response.status_code, dict(response.headers), response.content


def test_http_framework_is_not_imported_by_the_module_entry() -> None:
    code = (
        "import sys, mobe.gui.request.request_http; "
        "print(int('fastapi' in sys.modules), int('uvicorn' in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "0 0"


def test_response_budget_refuses_an_oversized_catalog(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries())
    base = _config(tmp_path)
    config = replace(base, budgets=replace(base.budgets, max_response_bytes=1024))
    server = RequestHttpServer(config, request_once=request_once)
    server.start()
    try:
        status, _, raw = _http(server, "GET", "/daemon/request", token=server.token)
        payload = json.loads(raw)
        assert status == 502
        assert payload["code"] == "INVALID_RESPONSE"
        assert payload["dispatch"] == "unknown"
        assert len(raw) <= 1024
    finally:
        server.shutdown()


def test_original_request_target_is_validated_before_routing(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries())
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        for target in ("//healthz", "/healthz?x=1", "http://127.0.0.1/healthz"):
            status, raw = raw_request(
                server,
                f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode(),
            )
            assert status == 400, target
            assert json.loads(raw)["code"] == "INVALID_REQUEST"
        status, raw = raw_request(
            server, b"GET /healthz/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        )
        assert status == 404
        assert json.loads(raw)["code"] == "METHOD_NOT_FOUND"
    finally:
        server.shutdown()


def test_openapi_matches_routes_and_catalog(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries())
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
        assert status == 200
        document = json.loads(raw)
        paths = document["paths"]
        for path in ("/healthz", "/readyz", "/daemon/request", "/daemon/request/conversations.list", "/daemon/request/conversations.history"):
            assert path in paths
        route = server.current_view().routes["conversations.list"]
        post = paths[route.path]["post"]
        body_ref = post["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        body_schema = document["components"]["schemas"][body_ref.rsplit("/", 1)[-1]]
        assert body_schema == route.params_schema
        success_ref = post["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        success = document["components"]["schemas"][success_ref.rsplit("/", 1)[-1]]
        result_ref = success["properties"]["result"]["$ref"]
        result_schema = document["components"]["schemas"][result_ref.rsplit("/", 1)[-1]]
        assert result_schema == dict(route.result_schema)
        assert post["x-mobe-call-profile"] == "read"
        assert "422" not in post["responses"]
        assert "/docs" not in paths

        status, _, raw = _http(server, "GET", "/healthz/")
        assert status == 404
        assert json.loads(raw)["code"] == "METHOD_NOT_FOUND"
        status, _, raw = _http(server, "GET", "/openapi.json")
        assert status == 401
        assert json.loads(raw)["code"] == "HTTP_UNAUTHORIZED"
    finally:
        server.shutdown()


def test_served_openapi_is_the_canonical_projection(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries())
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
        assert status == 200
        document = json.loads(raw)
        view = server.current_view()
        owners = {
            entry["name"]: entry["owner"]
            for entry in local_catalog()["methods"]
            if isinstance(entry.get("name"), str) and isinstance(entry.get("owner"), str)
        }
        expected = project_catalog(
            {
                "httpContractVersion": 1,
                "methods": [
                    {
                        **route.public_json(),
                        "x-mobe-http-host-only": sorted(route.host_only),
                    }
                    for route in view.routes.values()
                ],
            },
            owners=owners,
            examples={
                operation["operationId"]: operation["x-mobe-examples"]
                for path in local_openapi()["paths"].values()
                for operation in path.values()
                if "x-mobe-examples" in operation
            },
        )
        assert document == expected
        method = document["paths"]["/daemon/request/conversations.list"]["post"]
        assert method["x-mobe-call-profile"] == "read"
        assert method["x-mobe-retry"] == "safe"
        assert method["requestBody"]["content"]["application/json"]["examples"]["one-conversation"]["value"] == {"kinds": ["direct"]}
        assert method["responses"]["200"]["content"]["application/json"]["examples"]["one-conversation"]["value"]["ok"] is True
    finally:
        server.shutdown()


def _inline_schema(document: dict, schema: object) -> object:
    """Resolve local component refs for direct payload validation."""

    if isinstance(schema, dict):
        ref = schema.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            name = ref.rsplit("/", 1)[-1]
            return _inline_schema(document, document["components"]["schemas"][name])
        return {key: _inline_schema(document, value) for key, value in schema.items()}
    if isinstance(schema, list):
        return [_inline_schema(document, item) for item in schema]
    return schema


@pytest.mark.parametrize("shape", ["binding", "no-data", "restore-error", "partial-binding"])
def test_agent_start_conflict_preserves_declared_data_on_http(tmp_path, shape):
    from mobe.core.app.application.actors.agents_admin.destroys import _AgentDestroyMixin
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
    from mobe.identity import AgentAlreadyRunning, AgentBinding
    from mobe.kernel import DaemonRequestError

    actor = "agent:owner:node:worker"
    binding = AgentBinding(actor, "claude", "interactive", "session-1", 1, 1)
    restore_error = {"code": "RESUME_AGENT_RESTORE_FAILED", "message": "Controlled rollback conflict"}
    data = None
    if shape == "restore-error":
        data = {"restoreError": restore_error}
    elif shape == "partial-binding":
        data = {"actor": actor, "restoreError": restore_error}

    def refuse(_params):
        if shape == "binding":
            bound = SimpleNamespace(
                _agent_liveness=SimpleNamespace(live_binding=lambda _: binding),
                _agent_name_for=lambda _: "worker",
                _confirm_running_member=lambda _: False,
            )
            _AgentDestroyMixin._refuse_if_running(bound, actor, harness="pi", runtime="headless")
        raise DaemonRequestError(AgentAlreadyRunning.code, "Controlled slot conflict", data)

    fixtures, _ = _fake(_entries())

    def request_once(method, params, **kwargs):
        if method == "agent.start":
            return METHOD_REGISTRY.invoke(SimpleNamespace(start_agent=refuse), method, params)
        return fixtures(method, params, **kwargs)

    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        path = "/daemon/request/agent.start"
        status, _, raw = _http(server, "POST", path, body={"name": "worker"}, token=server.token)
        payload = json.loads(raw)
        if shape == "partial-binding":
            assert status == 500 and payload["code"] == "DAEMON_ERROR"
            return
        assert (status, payload["code"], payload["dispatch"]) == (409, AgentAlreadyRunning.code, "dispatched"), payload
        if shape == "binding":
            assert payload["data"]["existing"] == binding.to_json()
        elif shape == "restore-error":
            assert payload["data"] == data
        else:
            assert "data" not in payload
        status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
        assert status == 200
        document = json.loads(raw)
        schema = document["paths"][path]["post"]["responses"]["409"]["content"]["application/json"]["schema"]
        Draft202012Validator(_inline_schema(document, schema)).validate(payload)
    finally:
        server.shutdown()


def _readyz_503_schema(server: RequestHttpServer) -> dict:
    status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
    assert status == 200
    document = json.loads(raw)
    schema = document["paths"]["/readyz"]["get"]["responses"]["503"][
        "content"
    ]["application/json"]["schema"]
    inlined = _inline_schema(document, schema)
    assert isinstance(inlined, dict)
    return inlined


def test_readyz_503_accepts_the_actual_not_ready_snapshot(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries("not-ready"))
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        status, _, raw = _http(server, "GET", "/readyz", token=server.token)
        assert status == 503
        payload = json.loads(raw)
        assert payload["ready"] is False
        assert "message" not in payload
        Draft202012Validator(_readyz_503_schema(server)).validate(payload)
    finally:
        server.shutdown()


def test_readyz_503_accepts_refresh_failure_and_error_envelopes(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries())
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    original_refresh = server.refresh
    try:
        schema = _readyz_503_schema(server)

        def fail_refresh(*_args: object, **_kwargs: object) -> object:
            raise HttpFailure("DAEMON_UNAVAILABLE", "down", status=503)

        server.refresh = fail_refresh  # type: ignore[method-assign]
        status, _, raw = _http(server, "GET", "/readyz", token=server.token)
        assert status == 503
        payload = json.loads(raw)
        assert payload["code"] == "DAEMON_UNAVAILABLE"
        Draft202012Validator(schema).validate(payload)
        Draft202012Validator(schema).validate(
            {
                "schemaVersion": 1,
                "ok": False,
                "requestId": "ready-error",
                "code": "DAEMON_UNAVAILABLE",
                "message": "down",
                "dispatch": "not-dispatched",
            }
        )
    finally:
        server.refresh = original_refresh  # type: ignore[method-assign]
        server.shutdown()


def _actual_routes(server: RequestHttpServer) -> dict[str, object]:
    from fastapi.routing import APIRoute

    app = server.asgi_app()
    return {
        route.path: route
        for route in app.routes
        if isinstance(route, APIRoute) and route.include_in_schema
    }


def _served_document(server: RequestHttpServer) -> tuple[dict, dict, dict[str, object]]:
    status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
    assert status == 200
    document = json.loads(raw)
    status, _, raw = _http(server, "GET", "/daemon/request", token=server.token)
    assert status == 200
    return document, json.loads(raw), _actual_routes(server)


def _resolve_schema(document: dict, schema: object) -> object:
    if isinstance(schema, dict) and isinstance(schema.get("$ref"), str):
        name = schema["$ref"].rsplit("/", 1)[-1]
        return document.get("components", {}).get("schemas", {}).get(name)
    return schema


def _drift_issues(
    document: dict, catalog: dict, actual: dict[str, object]
) -> list[str]:
    """Cross-check catalog, OpenAPI document and the real FastAPI route table."""

    fixed = {"/healthz", "/readyz", "/daemon/request", "/openapi.json"}
    methods = {item["name"]: item for item in catalog["methods"]}
    expected = {item["path"]: item for item in methods.values()}
    issues: list[str] = []
    if set(document.get("paths", {})) != fixed | set(expected):
        issues.append("OpenAPI path inventory differs from the catalog")
    if set(actual) != fixed | set(expected):
        issues.append("actual FastAPI route inventory differs from the catalog")
    for path, method in expected.items():
        operation = document.get("paths", {}).get(path, {}).get("post")
        if operation is None:
            issues.append(f"{path}: missing POST operation")
            continue
        if operation.get("x-mobe-method") != method["name"]:
            issues.append(f"{path}: x-mobe-method drift")
        if operation.get("x-mobe-state") != method["state"]:
            issues.append(f"{path}: x-mobe-state drift")
        if operation.get("x-mobe-http-binding") != method["httpBinding"]:
            issues.append(f"{path}: binding drift")
        if operation.get("x-mobe-identity") != method["httpBinding"]["identity"]:
            issues.append(f"{path}: identity drift")
        body = _resolve_schema(
            document,
            operation.get("requestBody", {})
            .get("content", {})
            .get("application/json", {})
            .get("schema"),
        )
        if body != method["paramsSchema"]:
            issues.append(f"{path}: params schema drift")
        stream = method["mode"] == "server-stream"
        media = "text/event-stream" if stream else "application/json"
        content = operation.get("responses", {}).get("200", {}).get("content", {})
        success = _resolve_schema(document, content.get(media, {}).get("schema"))
        result = success if stream else (
            _resolve_schema(document, success.get("properties", {}).get("result"))
            if isinstance(success, dict)
            else None
        )
        if result != method["resultSchema"]:
            issues.append(f"{path}: result schema drift")
        route = actual.get(path)
        if route is None:
            issues.append(f"{path}: missing actual route")
        else:
            if "POST" not in route.methods:
                issues.append(f"{path}: actual route is not POST")
            extra = route.openapi_extra or {}
            if extra.get("x-mobe-method") != method["name"]:
                issues.append(f"{path}: actual route method metadata drift")
    return issues


def test_openapi_tracks_catalog_state_and_rejects_route_drift(tmp_path: Path) -> None:
    entries = _entries()
    request_once, _ = _fake(entries)
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        document, catalog, actual = _served_document(server)
        assert _drift_issues(document, catalog, actual) == []

        for entry in entries:
            if entry["name"] == "conversations.list":
                entry["state"] = "not-ready"
                entry["callable"] = False
                entry["reason"] = "SERVICE_NOT_READY"
        server.refresh(force=True)
        document, catalog, actual = _served_document(server)
        assert _drift_issues(document, catalog, actual) == []
        assert (
            document["paths"]["/daemon/request/conversations.list"]["post"][
                "x-mobe-state"
            ]
            == "not-ready"
        )

        path = "/daemon/request/conversations.list"

        def _controls():
            yield "missing OpenAPI path", lambda d, c, a: d["paths"].pop(path)
            yield "extra OpenAPI path", lambda d, c, a: d["paths"].update(
                {"/daemon/request/ghost": {}}
            )
            yield "params schema", lambda d, c, a: d["paths"][path]["post"][
                "requestBody"
            ]["content"]["application/json"].update({"schema": {"type": "object"}})
            yield "result schema", lambda d, c, a: d["components"]["schemas"][
                "success.conversations.list"
            ]["properties"].update({"result": {"type": "string"}})
            yield "catalog state", lambda d, c, a: next(
                entry for entry in c["methods"] if entry["name"] == "conversations.list"
            ).update({"state": "available", "callable": True})
            yield "missing actual route", lambda d, c, a: a.pop(path)
            yield "extra actual route", lambda d, c, a: a.update(
                {"/daemon/request/ghost": SimpleNamespace(methods={"POST"})}
            )
            yield "actual route metadata", lambda d, c, a: a.update(
                {
                    path: SimpleNamespace(
                        methods={"POST"},
                        openapi_extra={"x-mobe-method": "conversations.history"},
                    )
                }
            )

        for name, mutate in _controls():
            document_copy = deepcopy(document)
            catalog_copy = deepcopy(catalog)
            actual_copy = dict(actual)
            mutate(document_copy, catalog_copy, actual_copy)
            assert _drift_issues(document_copy, catalog_copy, actual_copy), name
    finally:
        server.shutdown()


def test_openapi_declares_bearer_for_each_protected_operation(tmp_path: Path) -> None:
    request_once, _ = _fake(_entries())
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
        assert status == 200
        document = json.loads(raw)
        schemes = document.get("components", {}).get("securitySchemes", {})
        bearer = {
            name
            for name, scheme in schemes.items()
            if scheme.get("type") == "http" and scheme.get("scheme") == "bearer"
        }
        assert bearer
        for path in (
            "/readyz",
            "/daemon/request",
            "/openapi.json",
            "/daemon/request/conversations.list",
            "/daemon/request/conversations.history",
        ):
            operation = next(iter(document["paths"][path].values()))
            requirement = operation.get("security", document.get("security", []))
            assert any(bearer.intersection(entry) for entry in requirement), path
        assert "security" not in document["paths"]["/healthz"]["get"]
        assert not document.get("security")
    finally:
        server.shutdown()


@pytest.mark.parametrize(
    "retired",
    [{}, {"MOBE_REQUEST_HTTP_DEV_SWAGGER": "1"}, {"MOBE_REQUEST_HTTP_DEV_SWAGGER": "1", "MOBE_REQUEST_HTTP_SWAGGER_ASSETS": "{assets}"}],
)
def test_the_retired_docs_paths_are_unknown_paths_whatever_the_old_variables_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, retired: dict[str, str]
) -> None:
    assets = tmp_path / "swagger-assets"
    assets.mkdir()
    (assets / "swagger-ui.css").write_text("body{}\n", encoding="utf-8")
    (assets / "swagger-ui-bundle.js").write_text("window.SwaggerUIBundle = function () {};\n", encoding="utf-8")
    for name in ("MOBE_REQUEST_HTTP_DEV_SWAGGER", "MOBE_REQUEST_HTTP_SWAGGER_ASSETS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in retired.items():
        monkeypatch.setenv(name, value.format(assets=assets))
    request_once, _ = _fake(_entries())
    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        unknown = _http(server, "GET", "/no-such-path", token=server.token)
        assert unknown[0] == 404
        for method in ("GET", "POST"):
            for path in (
                "/docs",
                "/docs-assets/swagger-ui.css",
                "/docs-assets/swagger-ui-bundle.js",
                "/docs-assets/mobe-swagger-bootstrap.js",
            ):
                for token in (None, server.token):
                    status, _, raw = _http(server, method, path, token=token)
                    body = json.loads(raw)
                    assert (status, body["code"], body["message"]) == (404, "METHOD_NOT_FOUND", "unknown path"), (method, path)
                    assert "swagger" not in raw.decode("utf-8").lower()
        assert _http(server, "GET", "/openapi.json")[0] == 401
        status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
        assert status == 200 and "/docs" not in json.loads(raw)["paths"]
    finally:
        server.shutdown()


def test_profile_conflict_is_dispatched_409_with_current_revision(tmp_path: Path) -> None:
    from mobe.kernel import DaemonRequestError

    current = {"displayName": "夏", "revision": 5}
    fixtures, _ = _fake(_entries())
    writes = []

    def request_once(method, params, **kwargs):
        if method == "user.profile.set":
            writes.append(params)
            raise DaemonRequestError("PROFILE_REVISION_CONFLICT", "Profile has changed.", current)
        return fixtures(method, params, **kwargs)

    server = RequestHttpServer(_config(tmp_path), request_once=request_once)
    server.start()
    try:
        path = "/daemon/request/user.profile.set"
        body = {"displayName": "春", "expectedRevision": 4}
        status, _, raw = _http(server, "POST", path, body=body, token=server.token)
        reply = json.loads(raw)
        assert writes == [body]
        assert (status, reply["code"], reply["dispatch"]) == (409, "PROFILE_REVISION_CONFLICT", "dispatched")
        assert reply["data"] == current
        status, _, raw = _http(server, "GET", "/openapi.json", token=server.token, timeout=10)
        assert status == 200
        document = json.loads(raw)
        schema = document["paths"][path]["post"]["responses"]["409"]["content"]["application/json"]["schema"]
        Draft202012Validator(_inline_schema(document, schema)).validate(reply)
    finally:
        server.shutdown()
