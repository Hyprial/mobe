"""Wire-shape preservation and boundary error-data observations for worker relay."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from mobe.core.domain.messaging.inbox import DeliveryLifecycle, InboxMessage
from mobe.kernel import DaemonRequestError, WorkerBinding, ipc_errors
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
    MINIMAL_CHECK_SCENARIO,
    MINIMAL_ROUTINE_YAML,
    MINIMAL_VISIBILITY_SCENARIO,
    RELAY_METHOD,
    envelope,
    inner_frame,
    send_response,
    wire_request,
)


def _inbox_message(recipient: str, sender: str, message_id: str) -> InboxMessage:
    return InboxMessage(
        message_id=message_id,
        conversation_id="conv-relay-1",
        sender=sender,
        recipient=recipient,
        payload=json.dumps({"message": "relay body text", "summary": "brief"}).encode(),
        intent="request",
        lifecycle=DeliveryLifecycle.DURABLE_SERVICE,
        created_at_ms=int(time.time() * 1000),
    )


def test_normal_worker_calls_preserve_wire_result_shapes_through_outer_request(
    isolated: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify real normal worker calls keep identical result wire shape."""

    _, app, relay, binding = isolated
    monkeypatch.setattr(app, "_presence", _StubPresence())
    bob = app.agents.get("bob").uri
    app._inbox.receive(_inbox_message(binding.actor, bob, "m-read-1"))
    app._inbox.receive(_inbox_message(binding.actor, bob, "m-reply-1"))

    cases: list[tuple[str, dict[str, Any], set[str]]] = [
        ("identity.whoami", {}, {"ok", "actor", "sessionRegistered", "daemonEpoch"}),
        ("targets", {"kind": "agent"}, {"targets"}),
        (
            "routine.plan",
            {"yaml": MINIMAL_ROUTINE_YAML, "label": "plan.yaml"},
            {"plan"},
        ),
        (
            "agent.grant.check",
            {"scenario": dict(MINIMAL_CHECK_SCENARIO)},
            {"allowed", "reason", "capability", "caller", "resource"},
        ),
        (
            "agent.grant.visibility",
            {"scenario": dict(MINIMAL_VISIBILITY_SCENARIO)},
            {"caller", "hosted", "verified", "decisions", "visible"},
        ),
        ("message.pending.list", {"fetched": False}, {"ok", "messages", "daemonEpoch"}),
        (
            "message.pending.batch",
            {},
            {"ok", "format", "cursor", "itemCount", "items", "delivery"},
        ),
        (
            "message.read_body",
            {"messageId": "m-read-1"},
            {"ok", "messageId", "message", "summary", "pending", "fetched"},
        ),
        (
            "message.settle_hint",
            {"messageId": "m-read-1"},
            {"ok", "messageId", "hint", "pending"},
        ),
        (
            "message.ack",
            {"messageId": "m-read-1"},
            {"ok", "messageId", "acknowledged"},
        ),
        (
            "message.send",
            {"to": [bob], "summary": "worker update", "message": "worker body"},
            {"ok", "actingPrincipal", "operationId", "conversationId", "deliveries"},
        ),
        (
            "message.reply",
            {
                "messageId": "m-reply-1",
                "summary": "reply brief",
                "message": "reply body",
            },
            {"ok", "messageId", "replyMessageId", "replied", "acknowledged"},
        ),
        ("progress.list", {}, {"ok", "events", "daemonEpoch"}),
    ]

    try:
        for index, (method, params, required_keys) in enumerate(cases):
            inner = socket_frame(method, params, request_id=f"inner-{index}")
            direct_wire = socket_request(
                app.socket_path,
                socket_frame(
                    RELAY_METHOD,
                    binding.envelope(inner),
                    request_id=f"outer-{index}",
                ),
            )
            assert direct_wire["version"] == 1, (method, direct_wire)
            assert direct_wire["id"] == f"outer-{index}", (method, direct_wire)
            assert "result" in direct_wire, (method, direct_wire)
            assert required_keys <= set(direct_wire["result"]), (method, direct_wire)

            if method not in {"message.ack", "message.reply"}:
                relayed_wire = socket_request(relay.socket_path, inner)
                assert relayed_wire["version"] == 1, (method, relayed_wire)
                assert relayed_wire["id"] == f"inner-{index}", (method, relayed_wire)
                assert "result" in relayed_wire, (method, relayed_wire)
                assert required_keys <= set(relayed_wire["result"]), (
                    method,
                    relayed_wire,
                )
    finally:
        if app._orgfs_runtime is not None:
            app._orgfs_runtime.close()
            app._orgfs_runtime = None


def test_benign_callback_results_and_translated_errors_on_daemon_wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify benign inner callback results and errors keep daemon wire shape."""

    app = application(tmp_path, FakeInbox(pending_message()))
    register_member(app, "alice", "session-1")
    actor = official_address(app, "alice")
    binding = WorkerBinding(actor, "session-1", app.epoch)
    real_handle = app.handle
    captured_origins: list[str | None] = []

    def callback_handle(
        method: str,
        params: dict[str, Any],
        *,
        _trusted_message_origin: str | None = None,
    ) -> Any:
        if method == RELAY_METHOD:
            return real_handle(
                method, params, _trusted_message_origin=_trusted_message_origin
            )
        captured_origins.append(_trusted_message_origin)
        if method == "identity.whoami":
            return {"ok": True, "actor": params["actor"], "synthetic": "benign"}
        raise DaemonRequestError(
            ipc_errors.TARGET_UNRESOLVED,
            "synthetic unresolved target",
            {"target": "agent:op:node-1:ghost"},
        )

    monkeypatch.setattr(app, "handle", callback_handle)

    ok_wire = send_response(
        app,
        RELAY_METHOD,
        binding.envelope(inner_frame("identity.whoami")),
        request_id="wire-ok",
    )
    assert ok_wire == {
        "version": 1,
        "id": "wire-ok",
        "result": {"ok": True, "actor": actor, "synthetic": "benign"},
    }

    err_wire = send_response(
        app,
        RELAY_METHOD,
        binding.envelope(inner_frame("targets")),
        request_id="wire-err",
    )
    assert err_wire == {
        "version": 1,
        "id": "wire-err",
        "error": {
            "code": ipc_errors.TARGET_UNRESOLVED,
            "message": "synthetic unresolved target",
            "data": {"target": "agent:op:node-1:ghost"},
        },
    }
    assert captured_origins == ["worker", "worker"]

    envelope_err = send_response(
        app,
        RELAY_METHOD,
        {"actor": actor},
        request_id="wire-bad-env",
    )
    assert envelope_err == {
        "version": 1,
        "id": "wire-bad-env",
        "error": {
            "code": ipc_errors.INVALID_ARGUMENT,
            "message": "Invalid worker envelope",
        },
    }

    non_object_params = app._response(wire_request(RELAY_METHOD, ["not", "an", "object"]))
    assert non_object_params["error"] == {
        "code": ipc_errors.INVALID_ARGUMENT,
        "message": "params must be an object",
    }


def test_preexisting_error_data_retained_on_daemon_socket_and_stripped_by_relay(
    isolated: Any,
) -> None:
    """Observe exact error-data retention vs stripping across each boundary."""

    _, app, relay, binding = isolated
    bob = app.agents.get("bob").uri
    unresolved = "agent:test:isolated:nobody"

    summary_inner = socket_frame(
        "message.send",
        {"to": [bob], "message": "body without summary"},
        request_id="err-summary-1",
    )
    with pytest.raises(DaemonRequestError) as inproc_summary:
        app.handle(
            RELAY_METHOD,
            binding.envelope(summary_inner),
            _trusted_message_origin="ipc",
        )
    assert inproc_summary.value.code == ipc_errors.SUMMARY_REQUIRED
    assert inproc_summary.value.data == {
        "field": "summary",
        "reason": "missing",
        "maxBytes": 512,
    }

    direct_summary = socket_request(
        app.socket_path,
        socket_frame(
            RELAY_METHOD,
            binding.envelope(summary_inner),
            request_id="direct-summary-1",
        ),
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
    assert "data" not in relayed_summary["error"]

    target_inner = socket_frame(
        "message.send",
        {"to": [unresolved], "summary": "hi", "message": "hello"},
        request_id="err-target-1",
    )
    direct_target = socket_request(
        app.socket_path,
        socket_frame(
            RELAY_METHOD,
            binding.envelope(target_inner),
            request_id="direct-target-1",
        ),
    )
    assert direct_target["error"]["code"] == ipc_errors.TARGET_UNRESOLVED
    assert direct_target["error"]["data"] == {"target": unresolved}

    relayed_target = socket_request(relay.socket_path, target_inner)
    assert relayed_target["error"] == {
        "code": ipc_errors.TARGET_UNRESOLVED,
        "message": "Worker channel request failed",
    }
    assert "data" not in relayed_target["error"]

    body_inner = socket_frame(
        "message.read_body",
        {"messageId": "missing-message-404"},
        request_id="err-body-1",
    )
    direct_body = socket_request(
        app.socket_path,
        socket_frame(
            RELAY_METHOD,
            binding.envelope(body_inner),
            request_id="direct-body-1",
        ),
    )
    assert direct_body["error"]["code"] == ipc_errors.MESSAGE_BODY_UNAVAILABLE
    assert direct_body["error"]["data"] == {"messageId": "missing-message-404"}

    relayed_body = socket_request(relay.socket_path, body_inner)
    assert relayed_body["error"] == {
        "code": ipc_errors.MESSAGE_BODY_UNAVAILABLE,
        "message": "Worker channel request failed",
    }
    assert "data" not in relayed_body["error"]


def test_dataless_and_non_ipc_error_code_translation_across_boundaries(
    isolated: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observe dataless errors and non-ipc_errors codes across daemon and relay."""

    _, app, relay, binding = isolated

    wf_inner = socket_frame(
        "workflow.complete",
        {
            "graphId": "g-1",
            "nodeId": "n-1",
            "requestId": "req-1",
            "reasonRef": "done",
        },
        request_id="wf-unavail-1",
    )
    direct_wf = socket_request(
        app.socket_path,
        socket_frame(RELAY_METHOD, binding.envelope(wf_inner), request_id="dw-1"),
    )
    assert direct_wf["error"]["code"] == ipc_errors.WORKFLOW_UNAVAILABLE
    assert "data" not in direct_wf["error"]

    relayed_wf = socket_request(relay.socket_path, wf_inner)
    assert relayed_wf["error"] == {
        "code": ipc_errors.WORKFLOW_UNAVAILABLE,
        "message": "Worker channel request failed",
    }

    monkeypatch.setattr(app, "_workflow_service", object())
    bad_output_inner = socket_frame(
        "workflow.fail",
        {
            "graphId": "g-1",
            "nodeId": "n-1",
            "requestId": "req-2",
            "reasonRef": "failed",
            "outputText": 12345,
        },
        request_id="wf-out-1",
    )
    direct_bad_output = socket_request(
        app.socket_path,
        socket_frame(
            RELAY_METHOD, binding.envelope(bad_output_inner), request_id="dw-2"
        ),
    )
    assert direct_bad_output["error"]["code"] == "WORKFLOW_OUTPUT_INVALID"
    assert "data" not in direct_bad_output["error"]

    relayed_bad_output = socket_request(relay.socket_path, bad_output_inner)
    assert relayed_bad_output["error"] == {
        "code": ipc_errors.DAEMON_ERROR,
        "message": "Worker channel request failed",
    }


def test_in_process_direct_helper_keeps_codex_carrier_passthrough_shape(
    isolated: Any,
) -> None:
    """Observe direct _ipc_worker_channel_request invocation used by Codex carrier."""

    _, app, _, binding = isolated
    bob = app.agents.get("bob").uri

    whoami = app._ipc_worker_channel_request(
        binding.envelope(inner_frame("identity.whoami"))
    )
    assert whoami["actor"] == binding.actor
    assert whoami["sessionRegistered"] is True

    with pytest.raises(DaemonRequestError) as caught:
        app._ipc_worker_channel_request(
            binding.envelope(
                inner_frame(
                    "message.send",
                    {"to": [bob], "message": "missing summary"},
                    request_id="codex-1",
                )
            )
        )
    assert caught.value.code == ipc_errors.SUMMARY_REQUIRED
    assert caught.value.data == {
        "field": "summary",
        "reason": "missing",
        "maxBytes": 512,
    }
    assert envelope(inner_frame("identity.whoami"), actor=binding.actor)
