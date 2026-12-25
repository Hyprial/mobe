"""Issue #1462: provider failures reach the caller with a closed reason and a safe log line."""

import json
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.provider.magpie.accounts import MagpieAccounts
from mobe.core.edge.api.request_catalog.provider_accounts import UNAVAILABLE_REASONS
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import DaemonRequestError, ipc_errors

SENTINEL = "sk-issue-1462-sentinel-value"


def _app(accounts):
    records = []
    log = lambda *args, **fields: records.append((args, fields))  # noqa: E731
    port = MagpieAccounts(SimpleNamespace(), policy=SimpleNamespace(), log=log)
    for name, value in vars(accounts).items():
        setattr(port, name, value)
    return SimpleNamespace(provider_accounts=port), records


def _failing(error):
    def read(*_args, **_kwargs):
        raise error

    return read


@pytest.mark.parametrize(("error", "reason"), [
    (ModelProviderError("gateway_response"), "gateway-response"),
    (ModelProviderError("gateway_response", detail="timeout"), "gateway-timeout"),
    (ModelProviderError("gateway_response", detail="directory_shape"), "directory-invalid"),
    (ModelProviderError("gateway_response", detail="directory_file_error"), "directory-file-error"),
    (ModelProviderError("gateway_response", detail="not-a-known-detail"), "gateway-response"),
    (ModelProviderError("gateway_offline"), "gateway-offline"),
    (ModelProviderError("gateway_identity"), "gateway-identity"),
    (ModelProviderError("authorization_rejected", gateway_status=401), "authorization-rejected"),
    (ModelProviderError("service_missing"), "service-missing"),
    (ModelProviderError("management_unavailable"), "management-unavailable"),
    (ModelProviderError("a_reason_added_later"), "unknown"),
])
def test_unmapped_failures_answer_a_declared_reason(error, reason):
    app, records = _app(SimpleNamespace(model_choices=_failing(error)))
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, "user.provider.models", {"harness": "codex"}, trusted_message_origin="ipc")
    assert refused.value.code == ipc_errors.SERVICE_UNAVAILABLE
    assert refused.value.data == {"reason": reason}
    assert reason in UNAVAILABLE_REASONS
    assert records == [(
        ("warn", "daemon", "provider.request.failed"),
        {"action": "models", "code": ipc_errors.SERVICE_UNAVAILABLE, "reason": reason,
         "gatewayStatus": error.gateway_status},
    )]


def test_guidance_from_the_gateway_replaces_the_general_message():
    failure = ModelProviderError("service_manager_unavailable", guidance="Open it first.")
    app, _ = _app(SimpleNamespace(model_choices=_failing(failure)))
    with pytest.raises(DaemonRequestError, match="Open it first.") as refused:
        METHOD_REGISTRY.invoke(app, "user.provider.models", {"harness": "codex"}, trusted_message_origin="ipc")
    assert refused.value.data == {"reason": "service-manager-unavailable"}


def test_every_provider_method_declares_the_reason_enum():
    for name in ("user.provider.models", "user.provider.catalog", "user.provider.list", "user.provider.update"):
        (declared,) = [e for e in METHOD_REGISTRY.get(name).spec.errors if e.code == ipc_errors.SERVICE_UNAVAILABLE]
        assert list(declared.data_schema["properties"]["reason"]["enum"]) == list(UNAVAILABLE_REASONS)


def test_mapped_failures_keep_their_code_and_still_log():
    app, records = _app(SimpleNamespace(list_accounts=_failing(ModelProviderError("target_not_found"))))
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, "user.provider.list", {}, trusted_message_origin="ipc")
    assert refused.value.code == ipc_errors.TARGET_NOT_FOUND
    assert refused.value.data is None
    assert records[0][1]["reason"] == "target-not-found"


@pytest.mark.parametrize("error", [
    RuntimeError(f"upstream echoed {SENTINEL}"),
    ModelProviderError("gateway_response"),
    ModelProviderError(f"leaked {SENTINEL}"),
])
def test_a_key_value_never_reaches_the_log_or_the_error(error):
    app, records = _app(SimpleNamespace(import_key=_failing(error)))
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(
            app, "user.provider.login",
            {"provider": "example", "kind": "api-key", "secret": SENTINEL},
            trusted_message_origin="ipc",
        )
    assert records and records[0][0][2] == "provider.request.failed"
    reply = json.dumps([refused.value.code, str(refused.value), refused.value.data])
    assert SENTINEL not in reply
    assert SENTINEL not in json.dumps(records, default=str)


def test_partial_choices_pass_the_result_schema_and_are_logged():
    reply = {"models": [{"kind": "group", "id": "group/work", "name": "Work"}], "partial": True}
    app, records = _app(SimpleNamespace(model_choices=lambda harness: reply))
    assert METHOD_REGISTRY.invoke(app, "user.provider.models", {"harness": "pi"}, trusted_message_origin="ipc") == reply
    assert records == [(("warn", "daemon", "provider.models.partial"), {"harness": "pi", "count": 1})]


def test_a_failing_log_never_replaces_the_reply():
    def broken(*_args, **_fields):
        raise OSError("disk full")

    port = MagpieAccounts(SimpleNamespace(), policy=SimpleNamespace(), log=broken)
    port.model_choices = _failing(ModelProviderError("gateway_offline"))
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(
            SimpleNamespace(provider_accounts=port), "user.provider.models", {"harness": "pi"},
            trusted_message_origin="ipc",
        )
    assert refused.value.data == {"reason": "gateway-offline"}
