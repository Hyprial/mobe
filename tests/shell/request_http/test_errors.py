"""dispatch is a source/stage label; the same code can differ by origin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe import __version__
from mobe.core.edge.api.interface import daemon_catalog as local_catalog
from mobe.kernel import DaemonRequestError, RequestPortError, ipc_errors
from mobe.gui.request.request_http.catalog import build_view
from mobe.gui.request.request_http.config import Budgets, RequestHttpConfig
from mobe.gui.request.request_http.errors import STATUS_BY_CODE, HttpFailure, retryable
from mobe.gui.request.request_http.server import RequestHttpServer

PING = {
    "version": __version__,
    "nodeId": "h01-node",
    "owner": "h01-owner",
    "epoch": "epoch-1",
    "phase": "serving",
}

ROOT = Path(__file__).resolve().parents[3]
NOT_FOUND_WITHOUT_404 = {
    "DEVICE_NOT_FOUND": "also raised for a device that exists but is not an active member",
    "RESOURCE_NOT_FOUND": "a local file named in the parameters is missing, not the addressed object",
    "WORKFLOW_REMOTE_ACTOR_NOT_FOUND": "the borrowed actor is missing, not the addressed workflow or routine",
}


def _server() -> tuple[RequestHttpServer, object]:
    config = RequestHttpConfig(
        socket_path=Path("/tmp/daemon.sock"),
        owner="h01-owner",
        actor="user:h01-owner",
        allowed_hosts=("127.0.0.1",),
        budgets=Budgets(15.0, 5.0, 262144, 8388608, 8, 5.0),
    )
    entries = []
    for entry in local_catalog()["methods"]:
        item = dict(entry)
        item["declared"] = True
        item["state"] = "available" if entry["httpExposed"] else "disabled"
        item["callable"] = item["state"] == "available"
        item["reason"] = None
        entries.append(item)
    view = build_view(
        PING,
        {
            "schemaVersion": 1,
            "catalogVersion": "1",
            "epoch": "epoch-1",
            "packageVersion": __version__,
            "methods": entries,
        },
        socket_path="/tmp/daemon.sock",
        local_entries=local_catalog()["methods"],
    )
    server = RequestHttpServer(config, request_once=lambda *a, **k: None)
    server._view = view
    server._startup_declaration = view.declaration_digest
    server._startup_http = view.http_contract_digest
    return server, view.routes["conversations.history"]


def test_local_schema_refusal_is_not_dispatched() -> None:
    failure = HttpFailure("INVALID_ARGUMENT", "bad field")
    assert (failure.status, failure.dispatch, failure.outcome_unknown) == (400, "not-dispatched", False)


def test_retry_permit_is_a_closed_set() -> None:
    assert retryable("HTTP_BUSY") and retryable("IPC_TIMEOUT")
    assert not retryable("CATALOG_STALE")
    assert not retryable("INVALID_ARGUMENT")


def test_daemon_declared_error_is_dispatched() -> None:
    server, route = _server()
    envelope = server._daemon_failure(
        RequestPortError("INVALID_ARGUMENT", "declared"), route, "http-1", "conversations.history"
    )
    assert envelope.status == 400
    assert envelope.payload["dispatch"] == "dispatched"
    assert envelope.payload["code"] == "INVALID_ARGUMENT"


@pytest.mark.parametrize("method", ["feed.blocks.ref.resolve", "feed.blocks.get", "conversations.history"])
def test_removed_group_is_a_dispatched_permission_refusal(method):
    server, _ = _server()
    data = {"conversationId": "g.5nwm5tv7i6fkxiryphjufinzvu", "reason": "removed"}
    error = RequestPortError(ipc_errors.CONVERSATION_NOT_MEMBER, "removed", data)
    envelope = server._daemon_failure(error, server._view.routes[method], "http-removed", method)
    assert envelope.payload["code"] == ipc_errors.CONVERSATION_NOT_MEMBER
    assert envelope.payload["data"] == data
    assert envelope.payload["dispatch"] == "dispatched"
    assert envelope.status == 403


def test_retired_session_source_is_unknown_but_caller_authorization_is_still_refused() -> None:
    server, route = _server()
    retired = server._daemon_failure(
        RequestPortError("INVALID_SESSION_SOURCE", "historical response"),
        route, "http-1", "conversations.history",
    )
    assert (retired.status, retired.payload["code"], retired.payload["dispatch"]) == (
        500, "DAEMON_ERROR", "unknown",
    )
    refused = server._daemon_failure(
        RequestPortError(ipc_errors.SENDER_NOT_AUTHENTICATED, "sender was not authenticated"),
        route, "http-2", "conversations.history",
    )
    assert (refused.status, refused.payload["code"], refused.payload["dispatch"]) == (
        403, ipc_errors.SENDER_NOT_AUTHENTICATED, "dispatched",
    )


def test_daemon_not_ready_is_dispatched_but_restore_is_not() -> None:
    server, route = _server()
    ready = server._daemon_failure(
        RequestPortError(ipc_errors.DAEMON_NOT_READY, "not wired"), route, "http-1", "conversations.history"
    )
    assert (ready.status, ready.payload["dispatch"]) == (503, "dispatched")
    restoring = server._daemon_failure(
        ipc_errors.DaemonRestoringError("restoring"), route, "http-1", "conversations.history"
    )
    assert (restoring.status, restoring.payload["dispatch"]) == (503, "not-dispatched")


def test_missing_adapter_keeps_domain_404_and_dispatched_stage() -> None:
    server, _ = _server()
    route = server._view.routes["adapter.status"]
    missing = server._daemon_failure(
        RequestPortError(ipc_errors.ADAPTER_NOT_FOUND, "not configured"),
        route, "http-1", "adapter.status",
    )
    assert (missing.status, missing.payload["code"], missing.payload["dispatch"]) == (
        404, ipc_errors.ADAPTER_NOT_FOUND, "dispatched",
    )


@pytest.mark.parametrize(
    ("failure", "code", "status", "dispatch"),
    [
        (RequestPortError("MEMBERSHIP_NOT_INITIALIZED", "offline"), "MEMBERSHIP_NOT_INITIALIZED", 500, "dispatched"),
        (RequestPortError(ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, "timeout"),
         ipc_errors.MEMBERSHIP_SIDECAR_TIMEOUT, 500, "dispatched"),
        (ipc_errors.DaemonRestoringError("restoring"), "DAEMON_RESTORING", 503, "not-dispatched"),
        (ipc_errors.DaemonUnavailableError("offline", before_send=True), "DAEMON_UNAVAILABLE", 503, "not-dispatched"),
        (RequestPortError("ACCOUNT_REQUIRED", "login"), "HTTP_NOT_READY", 503, "not-dispatched"),
    ],
)
def test_invite_readiness_preserves_dispatch(failure, code, status, dispatch) -> None:
    server, _ = _server()
    route = server._view.routes["org.invite"]
    envelope = server._daemon_failure(failure, route, "http-1", "org.invite")
    assert (envelope.status, envelope.payload["code"], envelope.payload["dispatch"]) == (status, code, dispatch)


@pytest.mark.parametrize("method", ["org.request_policy.set", "org.invite"])
def test_mailbox_limit_is_a_definite_refusal_not_an_unknown_operation(method: str) -> None:
    server, _ = _server()
    route = server._view.routes[method]
    envelope = server._daemon_failure(
        RequestPortError("ORG_MAILBOX_LIMIT_REACHED", "private details"), route, "http-1", method,
    )
    assert (envelope.status, envelope.payload["code"], envelope.payload["dispatch"]) == (
        409, "ORG_MAILBOX_LIMIT_REACHED", "dispatched",
    )
    assert "private details" not in envelope.payload["message"]
    assert not retryable("ORG_MAILBOX_LIMIT_REACHED")
    rate = server._daemon_failure(
        RequestPortError("RATE_LIMITED", "private details", {"retryAfterMs": 12810}), route, "http-1", method,
    )
    assert rate.payload["code"] == "RATE_LIMITED" and rate.payload["data"] == {"retryAfterMs": 12810}


@pytest.mark.parametrize(
    ("code", "status", "data"),
    [
        (ipc_errors.AGENT_NOT_ON_THIS_DEVICE, 409, {"deviceId": "other-device"}),
        (ipc_errors.AGENT_NOT_ON_THIS_DEVICE, 409, None),
        (ipc_errors.ORG_SPACE_NOT_JOINED, 500, None),
        (ipc_errors.SERVICE_UNAVAILABLE, 500, {"retryable": True}),
    ],
)
def test_agent_org_refusal_preserves_dispatch_and_data(code, status, data) -> None:
    server, _ = _server()
    method = "agent.org.remove"
    envelope = server._daemon_failure(
        RequestPortError(code, "private details", data), server._view.routes[method], "http-1", method,
    )
    assert (envelope.status, envelope.payload["code"], envelope.payload["dispatch"]) == (
        status, code, "dispatched",
    )
    assert envelope.payload.get("data") == data


@pytest.mark.parametrize("method", ["org.join", "org.invite"])
def test_org_actor_timeout_preserves_data_and_reports_unknown_operation_outcome(method: str) -> None:
    server, _ = _server()
    route = server._view.routes[method]
    envelope = server._daemon_failure(
        RequestPortError("ORG_ACTOR_TIMEOUT", "private details", {"timeoutSeconds": 30.0}),
        route, "http-1", method,
    )
    assert (envelope.status, envelope.payload["code"], envelope.payload["dispatch"]) == (
        504, "ORG_ACTOR_TIMEOUT", "dispatched",
    )
    assert envelope.payload["data"] == {"timeoutSeconds": 30.0}
    assert "outcome is unknown" in envelope.payload["message"]
    assert "private details" not in envelope.payload["message"]
    assert not retryable("ORG_ACTOR_TIMEOUT")


def test_timeout_and_unknown_daemon_error_are_unknown() -> None:
    server, route = _server()
    timeout = server._daemon_failure(
        ipc_errors.IpcTimeoutError("timeout"), route, "http-1", "conversations.history"
    )
    assert (timeout.status, timeout.payload["dispatch"]) == (504, "unknown")
    unknown = server._daemon_failure(
        RequestPortError("SOMETHING_NEW", "unknown"), route, "http-1", "conversations.history"
    )
    assert unknown.payload["code"] == "DAEMON_ERROR"
    assert unknown.payload["dispatch"] == "unknown"
    declared_error = server._daemon_failure(
        DaemonRequestError("DAEMON_ERROR", "x"), route, "http-1", "conversations.history"
    )
    assert (declared_error.status, declared_error.payload["dispatch"]) == (500, "unknown")


def test_declared_error_data_must_match_its_schema() -> None:
    server, route = _server()
    accepted = server._daemon_failure(
        RequestPortError("INVALID_ARGUMENT", "x", {"sender": "agent:a:b:c"}),
        route,
        "http-1",
        "conversations.history",
    )
    assert accepted.payload["data"] == {"sender": "agent:a:b:c"}
    dropped = server._daemon_failure(
        RequestPortError("INVALID_ARGUMENT", "x", {"claimedIdentity": "secret"}),
        route,
        "http-1",
        "conversations.history",
    )
    assert "data" not in dropped.payload


def _declared_not_found() -> set[str]:
    return {error["code"] for method in local_catalog()["methods"] for error in method["errors"]
            if error["code"].endswith("NOT_FOUND")}


def test_every_declared_not_found_code_answers_404_or_has_a_reason() -> None:
    declared = _declared_not_found()
    assert "TARGET_NOT_FOUND" in declared
    assert {code for code in declared if STATUS_BY_CODE.get(code) != 404} == set(NOT_FOUND_WITHOUT_404)


@pytest.mark.parametrize(("path", "key"), [
    ("contract/http-request/http-contract.v1.json", "statusByCode"),
    ("contract/daemon-request/http-envelope.schema.json", "x-mobe-status-by-code"),
])
def test_published_tables_answer_404_for_the_same_codes(path: str, key: str) -> None:
    published = json.loads((ROOT / path).read_text(encoding="utf-8"))[key]
    assert {code for code, status in published.items() if status == 404} == {
        code for code, status in STATUS_BY_CODE.items() if status == 404}


def test_missing_model_is_a_dispatched_404_that_is_not_retryable() -> None:
    server, _ = _server()
    route = server._view.routes["agent.start"]
    envelope = server._daemon_failure(
        DaemonRequestError(ipc_errors.TARGET_NOT_FOUND, "no such model"), route, "http-404", "agent.start")
    assert (envelope.status, envelope.payload["code"]) == (404, "TARGET_NOT_FOUND")
    assert envelope.payload["dispatch"] == "dispatched"
    assert not retryable(ipc_errors.TARGET_NOT_FOUND)
