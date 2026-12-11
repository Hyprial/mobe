"""B3 declaration, binding, result-union and router-retirement pins."""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from mobe.core.app.application.messaging.visibility import _CONSUMER_METHODS
from mobe.core.edge.api.ipc import router as ipc_router
from mobe.core.edge.api.request_catalog import (
    METHOD_REGISTRY,
    MIGRATED_FAMILIES,
    MIGRATED_METHODS,
)
from mobe.core.edge.api.request_catalog.migration import ROUTER_ONLY_METHODS
from mobe.kernel import DaemonRequestError, ipc_errors
from mobe.kernel.impl.contracts.channels.worker_channel import METHOD_PARAMS

from .support import (
    COMMON_MESSAGE_ERRORS,
    CONSUMER_METHODS,
    CONSUMER_READ_METHODS,
    MESSAGE_METHODS,
    MUTATING_METHODS,
    PARAM_FIELDS,
    WORKER_RELAY_METHODS,
    ProxyApp,
    params_for,
    reply_results,
    result_for,
)


def _binding(method: str):
    binding = METHOD_REGISTRY.get(method)
    assert binding is not None, method
    return binding


def test_exactly_seven_methods_cross_from_router_only_to_declarations() -> None:
    expected = set(CONSUMER_METHODS)
    assert len(expected) == 7
    assert expected <= set(METHOD_REGISTRY.names)
    assert expected <= MIGRATED_METHODS
    assert expected.isdisjoint(ROUTER_ONLY_METHODS)
    assert "message" not in MIGRATED_FAMILIES
    assert "outbox" not in MIGRATED_FAMILIES


@pytest.mark.parametrize("method", CONSUMER_METHODS)
def test_declarations_keep_ipc_validation_retry_and_audience_semantics(method: str) -> None:
    spec = _binding(method).spec
    mutates = method in MUTATING_METHODS
    assert spec.mode == "unary"
    assert spec.http_exposed is False
    assert spec.http_binding is None
    assert spec.ipc_param_validation == "handler"
    assert spec.confirmation == "none"
    assert spec.mutates is mutates
    assert spec.retry == ("never" if mutates else "safe")
    assert spec.idempotency is not None
    assert spec.idempotency.mode == ("never" if mutates else "safe")
    assert spec.result_schema
    expected_audience = (
        {"local-operator", "bound-agent"}
        if method == "outbox.prune"
        else {"local-operator", "bound-agent", "adapter", "internal"}
    )
    assert set(spec.audience) == expected_audience


@pytest.mark.parametrize("method", CONSUMER_METHODS)
def test_legacy_params_stay_open_and_reach_the_handler(method: str) -> None:
    spec = _binding(method).spec
    assert spec.params_schema["type"] == "object"
    assert set(spec.params_schema["properties"]) == PARAM_FIELDS[method]
    assert spec.params_schema.get("additionalProperties") is not False
    params = params_for(method)
    params["legacyExtension"] = {"any": [None, True, 3, "value"]}
    assert Draft202012Validator(spec.params_schema).is_valid(params)
    app = ProxyApp()
    assert METHOD_REGISTRY.invoke(app, method, params) == result_for(method)
    assert len(app.calls) == 1
    called_method, forwarded, _origin = app.calls[0]
    assert called_method == method
    assert forwarded == params
    assert forwarded is not params


@pytest.mark.parametrize("value", [True, False, 1, 0, "true", None, {"legacy": True}])
def test_explicit_fetch_and_dry_run_keep_handler_owned_is_true_semantics(value: Any) -> None:
    for method, field in (("message.pending.list", "fetched"), ("outbox.prune", "dryRun")):
        params = params_for(method)
        params[field] = value
        spec = _binding(method).spec
        assert Draft202012Validator(spec.params_schema).is_valid(params)
        app = ProxyApp()
        METHOD_REGISTRY.invoke(app, method, params)
        assert app.calls[0][1][field] is value


def test_pending_wait_accepts_zero_and_unbounded_legacy_hold_values() -> None:
    spec = _binding("message.pending.wait").spec
    validator = Draft202012Validator(spec.params_schema)
    for hold_ms in (0, 1, 5_000, 60_000):
        params = params_for("message.pending.wait")
        params["holdMs"] = hold_ms
        assert validator.is_valid(params)
    for known in ([], ["one", "two"]):
        params = params_for("message.pending.wait")
        params["knownMessageIds"] = known
        assert validator.is_valid(params)


@pytest.mark.parametrize("method", MESSAGE_METHODS)
def test_message_bindings_forward_method_params_and_trusted_origin(method: str) -> None:
    params = params_for(method)
    app = ProxyApp()
    result = METHOD_REGISTRY.invoke(
        app, method, params, trusted_message_origin="adapter"
    )
    assert result == result_for(method)
    assert app.calls == [(method, params, "adapter")]
    assert app.calls[0][1] is not params


def test_outbox_prune_keeps_its_params_only_handler_signature() -> None:
    app = ProxyApp()
    params = params_for("outbox.prune")
    assert METHOD_REGISTRY.invoke(
        app, "outbox.prune", params, trusted_message_origin="worker"
    ) == result_for("outbox.prune")
    assert app.calls == [("outbox.prune", params, None)]


@pytest.mark.parametrize("method", CONSUMER_METHODS)
def test_producer_success_results_survive_registry_validation(method: str) -> None:
    expected = result_for(method)
    app = ProxyApp(result=expected)
    assert METHOD_REGISTRY.invoke(app, method, params_for(method)) == expected


@pytest.mark.parametrize("result", reply_results(), ids=lambda value: value.get("code", "success"))
def test_every_actual_reply_result_union_member_survives(result: dict[str, Any]) -> None:
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, "message.reply", reply_params_for_proxy()) == result


def reply_params_for_proxy() -> dict[str, Any]:
    return params_for("message.reply")


@pytest.mark.parametrize(
    "result",
    [
        {"ok": False, "messageId": "missing", "acknowledged": False, "code": "MESSAGE_ACK_UNAVAILABLE"},
        {"ok": True, "messageId": "settled", "acknowledged": True, "code": "MESSAGE_ALREADY_SETTLED"},
    ],
    ids=["unavailable", "already-settled"],
)
def test_ack_result_embedded_codes_survive(result: dict[str, Any]) -> None:
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, "message.ack", params_for("message.ack")) == result


@pytest.mark.parametrize("hint", ["ack", "keep"])
def test_settle_hint_vocabulary_is_not_closed_to_one_outcome(hint: str) -> None:
    result = result_for("message.settle_hint")
    result["hint"] = hint
    app = ProxyApp(result=result)
    assert METHOD_REGISTRY.invoke(app, "message.settle_hint", params_for("message.settle_hint")) == result


def test_pending_and_body_origin_detail_remains_producer_owned() -> None:
    for method in ("message.pending.list", "message.read_body"):
        expected = result_for(method)
        app = ProxyApp(result=expected)
        actual = METHOD_REGISTRY.invoke(app, method, params_for(method))
        if method == "message.pending.list":
            assert actual["messages"][0]["origin"]["producerExtension"] == {
                "future": [None, True, 3, "value"]
            }
        else:
            assert actual["origin"]["producerExtension"] == {
                "future": [None, True, 3, "value"]
            }


def test_legacy_null_summary_survives_pending_and_body_result_validation() -> None:
    for method in ("message.pending.list", "message.read_body"):
        expected = result_for(method)
        if method == "message.pending.list":
            expected["messages"][1]["summary"] = None
        else:
            expected["summary"] = None
        app = ProxyApp(result=expected)
        assert METHOD_REGISTRY.invoke(app, method, params_for(method)) == expected


@pytest.mark.parametrize("method", CONSUMER_METHODS)
def test_undeclared_top_level_result_is_refused_without_marker_leak(method: str) -> None:
    marker = "injected-result-marker-7f3d"
    app = ProxyApp(result={"ok": True, "unexpected": marker})
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params_for(method))
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert marker not in str(caught.value)


@pytest.mark.parametrize("method", CONSUMER_METHODS)
def test_observed_error_vocabulary_is_declared(method: str) -> None:
    declared = {error.code for error in _binding(method).spec.errors}
    if method == "outbox.prune":
        assert {ipc_errors.INVALID_ARGUMENT, ipc_errors.DAEMON_ERROR} <= declared
        return
    assert COMMON_MESSAGE_ERRORS <= declared
    if method == "message.read_body":
        assert ipc_errors.MESSAGE_BODY_UNAVAILABLE in declared
    if method == "message.reply":
        assert {
            ipc_errors.SUMMARY_REQUIRED,
            ipc_errors.MESSAGE_REPLY_RESOURCES_UNSUPPORTED,
            ipc_errors.MESSAGE_REPLY_UNAVAILABLE,
            ipc_errors.TARGET_IS_NODE,
            ipc_errors.TARGET_UNRESOLVED,
            ipc_errors.CONVERSATION_NOT_FOUND,
            ipc_errors.CONVERSATION_NOT_MEMBER,
        } <= declared


def test_consumer_and_worker_tables_remain_synchronized_without_new_authority() -> None:
    assert frozenset(CONSUMER_METHODS) & _CONSUMER_METHODS == CONSUMER_READ_METHODS
    assert "message.reply" not in _CONSUMER_METHODS
    assert frozenset(CONSUMER_METHODS) & frozenset(METHOD_PARAMS) == WORKER_RELAY_METHODS
    for method in WORKER_RELAY_METHODS:
        properties = set(_binding(method).spec.params_schema["properties"])
        assert set(METHOD_PARAMS[method]) <= properties
        assert {"actor", "sessionRef"} <= properties


def test_all_seven_legacy_branches_retire_but_stats_and_survivors_remain() -> None:
    source = inspect.getsource(ipc_router._IpcDispatchMixin.handle)
    for method in CONSUMER_METHODS:
        assert f'if method == "{method}":' not in source
        assert method in ipc_router._IPC_STATS_METHODS
    assert 'if method == "down":' in source
    assert 'if method == "worker.channel.request":' in source
    assert ipc_router._NAMES_CHECKED_BEFORE_REFUSAL == ("routine.",)
