# Decision record (GUI session host, PR 2b):
# - The corpus contract/gui-session/gui-session.v2.json is the single source
#   the Node host, the client and this host are compared with. These tests read
#   it and compare the host's constants, and live responses of the ASGI app, to
#   it; none of its values is copied here.
# - Error codes are checked from source (ast) because the table is closed: every
#   literal (status, code) pair the host raises must be a pair the corpus lists,
#   and every corpus code must be reachable from the host source.
# - Schema validation uses jsonschema (already a product dependency), Draft 2020-12.
"""The Python host equals the GUI session contract corpus."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest

from mobe.kernel import ipc_errors
from mobe.gui.host import app, config, envelope, session, upstream
from mobe.gui.host.web import devtools
from tests.shell.gui.host.support import EPOCH, GRANT, FakeUpstream, catalog_payload, host_config, ready_payload, run_gateway

ROOT = Path(__file__).resolve().parents[4]
CORPUS: dict[str, Any] = json.loads((ROOT / "contract/gui-session/gui-session.v2.json").read_text())
HOST_SOURCE = ROOT / "src/mobe/gui/host"


def _failure_pairs() -> tuple[set[tuple[int, str]], set[str]]:
    pairs: set[tuple[int, str]] = set()
    strings: set[str] = set()
    for path in HOST_SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]+", node.value):
                strings.add(node.value)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ipc_errors":
                strings.add(getattr(ipc_errors, node.attr))
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "HostFailure" and len(node.args) >= 2:
                status, code = node.args[0], node.args[1]
                if not (isinstance(status, ast.Constant) and isinstance(status.value, int)):
                    continue
                if isinstance(code, ast.Constant) and isinstance(code.value, str):
                    pairs.add((status.value, code.value))
                elif isinstance(code, ast.Attribute) and getattr(code.value, "id", None) == "ipc_errors":
                    pairs.add((status.value, getattr(ipc_errors, code.attr)))
    return pairs, strings


def _corpus_pairs() -> set[tuple[int, str]]:
    return {(status, row["code"]) for row in CORPUS["errors"] for status in row["status"]}


def test_session_open_never_sets_a_cookie() -> None:
    async def scenario(gateway: Any) -> None:
        opened = await gateway.open()
        assert opened.reply.status == 200 and "set-cookie" not in opened.reply.headers

    run_gateway(scenario)


def test_the_limits_and_header_set_equal_the_corpus() -> None:
    limits = CORPUS["limits"]
    assert envelope.MAX_SESSION_BYTES == limits["sessionBodyBytes"]
    assert envelope.MAX_REQUEST_BYTES == limits["methodBodyBytes"]
    assert envelope.MAX_RESPONSE_BYTES == limits["upstreamResponseBytes"]
    assert config.UPSTREAM_REQUEST_SECONDS * 1000 == limits["upstreamTimeoutMilliseconds"]
    assert app.METHOD_NAME.pattern == limits["methodNamePattern"]
    assert dict(envelope.BASE_HEADERS) == CORPUS["headers"]["hostResponseFixed"]
    assert app.SESSION_CONTRACT_HEADER == CORPUS["versioning"]["requestHeader"]
    assert app.HEALTH_PATH == CORPUS["static"]["healthz"]["path"]


def test_the_defaults_and_ranges_equal_the_corpus() -> None:
    defaults = CORPUS["hostDefaults"]
    assert config.DEFAULT_LAUNCH_TTL_MS == defaults["launchGrantTtlMilliseconds"]
    assert [config.MIN_DURATION_MS, config.MAX_DURATION_MS] == defaults["ttlMillisecondsRange"]
    assert session.MAX_SESSIONS_PER_VIEW == CORPUS["lifetime"]["maxSessionsPerView"]
    assert set(config.LOOPBACK_NAMES) == set(CORPUS["origin"]["loopbackHostnames"])
    assert upstream.DISPATCH_VALUES == tuple(CORPUS["envelope"]["dispatchValues"])
    assert set(config.DRIVERS) == {"daemon", "contract-mock"}


@pytest.mark.parametrize("driver,tools", [("daemon", False), ("daemon", True), ("contract-mock", True)])
def test_the_route_paths_and_methods_equal_the_corpus(driver: str, tools: bool) -> None:
    by_id = {route["id"]: route for route in CORPUS["routes"]}
    assert len(by_id) == len(CORPUS["routes"])
    fallback = by_id.pop("daemon.other")
    assert (fallback["path"], fallback["methods"], fallback["emits"]) == (
        "/daemon/{anything else}", ["*"], ["METHOD_NOT_FOUND"],
    )
    flagged = {route_id for route_id, route in by_id.items() if route.get("flag") == "devTools"}
    assert flagged == {"daemon.openapi"}
    enabled = {
        route_id for route_id, route in by_id.items()
        if route_id not in flagged or (tools and route["driver"] == driver)
    }

    async def scenario(gateway: Any) -> None:
        registered = {
            (route.name, route.path, frozenset(route.methods))
            for route in gateway.app.routes if route.path.startswith("/daemon/")
        }
        expected = {
            (route_id, by_id[route_id]["path"], frozenset(by_id[route_id]["methods"]))
            for route_id in enabled
        }
        assert registered == expected
        missing = await gateway.call(fallback["path"].replace("{anything else}", "other"))
        assert (missing.status, missing.json["code"], missing.headers.get("allow")) == (404, "METHOD_NOT_FOUND", None)
        for route_id, route in by_id.items():
            wrong = "GET" if "GET" not in route["methods"] else "DELETE"
            path = route["path"].replace("{method}", "agent.list")
            reply = await gateway.call(path, method=wrong)
            result = (reply.status, reply.json.get("code", ""), reply.headers.get("allow"))
            if route_id in enabled:
                assert result == (405, "HTTP_METHOD_NOT_ALLOWED", ", ".join(route["methods"])), route_id
            else:
                assert result == (404, "METHOD_NOT_FOUND", None), route_id

    run_gateway(scenario, config=host_config(driver=driver), dev_tools=devtools.DevTools() if tools else None)


def test_the_fetch_site_set_equals_the_corpus() -> None:
    accepted = set(CORPUS["origin"]["fetchSiteAccepted"])

    async def scenario(gateway: Any) -> dict[str, int]:
        results: dict[str, int] = {}
        for value in ("same-origin", "none", "same-site", "cross-site", "", "Same-Origin", "None"):
            reply = await gateway.call("/daemon/readyz", headers={"sec-fetch-site": value})
            results[value] = reply.status
        return results

    results = run_gateway(scenario)
    for value, status in results.items():
        refused = status == 403
        assert refused is (value not in accepted), value


def test_only_a_window_going_to_the_entry_page_may_come_from_another_site() -> None:
    rule = CORPUS["origin"]["crossSiteEntryPage"]
    site = {"sec-fetch-site": "cross-site"}
    entry = {**site, "sec-fetch-mode": rule["secFetchMode"], "sec-fetch-dest": rule["secFetchDest"]}

    async def scenario(gateway: Any) -> dict[str, tuple[int, str]]:
        async def ask(path: str = rule["path"], **options: Any) -> tuple[int, str]:
            reply = await gateway.call(path, **{"method": rule["method"], "omit_origin": True, "headers": entry, **options})
            return reply.status, (reply.json or {}).get("code", "")

        return {
            "entry": await ask(),
            "with a query": await ask("/?a=1"),
            "host": await ask(host="localhost:9999"),
            "origin": await ask(omit_origin=False, origin="http://hostile.invalid"),
            "embedded": await ask(headers={**entry, "sec-fetch-dest": "iframe"}),
            "fetched": await ask(headers={**entry, "sec-fetch-mode": "cors", "sec-fetch-dest": "empty"}),
            "bare": await ask(headers=site),
            "same-site": await ask(headers={**entry, "sec-fetch-site": "same-site"}),
            "head": await ask(method="HEAD"),
            "post": await ask(method="POST", body={}),
            "other page": await ask("/chat"),
            "alias": await ask("/%2F"),
            "index": await ask("/index.html"),
            "health": await ask("/__gui/healthz"),
            "daemon": await ask("/daemon/readyz"),
        }

    answers = run_gateway(scenario)
    assert answers.pop("entry") == answers.pop("with a query") == (404, "NOT_FOUND")
    assert answers.pop("host") == (403, "HTTP_HOST_DENIED")
    assert answers.pop("head")[0] == 403
    assert answers == dict.fromkeys(answers, (403, "ORIGIN_REJECTED"))


def test_ordinary_resources_use_methods_not_origin_to_refuse_unadmitted_verbs() -> None:
    rules = CORPUS["origin"]["missingOrigin"]
    assert rules == {"daemonMethods": ["GET"], "ordinaryResources": True, "websocket": False}

    async def scenario(gateway: Any) -> None:
        path = CORPUS["static"]["healthz"]["path"]
        head = await gateway.call(path, method="HEAD", omit_origin=True)
        assert head.status == 200 and head.raw == ""
        options = await gateway.call(path, method="OPTIONS", omit_origin=True)
        assert (options.status, set(options.headers["allow"].split(", "))) == (405, {"GET", "HEAD"})
        denied = await gateway.call("/daemon/session/logout", method="POST", omit_origin=True)
        assert (denied.status, denied.json["code"]) == (403, "ORIGIN_REQUIRED")

    run_gateway(scenario)


def test_the_version_range_and_the_response_value_equal_the_corpus() -> None:
    value = CORPUS["versioning"]["responseValue"]
    assert app.SESSION_CONTRACT == value
    assert CORPUS["sessionContractVersion"] == value["max"]
    assert CORPUS["versioning"]["headerValue"]["wellFormed"] == "^[1-9][0-9]*$"
    assert CORPUS["versioning"]["refusal"]["status"] == 409


def test_every_literal_failure_the_host_raises_is_a_corpus_pair() -> None:
    pairs, _ = _failure_pairs()
    assert pairs - _corpus_pairs() == set()


def test_path_guard_failure_is_in_the_corpus_and_does_not_name_a_method() -> None:
    async def scenario(gateway: Any) -> None:
        status, _, body = await gateway.raw(b"/daemon/request/agent.list/%2E%2e")
        failure = json.loads(body)
        assert (status, failure["code"]) == (404, "NOT_FOUND")
        assert (status, failure["code"]) in _corpus_pairs()
        assert "method" not in failure

    run_gateway(scenario)


def test_logout_authority_change_during_the_body_is_declared() -> None:
    initial = current = host_config()

    async def scenario(gateway: Any) -> None:
        opened = await gateway.open()
        assert opened.reply.status == 200

        async def body():
            nonlocal current
            yield b"{"
            current = replace(initial, endpoint="http://127.0.0.1:8792")
            yield b"}"

        reply = await gateway.client.post("/daemon/session/logout", content=body(), headers={
            **opened.headers(), "origin": gateway.origin, "content-type": "application/json",
        })
        payload = reply.json()
        assert (reply.status_code, payload["code"], payload["dispatch"]) == (409, "GUI_SESSION_CHANGED", "not-dispatched")
        logout = next(route for route in CORPUS["routes"] if route["id"] == "session.logout")
        assert payload["code"] in logout["emits"]
        order = CORPUS["routeCheckOrder"]["session.logout"]
        assert order[:4] == ["method", "authenticate", "csrf", "content-type"]
        assert order[-2:] == ["authority and session re-check", "revoke view"]

    run_gateway(scenario, config=initial, authority=lambda: current)


def test_every_corpus_code_is_reachable_from_the_host_source() -> None:
    _, strings = _failure_pairs()
    missing = {row["code"] for row in CORPUS["errors"]} - strings
    assert missing == set()


def test_an_unexpected_host_failure_may_leave_a_write_unknown() -> None:
    row = next(row for row in CORPUS["errors"] if row["code"] == "HOST_INTERNAL_ERROR")
    assert set(row["dispatch"]) == {"not-dispatched", "unknown"}


def test_every_corpus_error_row_has_a_known_dispatch_value() -> None:
    allowed = set(CORPUS["envelope"]["dispatchValues"])
    for row in CORPUS["errors"]:
        assert set(row["dispatch"]) <= allowed
        assert row["status"] and all(isinstance(status, int) for status in row["status"])


def _validator(name: str) -> jsonschema.Draft202012Validator:
    schema = CORPUS["schemas"][name]
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


@pytest.mark.parametrize(
    ("schema", "example"),
    [
        ("sessionResponse", "sessionResponseReady"),
        ("sessionResponse", "sessionResponseBootstrap"),
        ("sessionStatusResponse", "sessionStatusResponse"),
        ("logoutResponse", "logoutResponse"),
        ("sessionStatusResponse", "evictedSessionStatusResponse"),
        ("hostError", "hostError"),
    ],
)
def test_the_corpus_examples_validate_against_its_own_schemas(schema: str, example: str) -> None:
    assert list(_validator(schema).iter_errors(CORPUS["examples"][example])) == []


@pytest.mark.parametrize("with_hint", [True, False], ids=["with-hints", "legacy"])
def test_backend_hint_response_headers_and_session_schema_match_the_corpus(with_hint: bool) -> None:
    upstream = FakeUpstream()
    hint = {"x-mobe-backend-epoch": EPOCH, "x-mobe-backend-phase": "serving"}

    def handle(request: httpx.Request) -> httpx.Response:
        response = upstream.handle(request)
        response.headers["x-extra-upstream-header"] = "omit"
        if with_hint:
            response.headers.update(hint)
        return response

    async def scenario(gateway: Any) -> None:
        opened = await gateway.open()
        assert opened.reply.status == 200
        assert list(_validator("sessionResponse").iter_errors(opened.session)) == []
        catalog = opened.session["catalog"]
        if with_hint:
            assert catalog["backendPhase"] == "serving"
            broken = {**opened.session, "catalog": {**catalog, "backendPhase": "ready"}}
            assert list(_validator("sessionResponse").iter_errors(broken))
        else:
            assert "backendPhase" not in catalog

        reply = await gateway.call("/daemon/request/agent.list", method="POST", body={}, headers=opened.headers())
        assert reply.status == 200
        allowed = set(CORPUS["envelope"]["relayedResponseHeaders"])
        if not with_hint:
            allowed.difference_update(hint)
        assert set(reply.headers) == allowed | {"content-length"}

    run_gateway(scenario, upstream=httpx.MockTransport(handle))


def test_live_session_status_logout_and_failure_responses_validate_against_the_corpus() -> None:
    async def scenario(gateway: Any) -> dict[str, Any]:
        opened = await gateway.open(headers={"x-mobe-session-contract": "2"})
        status = await gateway.call(
            "/daemon/session/status",
            method="POST",
            body={},
            headers={"x-mobe-view": str(opened.session["view"])},
        )
        denied = await gateway.call("/daemon/readyz", headers={"origin": "http://evil.example"})
        method_denied = await gateway.call(
            "/daemon/request/agent.list", method="POST", body={}, headers={"cookie": "", "x-mobe-view": "v"}
        )
        logout = await gateway.call(
            "/daemon/session/logout", method="POST", body={}, headers=opened.headers()
        )
        return {
            "session": opened.session,
            "status": status.json,
            "denied": denied.json,
            "method": method_denied.json,
            "logout": logout.json,
        }

    live = run_gateway(scenario)
    assert list(_validator("sessionResponse").iter_errors(live["session"])) == []
    assert live["session"]["sessionContract"] == {"version": 2, "min": 2, "max": 2}
    assert list(_validator("sessionStatusResponse").iter_errors(live["status"])) == []
    assert list(_validator("logoutResponse").iter_errors(live["logout"])) == []
    for name in ("denied", "method"):
        assert list(_validator("hostError").iter_errors(live[name])) == []
    assert live["method"]["method"] == "agent.list"


def test_a_bootstrap_session_response_validates_and_carries_the_contract() -> None:
    ownerless = FakeUpstream(
        ready=ready_payload(backend={"available": True, "owner": None, "nodeId": "node", "epoch": "epoch"}),
        catalog=catalog_payload(
            backend={"kind": "gui", "nodeId": "node", "owner": None, "epoch": "epoch"},
            principal={"kind": "local-gui", "owner": None, "actor": None},
        ),
    )

    async def scenario(gateway: Any) -> dict[str, Any]:
        return (await gateway.open()).session

    session_body = run_gateway(scenario, config=host_config(principal=None), upstream=ownerless)
    assert list(_validator("sessionResponse").iter_errors(session_body)) == []
    assert session_body["phase"] == "bootstrap"
    assert GRANT not in json.dumps(session_body)


def test_the_developer_tool_paths_and_the_session_field_equal_the_corpus() -> None:
    section = CORPUS["static"]["developerTools"]
    assert section["flag"] == "devTools" and section["healthzField"] == "devTools"
    assert section["gatedPrefix"].startswith(f"{devtools.TOOL_PREFIX}/*")
    assert devtools.DOCS_PATH in section["withFlag"] and devtools.DOCS_PATH in section["withoutFlag"]
    assert f"{devtools.DOCS_ASSETS_PREFIX}*" in section["withFlag"]
    for name in (devtools.SCRIPT_NAME, *devtools.DOCS_FILES):
        assert name in section["withFlag"][f"{devtools.DOCS_ASSETS_PREFIX}*"]
    assert devtools.VIEW_STORAGE_KEY in section["docsDocumentInput"]
    assert section["sessionField"]["name"] == "devTools"
    assert set(devtools.DevTools().capability("daemon")) == set(section["sessionField"]["value"])


def test_live_developer_responses_validate_against_the_corpus() -> None:
    docs = {name: b"x" for name in devtools.DOCS_FILES}

    async def scenario(gateway: Any) -> dict[str, Any]:
        opened = await gateway.open()
        refreshed = await gateway.call(
            app.SESSION_PATH,
            method="POST",
            body={},
            headers={"x-mobe-view": str(opened.session["view"])},
        )
        refused = await gateway.call(app.SESSION_PATH, method="POST", body={})
        health = await gateway.call(app.HEALTH_PATH)
        return {"session": opened.session, "refreshed": refreshed.json, "refused": refused.json, "health": health.json}

    live = run_gateway(scenario, dev_tools=devtools.DevTools(docs=docs))
    assert list(_validator("sessionResponse").iter_errors(live["session"])) == []
    assert live["session"]["devTools"] == {"apiDocs": True}
    assert list(_validator("sessionResponse").iter_errors(live["refreshed"])) == []
    assert list(_validator("hostError").iter_errors(live["refused"])) == []
    assert set(CORPUS["static"]["healthz"]["requiredFields"]) <= set(live["health"])
    assert live["health"]["devTools"] is True
    broken = {**live["session"], "devTools": {"apiDocs": "yes"}}
    assert list(_validator("sessionResponse").iter_errors(broken)) != []
