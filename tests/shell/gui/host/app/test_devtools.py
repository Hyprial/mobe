"""Flag-gated developer schema and independent docs sessions."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from mobe.gui.host.web.devtools import SCHEMA_PATH, DevTools
from tests.shell.gui.host.support import (
    ENDPOINT,
    UPSTREAM_TOKEN,
    FakeUpstream,
    Gateway,
    Opened,
    host_config,
    json_response,
    run_gateway,
)

DOCS = {"swagger-ui-bundle.js": b"window.SwaggerUIBundle=function(){};", "swagger-ui.css": b".swagger-ui{}"}
WITH_DOCS = DevTools(docs=DOCS)
WITHOUT_DOCS = DevTools(docs=None)
SCHEMA = {
    "openapi": "3.1.0",
    "info": {"title": "mobe daemon request", "version": "1"},
    "servers": [{"url": "http://127.0.0.1:8791"}],
    "security": [{"MobeBearer": []}],
    "paths": {
        "/daemon/request": {"get": {"operationId": "catalog", "security": [{"MobeBearer": []}]}},
        "/daemon/request/agent.list": {"post": {"operationId": "agent.list", "security": [{"MobeBearer": []}]}},
        "/readyz": {"get": {"operationId": "ready"}},
        "/openapi.json": {"get": {"operationId": "schema"}},
        "/daemon/requests": {"get": {"operationId": "lookalike"}},
    },
    "components": {
        "schemas": {"Agent": {"type": "object"}},
        "securitySchemes": {"MobeBearer": {"type": "http", "scheme": "bearer"}},
    },
}


def mock_transport() -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/healthz":
            return json_response(200, {"ok": True})
        if request.url.path == "/mock/contract":
            return json_response(
                200,
                {
                    "mock": True,
                    "contractVersion": "2",
                    "contractDigest": "sha256:mock-contract",
                    "methods": {"agent.list": {"scenarios": ["success"], "mutates": False}},
                },
            )
        return json_response(200, SCHEMA)

    return httpx.MockTransport(handle)


async def refresh(gateway: Gateway, opened: Opened, **options):
    options.setdefault("headers", {"x-mobe-view": opened.session["view"]})
    options.setdefault("body", {})
    return await gateway.call("/daemon/session", method="POST", **options)


def test_a_host_without_developer_tools_says_nothing_about_them() -> None:
    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        assert "devTools" not in opened.session
        health = await gateway.call("/__gui/healthz")
        assert health.json["devTools"] is False

    run_gateway(scenario)


@pytest.mark.parametrize(
    ("dev_tools", "driver", "expected"),
    [
        (WITH_DOCS, "daemon", {"apiDocs": True}),
        (WITHOUT_DOCS, "daemon", {"apiDocs": False}),
        (WITH_DOCS, "contract-mock", {"apiDocs": False}),
    ],
)
def test_the_session_reports_the_capability_only_with_developer_tools(
    dev_tools: DevTools, driver: str, expected: dict[str, bool]
) -> None:
    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        assert opened.session["devTools"] == expected
        refreshed = await gateway.call(
            "/daemon/session",
            method="POST",
            body={},
            headers={"x-mobe-view": opened.session["view"]},
        )
        assert refreshed.status == 200 and refreshed.json["devTools"] == expected
        health = await gateway.call("/__gui/healthz")
        assert health.json["devTools"] is True

    upstream = mock_transport() if driver == "contract-mock" else None
    run_gateway(scenario, config=host_config(driver=driver), upstream=upstream, dev_tools=dev_tools)


@pytest.mark.parametrize("method", ["POST", "GET"])
@pytest.mark.parametrize("dev_tools", [None, WITH_DOCS])
def test_the_attach_route_is_removed_and_schema_remains_gated(method: str, dev_tools) -> None:
    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        body = {} if method == "POST" else None
        reply = await gateway.call("/daemon/session/attach", method=method, body=body, headers=opened.headers())
        assert (reply.status, reply.json["code"], reply.json["dispatch"]) == (
            404, "METHOD_NOT_FOUND", "not-dispatched",
        )
        if dev_tools is None:
            reply = await gateway.call(SCHEMA_PATH, method=method, body=body, headers=opened.headers())
            assert (reply.status, reply.json["code"]) == (404, "METHOD_NOT_FOUND")

    run_gateway(scenario, dev_tools=dev_tools)


def test_docs_refresh_preserves_the_opener_and_has_the_same_permissions() -> None:
    upstream = FakeUpstream(openapi=SCHEMA)

    async def scenario(gateway: Gateway) -> None:
        opener = await gateway.open()
        docs = Opened(await refresh(gateway, opener))
        assert docs.reply.status == 200
        assert "set-cookie" not in docs.reply.headers and docs.reply.headers["cache-control"] == "no-store"
        for key in ("view", "principal", "catalog", "devTools"):
            assert docs.session[key] == opener.session[key]
        for key in ("generation", "csrf"):
            assert docs.session[key] != opener.session[key]
        for current, other in ((docs, opener), (opener, docs)):
            ready = await gateway.call("/daemon/readyz", headers=current.headers())
            assert ready.status == 200
            schema = await gateway.call(SCHEMA_PATH, headers=current.headers())
            assert schema.status == 200
            forbidden = await gateway.call(
                "/daemon/request/agent.create", method="POST", body={},
                headers=current.headers(csrf=other.session["csrf"]),
            )
            assert (forbidden.status, forbidden.json["code"]) == (403, "CSRF_REJECTED")
            write = await gateway.call("/daemon/request/agent.create", method="POST", body={}, headers=current.headers())
            assert write.status == 200

    run_gateway(scenario, upstream=upstream, dev_tools=WITH_DOCS)


def test_docs_refresh_requires_same_origin_an_empty_body_and_a_live_view() -> None:
    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        wrong_method = await gateway.call("/daemon/session", headers=opened.headers())
        assert (wrong_method.status, wrong_method.json["code"]) == (405, "HTTP_METHOD_NOT_ALLOWED")
        for options, expected in (
            ({"omit_origin": True}, (403, "ORIGIN_REQUIRED")),
            ({"origin": "http://127.0.0.1:9999"}, (403, "ORIGIN_REJECTED")),
            ({"body": {"x": 1}}, (400, "INVALID_REQUEST")),
            ({"headers": {}}, (401, "SESSION_REQUIRED")),
            ({"headers": {"x-mobe-view": "wrong"}}, (401, "SESSION_REQUIRED")),
            ({"headers": {"cookie": "mobe_gui_session=old; mobe_gui_control=old"}}, (401, "SESSION_REQUIRED")),
        ):
            reply = await refresh(gateway, opened, **options)
            assert (reply.status, reply.json["code"]) == expected
            assert {"generation", "csrf"}.isdisjoint(reply.json)
        logout = await gateway.call("/daemon/session/logout", method="POST", body={}, headers=opened.headers())
        assert logout.status == 200
        reply = await refresh(gateway, opened)
        assert (reply.status, reply.json["code"]) == (401, "SESSION_REQUIRED")

    run_gateway(scenario, dev_tools=WITH_DOCS)


def test_the_schema_relay_keeps_the_request_paths_and_no_credential_scheme() -> None:
    upstream = FakeUpstream(openapi=SCHEMA)

    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        reply = await gateway.call(SCHEMA_PATH, headers=opened.headers(), omit_origin=True)
        assert reply.status == 200
        assert reply.headers["cache-control"] == "no-store"
        assert reply.headers["content-type"] == "application/json; charset=utf-8"
        document = reply.json
        assert sorted(document["paths"]) == ["/daemon/request", "/daemon/request/agent.list"]
        assert "security" not in document
        assert "servers" in SCHEMA and "servers" not in document
        assert ENDPOINT not in reply.raw
        assert "securitySchemes" not in document["components"]
        assert document["components"]["schemas"] == SCHEMA["components"]["schemas"]
        assert document["openapi"] == "3.1.0" and document["info"] == SCHEMA["info"]
        for item in document["paths"].values():
            for operation in item.values():
                assert "security" not in operation
        assert "MobeBearer" not in reply.raw and "bearer" not in reply.raw.lower()
        assert UPSTREAM_TOKEN not in reply.raw
        assert UPSTREAM_TOKEN not in json.dumps(dict(reply.headers))
        sent = [request for request in upstream.captured if request.url.path == "/openapi.json"]
        assert len(sent) == 1 and sent[0].method == "GET"
        assert sent[0].headers["authorization"] == f"Bearer {UPSTREAM_TOKEN}"
        assert "cookie" not in sent[0].headers and "x-mobe-view" not in sent[0].headers

    run_gateway(scenario, upstream=upstream, dev_tools=WITH_DOCS)


def test_the_schema_relay_needs_a_live_session_and_get() -> None:
    upstream = FakeUpstream(openapi=SCHEMA)

    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        anonymous = await gateway.call(SCHEMA_PATH)
        assert (anonymous.status, anonymous.json["code"]) == (401, "SESSION_REQUIRED")
        stale = await gateway.call(SCHEMA_PATH, headers={**opened.headers(), "x-mobe-generation": "retired"})
        assert (stale.status, stale.json["code"]) == (401, "SESSION_REQUIRED")
        posted = await gateway.call(SCHEMA_PATH, method="POST", body={}, headers=opened.headers())
        assert (posted.status, posted.json["code"]) == (405, "HTTP_METHOD_NOT_ALLOWED")
        assert [request for request in upstream.captured if request.url.path == "/openapi.json"] == []

    run_gateway(scenario, upstream=upstream, dev_tools=WITH_DOCS)


def test_the_schema_relay_does_not_exist_over_the_contract_mock() -> None:
    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        reply = await gateway.call(SCHEMA_PATH, headers=opened.headers())
        assert (reply.status, reply.json["code"]) == (404, "METHOD_NOT_FOUND")

    run_gateway(
        scenario, config=host_config(driver="contract-mock"), upstream=mock_transport(), dev_tools=WITH_DOCS
    )


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (503, {"code": "DAEMON_RESTORING", "message": "restoring"}, (503, "HTTP_NOT_READY")),
        (401, {"code": "UNAUTHORIZED"}, (502, "UPSTREAM_AUTH_REJECTED")),
        (200, {"openapi": "3.1.0", "paths": []}, (502, "UPSTREAM_INVALID_RESPONSE")),
        (200, {"schemaVersion": 1, "ok": True, "result": {"paths": {}}}, (502, "UPSTREAM_INVALID_RESPONSE")),
    ],
)
def test_the_schema_relay_reports_an_unusable_upstream_answer_as_a_host_failure(
    status: int, body: dict[str, Any], expected: tuple[int, str]
) -> None:
    upstream = FakeUpstream(openapi=body, openapi_status=status)

    async def scenario(gateway: Gateway) -> None:
        opened = await gateway.open()
        reply = await gateway.call(SCHEMA_PATH, headers=opened.headers())
        assert (reply.status, reply.json["code"]) == expected
        assert reply.json["ok"] is False and UPSTREAM_TOKEN not in reply.raw

    run_gateway(scenario, upstream=upstream, dev_tools=WITH_DOCS)
