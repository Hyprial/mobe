# Decision record (B6d standalone verification, 2026-12-12):
# - Verifies the strict worker_relay builder standalone against the available
#   inner METHOD_REGISTRY bindings, verifies missing allowlisted declarations
#   fail assembly loudly with MethodSpecError, verifies raw WorkerChannelError
#   preservation, and exercises real isolated DaemonApplication and
#   BoundWorkerRelay fixtures while test_declarations.py remains pointed at
#   the serving METHOD_REGISTRY.
"""Standalone builder, schema-union, and real-fixture tests for worker_relay."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY, MethodRegistry
from mobe.core.edge.api.request_catalog.worker_relay import (
    RELAY_METHOD,
    _handle_worker_channel_request,
    build_worker_relay_binding,
    build_worker_relay_spec,
)
from mobe.kernel import (
    DaemonRequestError,
    MethodError,
    MethodSpec,
    MethodSpecError,
    SchemaValidator,
    WORKER_CHANNEL_METHODS,
    WorkerChannelError,
    export_catalog,
    export_openapi,
    ipc_errors,
    validate_method_spec,
)
from tests.daemon.application.transport.channel.support import (
    FakeInbox,
    _StubPresence,
    _close_application_domains as _close_application_domains,
    application,
    official_address,
    pending_message,
    register_member,
)
from tests.daemon.workers.test_worker_relay import (
    frame as socket_frame,
    isolated as isolated,
    request as socket_request,
)

from .support import (
    DEFAULT_ACTOR,
    DEFAULT_EPOCH,
    DEFAULT_SESSION,
    ENVELOPE_FIELDS,
    EXPECTED_ALLOWED_METHODS,
    MINIMAL_CHECK_SCENARIO,
    MINIMAL_ROUTINE_YAML,
    MINIMAL_VISIBILITY_SCENARIO,
    OTHER_ACTOR,
    REACHABLE_INNER_ERRORS,
    RELAY_OWN_ERRORS,
    RelayProxyApp,
    envelope,
    expected_send_idempotency_key,
    inner_frame,
    sample_inner_params,
    sample_inner_result,
    send_response,
)

def _current_inner_bindings() -> tuple[Any, ...]:
    return tuple(
        METHOD_REGISTRY.get(name)
        for name in METHOD_REGISTRY.names
        if name != RELAY_METHOD
    )


def _standalone_full_registry() -> MethodRegistry:
    inner = _current_inner_bindings()
    relay_binding = build_worker_relay_binding(inner, WORKER_CHANNEL_METHODS)
    return MethodRegistry.from_bindings((*inner, relay_binding))


def _inbox_message(recipient: str, sender: str, message_id: str) -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id="conv-standalone-1",
        sender=sender,
        recipient=recipient,
        payload=json.dumps({"message": "standalone body", "summary": "brief"}).encode(),
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=int(time.time() * 1000),
    )


def test_standalone_builder_verifies_available_inner_specs_catalog_and_openapi() -> None:
    """Confirm drafted binding passes full verify, catalog, and OpenAPI projection."""

    inner = _current_inner_bindings()
    spec, handler = build_worker_relay_binding(inner, WORKER_CHANNEL_METHODS)
    assert handler is _handle_worker_channel_request
    validate_method_spec(spec, metaschema=True)

    registry = MethodRegistry.from_bindings((*inner, (spec, handler)))
    registry.verify()
    catalog = export_catalog(registry.specs, metaschema=True)
    openapi = export_openapi(registry.specs)

    assert RELAY_METHOD in registry.names
    assert any(entry["name"] == RELAY_METHOD for entry in catalog["methods"])
    assert any(entry["name"] == RELAY_METHOD for entry in openapi["x-mobe-methods"])
    assert f"/daemon/request/{RELAY_METHOD}" not in openapi["paths"]

    assert spec.name == RELAY_METHOD
    assert spec.owner == "daemon.sessions"
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is True
    assert spec.retry == "never"
    assert spec.idempotency is not None
    assert spec.idempotency.mode == "never"
    assert spec.audience == ("bound-agent", "internal")
    assert set(spec.params_schema["properties"]) == ENVELOPE_FIELDS
    assert set(spec.params_schema["required"]) == ENVELOPE_FIELDS
    assert spec.params_schema["additionalProperties"] is False
    assert spec.result_schema["type"] == "object"
    assert "required" not in spec.result_schema

    declared_codes = {error.code for error in spec.errors}
    assert RELAY_OWN_ERRORS <= declared_codes
    assert REACHABLE_INNER_ERRORS <= declared_codes


def test_builder_treats_missing_allowlisted_specs_and_bad_allowlists_as_errors() -> (
    None
):
    """Confirm missing inner specs, recursive relay, and empty allowlists fail assembly."""

    inner = _current_inner_bindings()
    pruned_inner = tuple(
        entry
        for entry in inner
        if entry.spec.name not in {"workflow.complete", "workflow.fail"}
    )
    with pytest.raises(MethodSpecError) as missing_pruned:
        build_worker_relay_spec(pruned_inner, WORKER_CHANNEL_METHODS)
    assert "workflow.complete" in str(missing_pruned.value)
    assert "workflow.fail" in str(missing_pruned.value)

    with pytest.raises(MethodSpecError, match="recursive"):
        build_worker_relay_spec(inner, frozenset({*WORKER_CHANNEL_METHODS, RELAY_METHOD}))

    with pytest.raises(MethodSpecError, match="empty"):
        build_worker_relay_spec(inner, ())


def test_error_data_schemas_reuse_equal_shapes_and_union_distinct_shapes() -> None:
    """Verify verbatim reuse for equal shapes and compatible anyOf union when distinct."""

    inner = _current_inner_bindings()
    spec = build_worker_relay_spec(inner, WORKER_CHANNEL_METHODS)
    by_code = {error.code: error for error in spec.errors}

    retired_inner = {
        e.code: e for e in METHOD_REGISTRY.get("message.ack").spec.errors
    }[ipc_errors.AGENT_ADDRESS_RETIRED]
    assert by_code[ipc_errors.AGENT_ADDRESS_RETIRED].data_schema == retired_inner.data_schema
    assert "anyOf" not in by_code[ipc_errors.AGENT_ADDRESS_RETIRED].data_schema

    body_inner = {
        e.code: e for e in METHOD_REGISTRY.get("message.read_body").spec.errors
    }[ipc_errors.MESSAGE_BODY_UNAVAILABLE]
    assert by_code[ipc_errors.MESSAGE_BODY_UNAVAILABLE].data_schema == body_inner.data_schema
    assert "anyOf" not in by_code[ipc_errors.MESSAGE_BODY_UNAVAILABLE].data_schema

    summary_schema = by_code[ipc_errors.SUMMARY_REQUIRED].data_schema
    assert summary_schema is not None
    assert "anyOf" in summary_schema
    summary_validator = SchemaValidator(dict(summary_schema))
    assert summary_validator.is_valid(
        {"field": "summary", "reason": "missing", "maxBytes": 512}
    )
    assert summary_validator.is_valid({"summaryBytes": 600, "maxBytes": 512})
    assert not summary_validator.is_valid({"unexpected": True})

    target_schema = by_code[ipc_errors.TARGET_UNRESOLVED].data_schema
    assert target_schema is not None
    assert "anyOf" in target_schema
    target_validator = SchemaValidator(dict(target_schema))
    assert target_validator.is_valid({"target": OTHER_ACTOR})
    assert target_validator.is_valid({"target": OTHER_ACTOR, "messageId": "m-1"})
    assert not target_validator.is_valid({"messageId": "m-1"})

    ambiguous_schema = by_code[ipc_errors.AMBIGUOUS_TARGET].data_schema
    assert ambiguous_schema is not None
    assert "anyOf" in ambiguous_schema
    ambiguous_validator = SchemaValidator(dict(ambiguous_schema))
    assert ambiguous_validator.is_valid({"target": OTHER_ACTOR, "candidates": [OTHER_ACTOR]})
    assert ambiguous_validator.is_valid(
        {"alias": "bob", "kind": "agent", "candidates": [OTHER_ACTOR]}
    )
    assert not ambiguous_validator.is_valid({"extra": 1})


def test_union_builder_rejects_ref_or_defs_constructs() -> None:
    """Confirm $ref/$defs union guard fails loud with MethodSpecError."""

    obj = {"type": "object", "properties": {}, "additionalProperties": False}
    ref_spec = MethodSpec(
        name="identity.whoami",
        owner="daemon.identity",
        params_schema=obj,
        result_schema=obj,
        errors=(
            MethodError(
                ipc_errors.INVALID_ARGUMENT,
                {
                    "type": "object",
                    "$defs": {"text": {"type": "string"}},
                    "properties": {"field": {"$ref": "#/$defs/text"}},
                    "additionalProperties": False,
                },
            ),
        ),
    )
    other_spec = MethodSpec(
        name="targets",
        owner="daemon.messaging.directory",
        params_schema=obj,
        result_schema=obj,
        errors=(
            MethodError(
                ipc_errors.INVALID_ARGUMENT,
                {
                    "type": "object",
                    "properties": {"other": {"type": "string"}},
                    "additionalProperties": False,
                },
            ),
        ),
    )
    with pytest.raises(MethodSpecError, match="unsupported keyword"):
        build_worker_relay_spec(
            (ref_spec, other_spec),
            ("identity.whoami", "targets"),
        )


@pytest.mark.parametrize("inner_method", sorted(EXPECTED_ALLOWED_METHODS))
@pytest.mark.parametrize("outer_origin", [None, "ipc", "adapter"])
def test_standalone_invoke_validates_all_fifteen_methods_and_injects_worker_origin(
    inner_method: str, outer_origin: str | None
) -> None:
    """Verify all 15 allowed methods pass standalone registry invoke with origin='worker'."""

    registry = _standalone_full_registry()
    params = sample_inner_params(inner_method)
    expected_result = sample_inner_result(inner_method)
    app = RelayProxyApp(inner_callback=lambda _m, _p, _o: expected_result)
    outer = envelope(inner_frame(inner_method, params, request_id="req-standalone-1"))

    actual = registry.invoke(
        app,
        RELAY_METHOD,
        outer,
        trusted_message_origin=outer_origin,
    )

    assert actual == expected_result
    expected_forwarded = {
        **params,
        "actor": DEFAULT_ACTOR,
        "sessionRef": DEFAULT_SESSION,
    }
    if inner_method == "message.send":
        expected_forwarded["idempotencyKey"] = expected_send_idempotency_key(
            DEFAULT_ACTOR, DEFAULT_SESSION, DEFAULT_EPOCH, "req-standalone-1"
        )
    assert app.calls == [(inner_method, expected_forwarded, "worker")]


@pytest.mark.parametrize(
    ("code", "data"),
    [
        (ipc_errors.ROUTINE_SCHEMA_ERROR, None),
        (ipc_errors.VISIBILITY_ERROR, None),
        (ipc_errors.ENFORCEMENT_ERROR, None),
        (ipc_errors.WORKFLOW_UNAVAILABLE, None),
        ("WORKFLOW_OUTPUT_INVALID", None),
        ("PAC_PRINCIPAL_UNVERIFIED", {"cause": ipc_errors.CALLER_NOT_AUTHORIZED}),
        (
            "PAC_FLAG_NOT_OWNER",
            {"nodeId": "n-1", "owner": OTHER_ACTOR, "actor": DEFAULT_ACTOR},
        ),
        ("PAC_EXPANSION_INVALID", {"field": "expansion", "reason": "required"}),
        (
            ipc_errors.SUMMARY_REQUIRED,
            {"field": "summary", "reason": "missing", "maxBytes": 512},
        ),
        (
            ipc_errors.SUMMARY_REQUIRED,
            {"summaryBytes": 600, "maxBytes": 512},
        ),
        (ipc_errors.TARGET_UNRESOLVED, {"target": OTHER_ACTOR}),
        (ipc_errors.TARGET_UNRESOLVED, {"target": OTHER_ACTOR, "messageId": "m-1"}),
        (ipc_errors.TARGET_IS_NODE, {"target": "node-1"}),
        (ipc_errors.MESSAGE_BODY_UNAVAILABLE, {"messageId": "message-1"}),
        (
            ipc_errors.CONVERSATION_NOT_FOUND,
            {"conversationId": "g.unknowngroupaaaaaaaaaaaaaa"},
        ),
        (
            ipc_errors.CONVERSATION_NOT_MEMBER,
            {"conversationId": "g.groupexampleaaaaaaaaaaaaaa"},
        ),
        (
            ipc_errors.SENDER_NOT_AUTHENTICATED,
            {"claimedIdentity": DEFAULT_ACTOR},
        ),
        (
            ipc_errors.AGENT_ADDRESS_RETIRED,
            {
                "target": DEFAULT_ACTOR,
                "address": "agent:op:node-1:a.abcdefghijklmnopqrstuvwxyz",
                "agentId": "a.abcdefghijklmnopqrstuvwxyz",
            },
        ),
    ],
)
def test_standalone_invoke_retains_declared_inner_errors_and_data(
    code: str, data: dict[str, Any] | None
) -> None:
    """Confirm declared inner errors and payloads pass through without folding."""

    registry = _standalone_full_registry()

    def raise_inner(_m: str, _p: dict[str, Any], _o: str | None) -> Any:
        raise DaemonRequestError(code, "inner refusal", data)

    app = RelayProxyApp(inner_callback=raise_inner)
    with pytest.raises(DaemonRequestError) as caught:
        registry.invoke(
            app,
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami")),
            trusted_message_origin="ipc",
        )

    assert caught.value.code == code
    assert str(caught.value) == "inner refusal"
    assert caught.value.data == data


def test_standalone_invoke_folds_undeclared_error_bad_data_and_non_object_result() -> (
    None
):
    """Confirm registry validation folds undeclared errors, bad data, and non-objects."""

    registry = _standalone_full_registry()
    secret_marker = "standalone-secret-marker-91b2"

    def raise_undeclared(_m: str, _p: dict[str, Any], _o: str | None) -> Any:
        raise DaemonRequestError("SYNTHETIC_UNDECLARED_CODE", secret_marker)

    with pytest.raises(DaemonRequestError) as undeclared:
        registry.invoke(
            RelayProxyApp(inner_callback=raise_undeclared),
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami")),
        )
    assert undeclared.value.code == ipc_errors.DAEMON_ERROR
    assert secret_marker not in str(undeclared.value)

    def raise_bad_data(_m: str, _p: dict[str, Any], _o: str | None) -> Any:
        raise DaemonRequestError(
            ipc_errors.MESSAGE_BODY_UNAVAILABLE,
            "bad data shape",
            {"unexpected": secret_marker},
        )

    with pytest.raises(DaemonRequestError) as bad_data:
        registry.invoke(
            RelayProxyApp(inner_callback=raise_bad_data),
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami")),
        )
    assert bad_data.value.code == ipc_errors.DAEMON_ERROR
    assert secret_marker not in str(bad_data.value)

    for non_object in ([secret_marker], secret_marker, None):
        with pytest.raises(DaemonRequestError) as bad_result:
            registry.invoke(
                RelayProxyApp(inner_callback=lambda _m, _p, _o, val=non_object: val),
                RELAY_METHOD,
                envelope(inner_frame("identity.whoami")),
            )
        assert bad_result.value.code == ipc_errors.DAEMON_ERROR
        assert secret_marker not in str(bad_result.value)


def test_standalone_invoke_preserves_raw_worker_channel_error_and_fence_order() -> None:
    """Confirm raw WorkerChannelError escapes intact and fence order stays unchanged."""

    registry = _standalone_full_registry()
    app = RelayProxyApp()

    nested = envelope(
        inner_frame(RELAY_METHOD, envelope(inner_frame("identity.whoami"))),
        daemon_epoch="wrong-epoch",
    )
    with pytest.raises(WorkerChannelError) as recursive:
        registry.invoke(app, RELAY_METHOD, nested, trusted_message_origin="worker")
    assert type(recursive.value) is WorkerChannelError
    assert recursive.value.code == ipc_errors.METHOD_NOT_FOUND
    assert str(recursive.value) == "Method unavailable on the worker channel"
    assert app.calls == []
    assert app.fence_calls == []

    with pytest.raises(WorkerChannelError) as bad_actor:
        registry.invoke(
            app,
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami"), actor="not-an-agent"),
        )
    assert type(bad_actor.value) is WorkerChannelError
    assert bad_actor.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(bad_actor.value) == "A canonical agent actor is required"

    with pytest.raises(WorkerChannelError) as mismatch:
        registry.invoke(
            app,
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami", {"actor": OTHER_ACTOR})),
        )
    assert type(mismatch.value) is WorkerChannelError
    assert mismatch.value.code == ipc_errors.CALLER_NOT_AUTHORIZED
    assert str(mismatch.value) == "Worker identity does not match channel"

    with pytest.raises(DaemonRequestError) as bad_envelope:
        registry.invoke(
            app,
            RELAY_METHOD,
            {**envelope(inner_frame("identity.whoami")), "extra": True},
        )
    assert bad_envelope.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(bad_envelope.value) == "Invalid worker envelope"
    assert bad_envelope.value.data is None

    with pytest.raises(DaemonRequestError) as stale:
        registry.invoke(
            app,
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami"), daemon_epoch="wrong-epoch"),
        )
    assert stale.value.code == ipc_errors.STALE_SESSION
    assert str(stale.value) == "Worker channel binding expired"
    assert app.calls == []


def test_real_isolated_daemon_and_relay_through_standalone_registry(
    isolated: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise real DaemonApplication and BoundWorkerRelay via standalone invoke."""

    _, app, relay, binding = isolated
    registry = _standalone_full_registry()
    real_handle = app.handle

    def registry_dispatched_handle(
        method: str,
        params: dict[str, Any],
        *,
        _trusted_message_origin: str | None = None,
    ) -> Any:
        if method == RELAY_METHOD and app._restore_done.is_set():
            return registry.invoke(
                app,
                method,
                params,
                trusted_message_origin=_trusted_message_origin,
            )
        return real_handle(
            method, params, _trusted_message_origin=_trusted_message_origin
        )

    monkeypatch.setattr(app, "handle", registry_dispatched_handle)
    monkeypatch.setattr(app, "_presence", _StubPresence())

    bob = app.agents.get("bob").uri
    app._inbox.receive(_inbox_message(binding.actor, bob, "m-s-read"))
    app._inbox.receive(_inbox_message(binding.actor, bob, "m-s-reply"))

    cases: list[tuple[str, dict[str, Any], set[str]]] = [
        ("identity.whoami", {}, {"ok", "actor", "sessionRegistered", "daemonEpoch"}),
        ("targets", {"kind": "agent"}, {"targets"}),
        ("routine.plan", {"yaml": MINIMAL_ROUTINE_YAML, "label": "p.yaml"}, {"plan"}),
        (
            "agent.grant.check",
            {"scenario": dict(MINIMAL_CHECK_SCENARIO)},
            {"allowed", "reason", "capability"},
        ),
        (
            "agent.grant.visibility",
            {"scenario": dict(MINIMAL_VISIBILITY_SCENARIO)},
            {"caller", "decisions", "visible"},
        ),
        ("message.pending.list", {"fetched": False}, {"ok", "messages", "daemonEpoch"}),
        ("message.pending.batch", {}, {"ok", "format", "cursor", "items", "delivery"}),
        ("message.read_body", {"messageId": "m-s-read"}, {"ok", "messageId", "message"}),
        ("message.settle_hint", {"messageId": "m-s-read"}, {"ok", "messageId", "hint"}),
        ("message.ack", {"messageId": "m-s-read"}, {"ok", "messageId", "acknowledged"}),
        (
            "message.send",
            {"to": [bob], "summary": "standalone", "message": "hello"},
            {"ok", "actingPrincipal", "operationId", "deliveries"},
        ),
        (
            "message.reply",
            {"messageId": "m-s-reply", "summary": "brief", "message": "reply"},
            {"ok", "messageId", "replyMessageId", "replied"},
        ),
        ("progress.list", {}, {"ok", "events", "daemonEpoch"}),
    ]

    try:
        for index, (method, params, required_keys) in enumerate(cases):
            inner = socket_frame(method, params, request_id=f"s-in-{index}")
            direct = socket_request(
                app.socket_path,
                socket_frame(
                    RELAY_METHOD, binding.envelope(inner), request_id=f"s-out-{index}"
                ),
            )
            assert "result" in direct, (method, direct)
            assert required_keys <= set(direct["result"]), (method, direct)

            if method not in {"message.ack", "message.reply"}:
                relayed = socket_request(relay.socket_path, inner)
                assert "result" in relayed, (method, relayed)
                assert required_keys <= set(relayed["result"]), (method, relayed)

        summary_inner = socket_frame(
            "message.send",
            {"to": [bob], "message": "no summary"},
            request_id="s-err-summary",
        )
        direct_summary = socket_request(
            app.socket_path,
            socket_frame(RELAY_METHOD, binding.envelope(summary_inner), request_id="s-d1"),
        )
        assert direct_summary["error"]["code"] == ipc_errors.SUMMARY_REQUIRED
        assert direct_summary["error"]["data"] == {
            "field": "summary",
            "reason": "missing",
            "maxBytes": 512,
        }
        relayed_summary = socket_request(relay.socket_path, summary_inner)
        assert relayed_summary["error"] == {
            "code": ipc_errors.SUMMARY_REQUIRED,
            "message": "Worker channel request failed",
        }

        disallowed_inner = socket_frame("orgfs.read", {}, request_id="s-err-disallowed")
        direct_disallowed = socket_request(
            app.socket_path,
            socket_frame(
                RELAY_METHOD, binding.envelope(disallowed_inner), request_id="s-d-dis"
            ),
        )
        assert direct_disallowed["error"] == {
            "code": ipc_errors.METHOD_NOT_FOUND,
            "message": "Method unavailable on the worker channel",
        }

        wf_inner = socket_frame(
            "workflow.complete",
            {
                "graphId": "g-1",
                "nodeId": "n-1",
                "requestId": "req-1",
                "reasonRef": "done",
            },
            request_id="s-err-wf",
        )
        direct_wf = socket_request(
            app.socket_path,
            socket_frame(RELAY_METHOD, binding.envelope(wf_inner), request_id="s-d2"),
        )
        assert direct_wf["error"]["code"] == ipc_errors.WORKFLOW_UNAVAILABLE
        assert "data" not in direct_wf["error"]

        monkeypatch.setattr(app, "_workflow_service", object())
        bad_output = socket_frame(
            "workflow.fail",
            {
                "graphId": "g-1",
                "nodeId": "n-1",
                "requestId": "req-2",
                "reasonRef": "failed",
                "outputText": 12345,
            },
            request_id="s-err-wf-out",
        )
        direct_bad_output = socket_request(
            app.socket_path,
            socket_frame(RELAY_METHOD, binding.envelope(bad_output), request_id="s-d3"),
        )
        assert direct_bad_output["error"]["code"] == "WORKFLOW_OUTPUT_INVALID"
        relayed_bad_output = socket_request(relay.socket_path, bad_output)
        assert relayed_bad_output["error"] == {
            "code": ipc_errors.DAEMON_ERROR,
            "message": "Worker channel request failed",
        }
    finally:
        if app._orgfs_runtime is not None:
            app._orgfs_runtime.close()
            app._orgfs_runtime = None


def test_real_application_restore_and_retired_session_via_standalone_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirm restore gate and retired-session fence work via standalone invoke."""

    app = application(tmp_path, FakeInbox(pending_message()))
    register_member(app, "alice", "session-1")
    actor = official_address(app, "alice")
    agent = app.agents.get("alice")
    assert agent is not None
    registry = _standalone_full_registry()
    real_handle = app.handle

    def registry_dispatched_handle(
        method: str,
        params: dict[str, Any],
        *,
        _trusted_message_origin: str | None = None,
    ) -> Any:
        if method == RELAY_METHOD and app._restore_done.is_set():
            return registry.invoke(
                app,
                method,
                params,
                trusted_message_origin=_trusted_message_origin,
            )
        return real_handle(
            method, params, _trusted_message_origin=_trusted_message_origin
        )

    monkeypatch.setattr(app, "handle", registry_dispatched_handle)
    valid_env = envelope(
        inner_frame("identity.whoami"),
        actor=actor,
        session_ref="session-1",
        daemon_epoch=app.epoch,
    )

    ok_wire = send_response(app, RELAY_METHOD, valid_env, request_id="s-ok")
    assert ok_wire["result"]["actor"] == actor

    app._restore_done.clear()
    try:
        restoring = send_response(app, RELAY_METHOD, valid_env, request_id="s-rest")
    finally:
        app._restore_done.set()
    assert restoring["error"]["code"] == ipc_errors.DAEMON_RESTORING

    app.agents.record_session_ref(agent.uri, agent.entity_token, "session-1")
    app.agents.retire_session_refs(
        agent.uri,
        agent.entity_token,
        ("session-1",),
        reason="member-relaunched",
        destroy_attempt="relaunch-1",
    )
    retired = send_response(app, RELAY_METHOD, valid_env, request_id="s-ret")
    assert retired["error"]["code"] == ipc_errors.SESSION_SUPERSEDED
    assert "data" not in retired["error"]
