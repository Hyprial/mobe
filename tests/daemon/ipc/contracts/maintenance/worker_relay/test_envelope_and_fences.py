"""Envelope validation, allowlist, recursion, fence, and source injection tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.application.onboarding import _OnboardingAssemblyMixin
from mobe.core.app.application.onboarding.bootstrap.dispatcher import (
    ACCOUNT_REQUIRED,
    WIRE_POLICY,
    BootstrapDispatcher,
)
from mobe.kernel import DaemonRequestError, WorkerChannelError, ipc_errors
from tests.daemon.application.transport.channel.support import (
    FakeInbox,
    _close_application_domains as _close_application_domains,
    application,
    official_address,
    pending_message,
    register_member,
)
from tests.daemon.onboarding.wire.wire_support import OwnerlessHome, gateway_options

from .support import (
    DEFAULT_ACTOR,
    DEFAULT_EPOCH,
    DEFAULT_SESSION,
    DISALLOWED_INNER_METHODS,
    ENVELOPE_FIELDS,
    EXPECTED_ALLOWED_METHODS,
    OTHER_ACTOR,
    RELAY_METHOD,
    RelayProxyApp,
    envelope,
    expected_send_idempotency_key,
    inner_frame,
    sample_inner_params,
    sample_inner_result,
    send_response,
)


@pytest.mark.parametrize("missing_key", sorted(ENVELOPE_FIELDS))
def test_missing_envelope_field_is_refused_with_exact_error(missing_key: str) -> None:
    """Confirm every missing outer envelope field raises INVALID_ARGUMENT."""

    app = RelayProxyApp()
    params = envelope(inner_frame("identity.whoami"))
    del params[missing_key]

    with pytest.raises(DaemonRequestError) as caught:
        app.handle(RELAY_METHOD, params, _trusted_message_origin="ipc")

    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(caught.value) == "Invalid worker envelope"
    assert caught.value.data is None
    assert app.calls == []


@pytest.mark.parametrize(
    "extra_key",
    ["extra", "trustedOrigin", "onBehalfOf", "idempotencyKey"],
)
def test_extra_envelope_field_is_refused_with_exact_error(extra_key: str) -> None:
    """Confirm unknown outer envelope fields are rejected before inner dispatch."""

    app = RelayProxyApp()
    params = {**envelope(inner_frame("identity.whoami")), extra_key: "injected"}

    with pytest.raises(DaemonRequestError) as caught:
        app.handle(RELAY_METHOD, params, _trusted_message_origin="ipc")

    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    if extra_key == "onBehalfOf":
        assert str(caught.value).startswith(
            f"{RELAY_METHOD} no longer accepts onBehalfOf (--on-behalf-of):"
        )
    else:
        assert str(caught.value) == "Invalid worker envelope"
    assert caught.value.data is None
    assert app.calls == []


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    [
        ({"actor": "alice"}, "A canonical agent actor is required"),
        ({"actor": "user:op"}, "A canonical agent actor is required"),
        ({"actor": ""}, "A canonical agent actor is required"),
        ({"actor": 123}, "A canonical agent actor is required"),
        ({"session_ref": ""}, "Invalid worker binding"),
        ({"session_ref": 123}, "Invalid worker binding"),
        ({"session_ref": "a" * 513}, "Invalid worker binding"),
        ({"session_ref": "bad\nsession"}, "Invalid worker binding"),
        ({"daemon_epoch": ""}, "Invalid worker binding"),
        ({"daemon_epoch": None}, "Invalid worker binding"),
        ({"daemon_epoch": "e" * 513}, "Invalid worker binding"),
        ({"daemon_epoch": "bad\x00epoch"}, "Invalid worker binding"),
    ],
)
def test_invalid_worker_binding_fields_keep_exact_code_and_message(
    overrides: dict[str, Any], expected_message: str
) -> None:
    """Confirm WorkerBinding validation errors retain exact code and message."""

    app = RelayProxyApp()
    params = envelope(inner_frame("identity.whoami"), **overrides)

    with pytest.raises((DaemonRequestError, WorkerChannelError)) as caught:
        app.handle(RELAY_METHOD, params, _trusted_message_origin="ipc")

    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(caught.value) == expected_message
    assert getattr(caught.value, "data", None) is None
    assert app.calls == []


@pytest.mark.parametrize(
    ("bad_inner", "expected_code", "expected_message"),
    [
        ("not-a-dict", ipc_errors.INVALID_REQUEST, "Invalid worker IPC frame"),
        ([], ipc_errors.INVALID_REQUEST, "Invalid worker IPC frame"),
        (
            {**inner_frame("identity.whoami"), "extra": 1},
            ipc_errors.INVALID_REQUEST,
            "Invalid worker IPC frame",
        ),
        (
            inner_frame("identity.whoami", version=True),
            ipc_errors.INVALID_REQUEST,
            "Invalid worker IPC frame",
        ),
        (
            inner_frame("identity.whoami", version=2),
            ipc_errors.INVALID_REQUEST,
            "Invalid worker IPC frame",
        ),
        (
            {"version": 1, "id": "r1", "method": 123, "params": {}},
            ipc_errors.METHOD_NOT_FOUND,
            "Method unavailable on the worker channel",
        ),
        (
            inner_frame("identity.whoami", request_id=""),
            ipc_errors.INVALID_REQUEST,
            "Invalid request id",
        ),
        (
            inner_frame("identity.whoami", request_id="x" * 257),
            ipc_errors.INVALID_REQUEST,
            "Invalid request id",
        ),
        (
            inner_frame("identity.whoami", request_id=42),
            ipc_errors.INVALID_REQUEST,
            "Invalid request id",
        ),
        (
            {"version": 1, "id": "r1", "method": "identity.whoami", "params": []},
            ipc_errors.INVALID_ARGUMENT,
            "Invalid worker parameters",
        ),
        (
            inner_frame("identity.whoami", {"actor": OTHER_ACTOR}),
            ipc_errors.CALLER_NOT_AUTHORIZED,
            "Worker identity does not match channel",
        ),
        (
            inner_frame("identity.whoami", {"sessionRef": "other-session"}),
            ipc_errors.CALLER_NOT_AUTHORIZED,
            "Worker identity does not match channel",
        ),
        (
            inner_frame(
                "message.send",
                {"to": [OTHER_ACTOR], "summary": "hi", "message": "hi"},
                request_id=None,
            ),
            ipc_errors.INVALID_REQUEST,
            "message.send requires a stable request id",
        ),
    ],
)
def test_invalid_inner_frames_keep_exact_error_codes_and_messages(
    bad_inner: Any, expected_code: str, expected_message: str
) -> None:
    """Confirm inner frame validation preserves codes and messages without dispatch."""

    app = RelayProxyApp()

    with pytest.raises((DaemonRequestError, WorkerChannelError)) as caught:
        app.handle(RELAY_METHOD, envelope(bad_inner), _trusted_message_origin="ipc")

    assert caught.value.code == expected_code
    assert str(caught.value) == expected_message
    assert getattr(caught.value, "data", None) is None
    assert app.calls == []


@pytest.mark.parametrize("method", DISALLOWED_INNER_METHODS)
def test_disallowed_and_recursive_inner_methods_are_refused_before_epoch_checks(
    method: str,
) -> None:
    """Confirm allowlist refusal precedes epoch/session checks and blocks recursion."""

    app = RelayProxyApp()
    nested_params = (
        envelope(inner_frame("identity.whoami")) if method == RELAY_METHOD else {}
    )
    stale_envelope = envelope(
        inner_frame(method, nested_params),
        daemon_epoch="stale-epoch",
        session_ref="stale-session",
    )

    with pytest.raises((DaemonRequestError, WorkerChannelError)) as caught:
        app.handle(RELAY_METHOD, stale_envelope, _trusted_message_origin="worker")

    assert caught.value.code == ipc_errors.METHOD_NOT_FOUND
    assert str(caught.value) == "Method unavailable on the worker channel"
    assert app.calls == []
    assert app.fence_calls == []


@pytest.mark.parametrize(
    ("method", "disallowed_param"),
    [
        ("message.send", {"from": OTHER_ACTOR}),
        ("message.send", {"onBehalfOf": OTHER_ACTOR}),
        ("message.send", {"resourcePaths": ["/private/secret"]}),
        ("message.send", {"idempotencyKey": "forged-key"}),
        ("message.send", {"providerMetadata": {"senderId": "spoof"}}),
        ("message.reply", {"resourcePaths": ["/private/secret"]}),
        ("message.pending.list", {"recipient": OTHER_ACTOR}),
        ("workflow.complete", {"expansion": "version: 1"}),
        ("workflow.fail", {"expansion": "version: 1"}),
        ("targets", {"actor": DEFAULT_ACTOR, "extra": True}),
    ],
)
def test_disallowed_inner_parameters_are_refused(
    method: str, disallowed_param: dict[str, Any]
) -> None:
    """Confirm disallowed inner parameters are refused before dispatch."""

    app = RelayProxyApp()
    params = {**sample_inner_params(method), **disallowed_param}

    with pytest.raises((DaemonRequestError, WorkerChannelError)) as caught:
        app.handle(
            RELAY_METHOD,
            envelope(inner_frame(method, params)),
            _trusted_message_origin="ipc",
        )

    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(caught.value) == "Parameter unavailable on the worker channel"
    assert app.calls == []


@pytest.mark.parametrize("method", sorted(EXPECTED_ALLOWED_METHODS))
@pytest.mark.parametrize("outer_origin", [None, "ipc", "adapter", "daemon", "worker"])
def test_allowed_methods_inject_trusted_worker_origin_and_stamp_identity(
    method: str, outer_origin: str | None
) -> None:
    """Confirm every allowed inner method always receives _trusted_message_origin='worker'."""

    params = sample_inner_params(method)
    expected = sample_inner_result(method)
    app = RelayProxyApp(inner_callback=lambda _m, _p, _o: expected)

    actual = app.handle(
        RELAY_METHOD,
        envelope(inner_frame(method, params, request_id="stable-42")),
        _trusted_message_origin=outer_origin,
    )

    assert actual == expected
    expected_forwarded = {
        **params,
        "actor": DEFAULT_ACTOR,
        "sessionRef": DEFAULT_SESSION,
    }
    if method == "message.send":
        expected_forwarded["idempotencyKey"] = expected_send_idempotency_key(
            DEFAULT_ACTOR, DEFAULT_SESSION, DEFAULT_EPOCH, "stable-42"
        )
    assert app.calls == [(method, expected_forwarded, "worker")]


def test_matching_inner_actor_and_session_ref_are_admitted() -> None:
    """Confirm inner actor/sessionRef matching the binding are accepted."""

    app = RelayProxyApp()
    inner = inner_frame(
        "identity.whoami",
        {"actor": DEFAULT_ACTOR, "sessionRef": DEFAULT_SESSION},
    )

    result = app.handle(RELAY_METHOD, envelope(inner), _trusted_message_origin="ipc")

    assert result == sample_inner_result("identity.whoami")
    assert app.calls == [
        (
            "identity.whoami",
            {"actor": DEFAULT_ACTOR, "sessionRef": DEFAULT_SESSION},
            "worker",
        )
    ]


def test_epoch_session_and_context_refusals_preserve_exact_errors() -> None:
    """Confirm epoch mismatch, session mismatch, actor move, and fence errors."""

    wrong_epoch_app = RelayProxyApp(epoch="epoch-2")
    with pytest.raises(DaemonRequestError) as wrong_epoch:
        wrong_epoch_app.handle(
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami"), daemon_epoch="epoch-1"),
        )
    assert wrong_epoch.value.code == ipc_errors.STALE_SESSION
    assert str(wrong_epoch.value) == "Worker channel binding expired"
    assert wrong_epoch.value.data is None
    assert wrong_epoch_app.calls == []

    wrong_session_app = RelayProxyApp(session_ref="session-2")
    with pytest.raises(DaemonRequestError) as wrong_session:
        wrong_session_app.handle(
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami"), session_ref="session-1"),
        )
    assert wrong_session.value.code == ipc_errors.STALE_SESSION
    assert str(wrong_session.value) == "Worker channel binding expired"
    assert wrong_session_app.calls == []

    missing_session_app = RelayProxyApp(session_ref=None)
    with pytest.raises(DaemonRequestError) as missing_session:
        missing_session_app.handle(
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami")),
        )
    assert missing_session.value.code == ipc_errors.STALE_SESSION
    assert str(missing_session.value) == "Worker channel binding expired"
    assert missing_session_app.calls == []

    moved_app = RelayProxyApp(fenced_actor=OTHER_ACTOR)
    with pytest.raises(DaemonRequestError) as moved:
        moved_app.handle(RELAY_METHOD, envelope(inner_frame("identity.whoami")))
    assert moved.value.code == ipc_errors.STALE_SESSION
    assert str(moved.value) == "Worker channel actor moved"
    assert moved.value.data is None
    assert moved_app.calls == []

    superseded_app = RelayProxyApp(
        fence_error=DaemonRequestError(
            ipc_errors.SESSION_SUPERSEDED,
            "a newer launch replaced this session; this session is permanently retired",
        )
    )
    with pytest.raises(DaemonRequestError) as superseded:
        superseded_app.handle(RELAY_METHOD, envelope(inner_frame("identity.whoami")))
    assert superseded.value.code == ipc_errors.SESSION_SUPERSEDED
    assert superseded.value.data is None
    assert superseded_app.calls == []


def test_real_application_retired_session_and_restore_gate(tmp_path: Path) -> None:
    """Observe retired session refusal and restore gate on isolated DaemonApplication."""

    app = application(tmp_path, FakeInbox(pending_message()))
    register_member(app, "alice", "session-1")
    actor = official_address(app, "alice")
    agent = app.agents.get("alice")
    assert agent is not None
    valid_env = envelope(
        inner_frame("identity.whoami"),
        actor=actor,
        session_ref="session-1",
        daemon_epoch=app.epoch,
    )

    baseline = app.handle(RELAY_METHOD, valid_env, _trusted_message_origin="ipc")
    assert baseline["actor"] == actor

    app._restore_done.clear()
    try:
        restoring = send_response(app, RELAY_METHOD, valid_env, request_id="restoring-1")
    finally:
        app._restore_done.set()
    assert restoring["error"]["code"] == ipc_errors.DAEMON_RESTORING
    assert "data" not in restoring["error"]

    app.agents.record_session_ref(agent.uri, agent.entity_token, "session-1")
    app.agents.retire_session_refs(
        agent.uri,
        agent.entity_token,
        ("session-1",),
        reason="member-relaunched",
        destroy_attempt="relaunch-1",
    )
    retired = send_response(app, RELAY_METHOD, valid_env, request_id="retired-1")
    assert retired["error"]["code"] == ipc_errors.SESSION_SUPERSEDED
    assert "data" not in retired["error"]


class _BootstrapApp(_OnboardingAssemblyMixin):
    pass


def test_bootstrap_dispatcher_refuses_worker_channel_with_account_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm bootstrap admission refuses worker.channel.request as ACCOUNT_REQUIRED."""

    home = OwnerlessHome()
    monkeypatch.delenv("MOBE_OWNER", raising=False)
    monkeypatch.setenv("MOBE_HOME", str(home.home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(home.state))
    admitted = BootstrapDispatcher.admit(
        app=_BootstrapApp(),
        home=home.home,
        state_dir=home.state,
        socket_path=home.socket,
        policy=WIRE_POLICY,
        gateway_options=gateway_options(),
    )
    try:
        with pytest.raises(DaemonRequestError) as relay_error:
            admitted.call(RELAY_METHOD, {})
        assert relay_error.value.code == ACCOUNT_REQUIRED
        assert relay_error.value.data == {
            "reason": ACCOUNT_REQUIRED,
            "phase": "bootstrap",
            "method": RELAY_METHOD,
        }

        with pytest.raises(DaemonRequestError) as unknown_error:
            admitted.call("worker.bogus", {})
        assert unknown_error.value.code == ipc_errors.METHOD_NOT_FOUND
    finally:
        admitted.close()
        home.cleanup()
