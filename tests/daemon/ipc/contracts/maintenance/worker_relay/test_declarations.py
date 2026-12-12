"""Registry declaration, metadata, branch-retirement, and no-bypass tests."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import (
    METHOD_REGISTRY,
    MIGRATED_METHODS,
)
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.core.edge.api.request_catalog.registry import MethodRegistry
from mobe.kernel import (
    DaemonRequestError,
    WORKER_CHANNEL_METHODS,
    WorkerChannelError,
    ipc_errors,
    validate_method_spec,
)
from mobe.kernel.impl.contracts.channels.worker_channel import METHOD_PARAMS

from .support import (
    DEFAULT_ACTOR,
    DEFAULT_EPOCH,
    DEFAULT_SESSION,
    DISALLOWED_INNER_METHODS,
    ENVELOPE_FIELDS,
    EXPECTED_ALLOWED_METHODS,
    OTHER_ACTOR,
    REACHABLE_INNER_ERRORS,
    RELAY_METHOD,
    RELAY_OWN_ERRORS,
    RelayProxyApp,
    envelope,
    expected_send_idempotency_key,
    inner_frame,
    sample_inner_params,
    sample_inner_result,
)

ROOT = Path(__file__).resolve().parents[6]


def _binding():
    binding = METHOD_REGISTRY.get(RELAY_METHOD)
    assert binding is not None, f"{RELAY_METHOD} is not registered in METHOD_REGISTRY"
    return binding


def test_allowlist_has_exact_fifteen_methods_and_excludes_recursive_relay() -> None:
    """Confirm the worker channel allowlist is unchanged and excludes recursion."""

    assert METHOD_PARAMS == EXPECTED_ALLOWED_METHODS
    assert WORKER_CHANNEL_METHODS == frozenset(METHOD_PARAMS)
    assert len(METHOD_PARAMS) == 15
    assert RELAY_METHOD not in METHOD_PARAMS


def test_method_registry_contains_no_worker_relay_checker_bypass() -> None:
    """Confirm MethodRegistry does not special-case worker.channel.request."""

    for fn in (
        MethodRegistry.invoke,
        MethodRegistry._check_declared_error,
        MethodRegistry._refuse_invalid,
    ):
        assert RELAY_METHOD not in inspect.getsource(fn)


def test_worker_channel_request_is_registered_and_retired_from_router_only() -> None:
    """Pin registration and ledger retirement without global registry counts."""

    assert RELAY_METHOD in METHOD_REGISTRY.names
    assert METHOD_REGISTRY.get(RELAY_METHOD) is not None
    assert RELAY_METHOD in MIGRATED_METHODS
    assert RELAY_METHOD not in ROUTER_ONLY_METHODS
    baseline = json.loads(
        (ROOT / "scripts/ci/legacy-method-baseline.json").read_text(encoding="utf-8")
    )
    assert RELAY_METHOD not in baseline["methods"]


def test_declaration_metadata_preserves_ipc_only_mutating_never_retry_contract() -> (
    None
):
    """Pin MethodSpec metadata, envelope schema, result schema, and error set."""

    spec = _binding().spec
    validate_method_spec(spec)
    assert spec.name == RELAY_METHOD
    assert spec.owner.startswith("daemon.")
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is True
    assert spec.retry == "never"
    assert spec.idempotency is not None
    assert spec.idempotency.mode == "never"
    assert bool(set(spec.audience) & {"bound-agent", "internal"})
    assert set(spec.audience) <= {"local-operator", "bound-agent", "internal"}

    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema["properties"]) == ENVELOPE_FIELDS
    assert set(spec.params_schema.get("required", ())) == ENVELOPE_FIELDS
    assert spec.params_schema.get("additionalProperties") is False
    validator = Draft202012Validator(spec.params_schema)
    valid = envelope(inner_frame("identity.whoami"))
    assert validator.is_valid(valid)
    assert not validator.is_valid({**valid, "extra": 1})
    for missing in ENVELOPE_FIELDS:
        incomplete = dict(valid)
        del incomplete[missing]
        assert not validator.is_valid(incomplete)

    assert spec.result_schema["type"] == "object"
    declared_errors = {error.code for error in spec.errors}
    assert RELAY_OWN_ERRORS <= declared_errors
    assert REACHABLE_INNER_ERRORS <= declared_errors


def test_legacy_serving_branch_retires_while_stats_membership_remains() -> None:
    """Confirm the exact inline serving branch retires while stats stay tracked."""

    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    assert f'if method == "{RELAY_METHOD}":' not in source
    assert RELAY_METHOD in ipc_router._IPC_STATS_METHODS


@pytest.mark.parametrize("inner_method", sorted(EXPECTED_ALLOWED_METHODS))
@pytest.mark.parametrize("outer_origin", [None, "ipc", "adapter"])
def test_registry_invoke_validates_allowed_methods_and_injects_worker_origin(
    inner_method: str, outer_origin: str | None
) -> None:
    """Verify all fifteen allowed methods pass registry invoke with origin='worker'."""

    params = sample_inner_params(inner_method)
    expected_result = sample_inner_result(inner_method)
    app = RelayProxyApp(
        inner_callback=lambda _m, _p, _origin: expected_result,
    )
    outer = envelope(inner_frame(inner_method, params, request_id="req-allow-1"))

    actual = METHOD_REGISTRY.invoke(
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
            DEFAULT_ACTOR, DEFAULT_SESSION, DEFAULT_EPOCH, "req-allow-1"
        )
    assert app.calls == [(inner_method, expected_forwarded, "worker")]


@pytest.mark.parametrize(
    ("code", "data"),
    [
        (ipc_errors.ROUTINE_SCHEMA_ERROR, None),
        (ipc_errors.VISIBILITY_ERROR, None),
        (ipc_errors.ENFORCEMENT_ERROR, None),
        (ipc_errors.WORKFLOW_UNAVAILABLE, None),
        (
            ipc_errors.SUMMARY_REQUIRED,
            {"field": "summary", "reason": "missing", "maxBytes": 512},
        ),
        (
            ipc_errors.SUMMARY_REQUIRED,
            {"summaryBytes": 600, "maxBytes": 512},
        ),
        (ipc_errors.TARGET_UNRESOLVED, {"target": OTHER_ACTOR}),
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
def test_registry_invoke_retains_declared_inner_errors_and_data(
    code: str, data: dict[str, Any] | None
) -> None:
    """Verify declared inner DaemonRequestErrors pass through without folding."""

    def raise_inner(_method: str, _params: dict[str, Any], _origin: str | None) -> Any:
        raise DaemonRequestError(code, "inner domain refusal", data)

    app = RelayProxyApp(inner_callback=raise_inner)
    outer = envelope(inner_frame("identity.whoami"))

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, RELAY_METHOD, outer, trusted_message_origin="ipc")

    assert caught.value.code == code
    assert str(caught.value) == "inner domain refusal"
    assert caught.value.data == data


def test_registry_invoke_folds_undeclared_error_and_non_object_result() -> None:
    """Verify the registry checker still runs for worker.channel.request."""

    error_marker = "undeclared-relay-error-marker-84a1"
    result_marker = "non-object-relay-result-marker-84a1"

    def raise_undeclared(
        _method: str, _params: dict[str, Any], _origin: str | None
    ) -> Any:
        raise DaemonRequestError("SYNTHETIC_RELAY_UNDECLARED", error_marker)

    failing_app = RelayProxyApp(inner_callback=raise_undeclared)
    with pytest.raises(DaemonRequestError) as caught_error:
        METHOD_REGISTRY.invoke(
            failing_app,
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami")),
            trusted_message_origin="ipc",
        )
    assert caught_error.value.code == ipc_errors.DAEMON_ERROR
    assert error_marker not in str(caught_error.value)

    bad_result_app = RelayProxyApp(
        inner_callback=lambda _m, _p, _o: [result_marker],
    )
    with pytest.raises(DaemonRequestError) as caught_result:
        METHOD_REGISTRY.invoke(
            bad_result_app,
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami")),
            trusted_message_origin="ipc",
        )
    assert caught_result.value.code == ipc_errors.DAEMON_ERROR
    assert result_marker not in str(caught_result.value)


@pytest.mark.parametrize("outer_origin", [None, "ipc", "worker", "daemon"])
def test_registry_invoke_enforces_envelope_recursion_and_fence_refusals(
    outer_origin: str | None,
) -> None:
    """Confirm envelope, allowlist, recursion, and fence checks cannot be bypassed."""

    app = RelayProxyApp()
    nested = envelope(
        inner_frame(RELAY_METHOD, envelope(inner_frame("identity.whoami")))
    )
    with pytest.raises((DaemonRequestError, WorkerChannelError)) as recursive:
        METHOD_REGISTRY.invoke(
            app, RELAY_METHOD, nested, trusted_message_origin=outer_origin
        )
    assert recursive.value.code == ipc_errors.METHOD_NOT_FOUND
    assert str(recursive.value) == "Method unavailable on the worker channel"
    assert app.calls == []

    for disallowed in DISALLOWED_INNER_METHODS[:5]:
        with pytest.raises((DaemonRequestError, WorkerChannelError)) as refused:
            METHOD_REGISTRY.invoke(
                app,
                RELAY_METHOD,
                envelope(inner_frame(disallowed)),
                trusted_message_origin=outer_origin,
            )
        assert refused.value.code == ipc_errors.METHOD_NOT_FOUND
        assert str(refused.value) == "Method unavailable on the worker channel"

    with pytest.raises(DaemonRequestError) as bad_envelope:
        METHOD_REGISTRY.invoke(
            app,
            RELAY_METHOD,
            {**envelope(inner_frame("identity.whoami")), "extra": True},
            trusted_message_origin=outer_origin,
        )
    assert bad_envelope.value.code == ipc_errors.INVALID_ARGUMENT
    assert str(bad_envelope.value) == "Invalid worker envelope"

    with pytest.raises(DaemonRequestError) as stale_epoch:
        METHOD_REGISTRY.invoke(
            app,
            RELAY_METHOD,
            envelope(inner_frame("identity.whoami"), daemon_epoch="wrong-epoch"),
            trusted_message_origin=outer_origin,
        )
    assert stale_epoch.value.code == ipc_errors.STALE_SESSION
    assert app.calls == []
