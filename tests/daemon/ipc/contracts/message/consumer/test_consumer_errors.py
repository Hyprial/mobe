"""B3 producer errors, payload schemas, fences and admission controls."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import AdmissionResult, DaemonRequestError, ipc_errors
from tests.daemon.application.transport.channel.support import (
    FakeInbox,
    _close_application_domains as _close_application_domains,
    application,
    official_address,
    pending_message,
    register_member,
)
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, gateway_options
from tests.daemon.conversations.group_messages.group_message_support import (
    deliver_row,
    group_daemon,
    reply_refused,
)
from tests.support.golden.app import golden_daemon as golden_daemon

from .support import (
    COMMON_MESSAGE_ERRORS,
    CONSUMER_METHODS,
    MESSAGE_METHODS,
    ProxyApp,
    message,
    params_for,
    reply_params,
)

AGENT = "agent:op:node-1:alice"
RETIRED = {
    "target": AGENT,
    "address": "agent:op:node-1:a.abcdefghijklmnopqrstuvwxyz",
    "agentId": "a.abcdefghijklmnopqrstuvwxyz",
}
AMBIGUOUS = {"target": "alice", "candidates": [AGENT, "agent:other:node-1:alice"]}


def _app(tmp_path: Path, inbox: FakeInbox | None = None):
    app = application(tmp_path, inbox or FakeInbox(pending_message()))
    register_member(app)
    return app


def _params(method: str) -> dict[str, Any]:
    return reply_params() if method == "message.reply" else params_for(method)


def _raise(app: Any, method: str, params: Any, **kwargs: Any) -> DaemonRequestError:
    with pytest.raises(DaemonRequestError) as caught:
        app.handle(method, params, **kwargs)
    return caught.value


def _proxy_error(method: str, code: str, data: dict[str, Any] | None = None) -> DaemonRequestError:
    error = DaemonRequestError(code, "producer refusal", data)
    app = ProxyApp(error=error)
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    return caught.value


@pytest.mark.parametrize("method", MESSAGE_METHODS)
def test_shared_raised_errors_and_sender_payloads_survive(method: str) -> None:
    payloads = {
        ipc_errors.SENDER_NOT_AUTHENTICATED: {"claimedIdentity": AGENT},
        ipc_errors.SENDER_UNRESOLVED: {"sender": "ghost"},
        ipc_errors.AMBIGUOUS_TARGET: AMBIGUOUS,
        ipc_errors.AGENT_ADDRESS_RETIRED: RETIRED,
    }
    for code in sorted(COMMON_MESSAGE_ERRORS):
        data = payloads.get(code)
        caught = _proxy_error(method, code, data)
        assert caught.code == code
        assert caught.data == data
        assert str(caught) == "producer refusal"


def test_body_unavailable_payload_and_malformed_data_control() -> None:
    caught = _proxy_error(
        "message.read_body",
        ipc_errors.MESSAGE_BODY_UNAVAILABLE,
        {"messageId": "message-1"},
    )
    assert caught.code == ipc_errors.MESSAGE_BODY_UNAVAILABLE
    assert caught.data == {"messageId": "message-1"}

    marker = "malformed-body-marker"
    caught = _proxy_error(
        "message.read_body", ipc_errors.MESSAGE_BODY_UNAVAILABLE, {"other": marker}
    )
    assert caught.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught)


@pytest.mark.parametrize(
    ("code", "data"),
    [
        (ipc_errors.MESSAGE_REPLY_RESOURCES_UNSUPPORTED, None),
        (ipc_errors.MESSAGE_REPLY_UNAVAILABLE, None),
        (ipc_errors.MESSAGE_REPLY_UNAVAILABLE, {"target": "channel:legacy"}),
        (ipc_errors.TARGET_IS_NODE, {"target": "node-1"}),
        (ipc_errors.TARGET_UNRESOLVED, {"target": AGENT}),
        (ipc_errors.CONVERSATION_NOT_FOUND, {"conversationId": "g.unknowngroupaaaaaaaaaaaaaa"}),
        (ipc_errors.CONVERSATION_NOT_MEMBER, {"conversationId": "g.groupexampleaaaaaaaaaaaaaa"}),
        (
            ipc_errors.SUMMARY_REQUIRED,
            {"field": "summary", "reason": "missing", "maxBytes": 512},
        ),
        (ipc_errors.SUMMARY_REQUIRED, {"summaryBytes": 513, "maxBytes": 512}),
        (ipc_errors.INVALID_ARGUMENT, {"sender": "agent:bad"}),
    ],
)
def test_reply_specific_raised_errors_and_data_survive(
    code: str, data: dict[str, Any] | None
) -> None:
    caught = _proxy_error("message.reply", code, data)
    assert caught.code == code
    assert caught.data == data


@pytest.mark.parametrize(
    ("method", "code", "data"),
    [
        (
            "message.pending.list",
            ipc_errors.SENDER_NOT_AUTHENTICATED,
            {"claimedIdentity": "secret-marker", "extra": True},
        ),
        (
            "message.pending.list",
            ipc_errors.AMBIGUOUS_TARGET,
            {"target": "secret-marker"},
        ),
        (
            "message.reply",
            ipc_errors.TARGET_IS_NODE,
            {"target": "secret-marker", "extra": True},
        ),
        (
            "message.reply",
            ipc_errors.SUMMARY_REQUIRED,
            {"maxBytes": "not-an-integer", "reason": "secret-marker"},
        ),
        (
            "message.reply",
            ipc_errors.AGENT_ADDRESS_RETIRED,
            {"address": "secret-marker"},
        ),
        ("outbox.prune", ipc_errors.DAEMON_ERROR, {"secret": "secret-marker"}),
    ],
)
def test_malformed_or_undeclared_error_data_folds_without_marker_leak(
    method: str, code: str, data: dict[str, Any]
) -> None:
    caught = _proxy_error(method, code, data)
    assert caught.code == ipc_errors.DAEMON_ERROR
    assert "secret-marker" not in str(caught)


def test_outbox_non_object_params_are_invalid_before_its_handler() -> None:
    app = ProxyApp()
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, "outbox.prune", [])
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert app.calls == []


@pytest.mark.parametrize("method", MESSAGE_METHODS)
def test_invalid_common_caller_param_is_refused_before_side_effects(
    tmp_path: Path, method: str
) -> None:
    inbox = FakeInbox(pending_message())
    app = _app(tmp_path, inbox)
    params = _params(method)
    params["onBehalfOf"] = ""

    error = _raise(app, method, params, _trusted_message_origin="ipc")

    assert error.code == ipc_errors.INVALID_ARGUMENT
    assert inbox.fetches == []
    assert inbox.acks == []
    assert inbox.submitted == []


@pytest.mark.parametrize(
    ("method", "field", "value"),
    [
        ("message.pending.wait", "knownMessageIds", "message-1"),
        ("message.pending.wait", "knownMessageIds", ["message-1", 2]),
        ("message.pending.wait", "holdMs", -1),
        ("message.pending.wait", "holdMs", True),
        ("message.read_body", "messageId", ""),
        ("message.settle_hint", "messageId", ""),
        ("message.ack", "messageId", ""),
        ("message.reply", "messageId", ""),
    ],
)
def test_real_handler_owned_param_validation_is_preserved(
    tmp_path: Path, method: str, field: str, value: Any
) -> None:
    app = _app(tmp_path)
    params = _params(method)
    params[field] = value

    error = _raise(app, method, params)

    assert error.code == ipc_errors.INVALID_ARGUMENT


@pytest.mark.parametrize("method", MESSAGE_METHODS)
def test_stale_worker_session_is_refused_before_side_effects(
    tmp_path: Path, method: str
) -> None:
    inbox = FakeInbox(pending_message())
    app = _app(tmp_path, inbox)
    params = _params(method)
    params["sessionRef"] = "ghost"

    error = _raise(app, method, params, _trusted_message_origin="ipc")

    assert error.code == ipc_errors.STALE_SESSION
    assert inbox.fetches == []
    assert inbox.acks == []
    assert inbox.submitted == []


@pytest.mark.parametrize("method", MESSAGE_METHODS)
def test_superseded_worker_session_is_refused_before_side_effects(
    tmp_path: Path, method: str
) -> None:
    inbox = FakeInbox(pending_message())
    app = _app(tmp_path, inbox)
    address = official_address(app)
    app._supersede_earlier_member_refs(address)
    register_member(app, "alice", "session-2")
    app._supersede_earlier_member_refs(address)

    error = _raise(app, method, _params(method), _trusted_message_origin="ipc")

    assert error.code == ipc_errors.SESSION_SUPERSEDED
    assert inbox.fetches == []
    assert inbox.acks == []
    assert inbox.submitted == []


@pytest.mark.parametrize("method", MESSAGE_METHODS)
def test_unauthenticated_worker_claim_keeps_sender_error_and_data(
    tmp_path: Path, method: str
) -> None:
    inbox = FakeInbox(pending_message())
    app = _app(tmp_path, inbox)
    app._sender_auth_enforced = True
    params = _params(method)
    del params["sessionRef"]

    error = _raise(app, method, params, _trusted_message_origin="ipc")

    assert error.code == ipc_errors.SENDER_NOT_AUTHENTICATED
    assert error.data == {"claimedIdentity": official_address(app)}
    assert inbox.fetches == []
    assert inbox.acks == []
    assert inbox.submitted == []


class CountingPublisher:
    def __init__(self) -> None:
        self.calls = 0

    def submit(self, _message: Any) -> AdmissionResult:
        self.calls += 1
        return AdmissionResult.ACCEPTED

    def close(self, _timeout: float) -> bool:
        return True


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("message.pending.list", {"actor": "alice", "fetched": True}),
        ("message.read_body", {"actor": "alice", "messageId": "message-1"}),
    ],
)
def test_unfenced_consuming_worker_read_refuses_before_fetch_or_receipt(
    tmp_path: Path, method: str, params: dict[str, Any]
) -> None:
    inbox = FakeInbox(pending_message())
    app = _app(tmp_path, inbox)
    app._sender_auth_enforced = False
    publisher = CountingPublisher()
    app._fetch_receipt_publisher = publisher

    error = _raise(app, method, params, _trusted_message_origin="ipc")

    assert error.code == ipc_errors.STALE_SESSION
    assert inbox.fetches == []
    assert publisher.calls == 0


def test_body_read_trusted_daemon_adapter_and_operator_allowances(tmp_path: Path) -> None:
    daemon_app = _app(tmp_path / "daemon")
    daemon = daemon_app.handle(
        "message.read_body", {"actor": "alice", "messageId": "message-1"}
    )
    assert daemon["message"] == "durable body"

    adapter_app = application(
        tmp_path / "adapter", FakeInbox(message(recipient="adapter:lark:test"))
    )
    adapter = adapter_app.handle(
        "message.read_body",
        {"actor": "adapter:lark:test", "messageId": "message-1"},
        _trusted_message_origin="ipc",
    )
    assert adapter["message"] == "durable body"

    operator_app = _app(tmp_path / "operator")
    operator = operator_app.handle(
        "message.read_body",
        {"actor": "user:op", "onBehalfOf": "alice", "messageId": "message-1"},
        _trusted_message_origin="ipc",
    )
    assert operator["message"] == "durable body"


def test_consumer_read_unknown_bare_actor_does_not_become_sender_auth(tmp_path: Path) -> None:
    app = _app(tmp_path)

    listed = app.handle("message.pending.list", {"actor": "unregistered"})
    hint = app.handle(
        "message.settle_hint", {"actor": "unregistered", "messageId": "message-1"}
    )

    assert listed["ok"] is True
    assert listed["messages"] == []
    assert hint == {
        "ok": True,
        "messageId": "message-1",
        "hint": "ack",
        "pending": False,
    }


def test_real_body_unavailable_has_exact_message_id_data(tmp_path: Path) -> None:
    app = _app(tmp_path)

    error = _raise(
        app,
        "message.read_body",
        {"actor": "alice", "sessionRef": "session-1", "messageId": "unknown"},
    )

    assert error.code == ipc_errors.MESSAGE_BODY_UNAVAILABLE
    assert error.data == {"messageId": "unknown"}


@pytest.mark.parametrize(
    ("summary", "data"),
    [
        (None, {"field": "summary", "reason": "missing", "maxBytes": 512}),
        ("a" * 513, {"summaryBytes": 513, "maxBytes": 512}),
    ],
    ids=["missing", "over-budget"],
)
def test_real_reply_summary_errors_keep_their_data(
    tmp_path: Path, summary: str | None, data: dict[str, Any]
) -> None:
    inbox = FakeInbox(pending_message())
    app = _app(tmp_path, inbox)
    params = reply_params()
    if summary is None:
        del params["summary"]
    else:
        params["summary"] = summary

    error = _raise(app, "message.reply", params)

    assert error.code == ipc_errors.SUMMARY_REQUIRED
    assert error.data == data
    assert inbox.submitted == []
    assert inbox.acks == []


def test_real_reply_resource_refusal_precedes_lookup_and_settlement(tmp_path: Path) -> None:
    inbox = FakeInbox(pending_message())
    app = _app(tmp_path, inbox)

    error = _raise(
        app,
        "message.reply",
        reply_params(messageId="unknown", resourcePaths=["/tmp/attachment"]),
    )

    assert error.code == ipc_errors.MESSAGE_REPLY_RESOURCES_UNSUPPORTED
    assert error.data is None
    assert inbox.submitted == []
    assert inbox.acks == []


def test_real_reply_unavailable_without_and_with_target_data(tmp_path: Path) -> None:
    missing_app = _app(tmp_path / "missing")
    missing = _raise(missing_app, "message.reply", reply_params(messageId="unknown"))
    assert missing.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert missing.data is None

    retired_app = _app(
        tmp_path / "retired", FakeInbox(message(sender="channel:legacy"))
    )
    retired = _raise(retired_app, "message.reply", reply_params())
    assert retired.code == ipc_errors.MESSAGE_REPLY_UNAVAILABLE
    assert retired.data == {"target": "channel:legacy"}


def test_real_reply_node_and_unresolved_local_id_errors(tmp_path: Path) -> None:
    node_app = _app(tmp_path / "node", FakeInbox(message(sender="node-1")))
    node = _raise(node_app, "message.reply", reply_params())
    assert node.code == ipc_errors.TARGET_IS_NODE
    assert node.data == {"target": "node-1"}

    unresolved_target = "agent:op:node-1:a.abcdefghijklmnopqrstuvwxyz"
    unresolved_app = _app(
        tmp_path / "unresolved", FakeInbox(message(sender=unresolved_target))
    )
    unresolved = _raise(unresolved_app, "message.reply", reply_params())
    assert unresolved.code == ipc_errors.TARGET_UNRESOLVED
    assert unresolved.data == {"target": unresolved_target}


def test_real_group_reply_unknown_conversation_error(golden_daemon, monkeypatch) -> None:
    booted = group_daemon(golden_daemon, monkeypatch)
    group = "g.unknowngroupaaaaaaaaaaaaaa"
    deliver_row(booted, group, "some-message", "alpha", row_id="row-unknown")

    error = reply_refused(booted, "alpha", "row-unknown", "hello?")

    assert error.code == ipc_errors.CONVERSATION_NOT_FOUND
    assert error.data == {"conversationId": group}


def test_real_ambiguous_consumer_selector_and_operator_sender_errors(tmp_path: Path) -> None:
    app = _app(tmp_path)

    def ambiguous(_alias: str) -> str:
        raise DaemonRequestError(
            ipc_errors.AMBIGUOUS_TARGET, "ambiguous producer alias", AMBIGUOUS
        )

    app._resolve_agent_alias = ambiguous
    ambiguous_error = _raise(app, "message.pending.list", {"actor": "alice"})
    assert ambiguous_error.code == ipc_errors.AMBIGUOUS_TARGET
    assert ambiguous_error.data == AMBIGUOUS

    unresolved_app = _app(tmp_path / "unresolved")
    unresolved = _raise(
        unresolved_app,
        "message.pending.list",
        {"actor": "user:op", "onBehalfOf": "ghost"},
        _trusted_message_origin="ipc",
    )
    assert unresolved.code == ipc_errors.SENDER_UNRESOLVED
    assert unresolved.data == {"sender": "ghost"}


def test_real_retired_operator_on_behalf_address_and_reserved_session_actor(
    tmp_path: Path,
) -> None:
    retired_app = _app(tmp_path / "retired")
    retired = _raise(
        retired_app,
        "message.pending.list",
        {"actor": "user:op", "onBehalfOf": AGENT},
        _trusted_message_origin="ipc",
    )
    assert retired.code == ipc_errors.AGENT_ADDRESS_RETIRED
    assert retired.data is not None
    assert retired.data["target"] == AGENT
    assert retired.data["agentId"]

    reserved_app = _app(tmp_path / "reserved")
    reserved = _raise(
        reserved_app,
        "message.pending.list",
        {"actor": "agent:op:node-1:dispatch-coordinator", "sessionRef": "session-1"},
    )
    assert reserved.code == ipc_errors.INVALID_AGENT_NAME


class PruneFailureInbox(FakeInbox):
    def prune_outbox(self, **_kwargs: Any) -> tuple[()]:
        raise sqlite3.OperationalError("outbox prune storage failed")


def test_outbox_storage_failure_keeps_generic_wire_error(tmp_path: Path) -> None:
    app = application(tmp_path, PruneFailureInbox(pending_message()))
    frame = json.dumps(
        {"version": 1, "id": "prune-error", "method": "outbox.prune", "params": {}}
    ).encode()

    response = app._response(frame)

    assert response["error"]["code"] == ipc_errors.DAEMON_ERROR


@pytest.mark.parametrize("method", CONSUMER_METHODS)
def test_restore_gate_still_precedes_every_consumer_handler(
    tmp_path: Path, method: str
) -> None:
    app = application(tmp_path, FakeInbox(pending_message()))
    app._restore_done.clear()
    try:
        error = _raise(app, method, _params(method) if method != "outbox.prune" else {})
    finally:
        app._restore_done.set()
    assert error.code == ipc_errors.DAEMON_RESTORING


class BootstrapApp(_OnboardingAssemblyMixin):
    pass


def test_bootstrap_admission_and_unknown_names_stay_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = OwnerlessHome()
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("MOBE_HOME", str(home.home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home.state))
    admitted = BootstrapDispatcher.admit(
        app=BootstrapApp(),
        home=home.home,
        state_dir=home.state,
        socket_path=home.socket,
        policy=WIRE_POLICY,
        gateway_options=gateway_options(),
    )
    try:
        for method in CONSUMER_METHODS:
            with pytest.raises(DaemonRequestError) as caught:
                admitted.call(method, {})
            assert caught.value.code == ACCOUNT_REQUIRED
            assert caught.value.data == {
                "reason": ACCOUNT_REQUIRED,
                "phase": "bootstrap",
                "method": method,
            }
        for method in ("message.bogus", "outbox.bogus"):
            with pytest.raises(DaemonRequestError) as caught:
                admitted.call(method, {})
            assert caught.value.code == ipc_errors.METHOD_NOT_FOUND
    finally:
        admitted.close()
        home.cleanup()
