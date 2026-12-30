from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.provider_accounts.examples import (
    EXAMPLES as ACCOUNT_EXAMPLES,
)
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.runtime.ports import ModelProviderError
from mobe.kernel import (
    DaemonRequestError,
    HttpBinding,
    IdentityBinding,
    ipc_errors,
    validate_method_example_sets,
)


def _sample_catalog():
    return {
        "choices": [
            {"provider": "demo", "label": "Demo API", "kind": "api-key"},
            {"provider": "demo-sub", "label": "Demo Subscription", "kind": "subscription"},
        ],
        "capabilities": [
            {
                "provider": "demo",
                "canImportKey": True,
                "canAddAccount": False,
                "canSetEnabled": False,
                "keys": [
                    {"keyId": "k1", "canRemove": True, "canSetEnabled": False},
                ],
                "accounts": [],
            },
            {
                "provider": "demo-managed",
                "canImportKey": False,
                "canAddAccount": False,
                "canSetEnabled": False,
                "keys": [
                    {"keyId": "mk1", "canRemove": False, "canSetEnabled": False},
                ],
                "accounts": [
                    {"accountId": "ma1", "canRemove": False, "canSetEnabled": False},
                ],
            },
        ],
    }


def test_model_choices_are_a_separate_read_with_no_credential_authority():
    method = "user.provider.models"
    spec = METHOD_REGISTRY.get(method).spec
    assert spec.http_exposed and not spec.mutates and spec.retry == "safe"
    assert spec.audience == ("local-operator",)
    calls = []
    response = {"models": [{"kind": "group", "id": "group/work", "name": "Work"}]}

    def read(harness):
        calls.append(harness)
        return response

    app = SimpleNamespace(provider_accounts=SimpleNamespace(model_choices=read))
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, method, {"harness": "pi"}, trusted_message_origin="agent")
    assert refused.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert not calls
    assert METHOD_REGISTRY.invoke(app, method, {"harness": "pi"}, trusted_message_origin="ipc") == response
    assert calls == ["pi"]


def test_enumeration_uses_composed_accounts_without_owner_store():
    accounts = SimpleNamespace(list_accounts=lambda provider=None: {"providers": []})
    assert METHOD_REGISTRY.invoke(
        SimpleNamespace(provider_accounts=accounts),
        "user.provider.list",
        {},
        trusted_message_origin="ipc",
    ) == {"providers": []}


def test_two_create_only_requests_in_one_daemon_save_once(tmp_path):
    from mobe.core.edge.adapters.provider.magpie.interface import MagpieAccounts, MagpieMutationPolicy

    saving = Event()
    competing = Event()
    overlapping_read = Event()
    rows = []
    saves = []

    def request(path, body=None):
        if path == "provider/save":
            saves.append(body.copy())
            saving.set()
            assert competing.wait(5)
            assert not overlapping_read.wait(0.2)
            ident = "demo" if not rows else "demo-2"
            rows.append(
                {"id": ident, "off": False, "keyList": [{"id": "first", "on": True}]}
            )
        else:
            assert path == "providers"
            if saving.is_set() and not rows:
                overlapping_read.set()
        return {"providers": rows.copy(), "presets": [{"id": "demo"}]}

    app = SimpleNamespace(
        provider_accounts=MagpieAccounts(
            SimpleNamespace(request=request), policy=MagpieMutationPolicy(tmp_path / "gateway-ledger.json")
        )
    )

    def invoke(secret):
        if secret == "second-key":
            competing.set()
        return METHOD_REGISTRY.invoke(
            app,
            "user.provider.login",
            {"provider": "demo", "kind": "api-key", "secret": secret, "new": True},
            trusted_message_origin="ipc",
        )

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(invoke, "first-key")
        if not saving.wait(2):
            first.result(timeout=5)
            pytest.fail("first request did not reach provider/save")
        second = pool.submit(invoke, "second-key")
        assert first.result(timeout=5) == {"state": "ready", "provider": "demo"}
        with pytest.raises(DaemonRequestError) as caught:
            second.result(timeout=5)
    assert caught.value.code == ipc_errors.MODEL_CONFIGURATION_CONFLICT
    assert [row["id"] for row in rows] == ["demo"]
    assert saves == [{"id": "demo", "preset": "demo", "key": "first-key", "new": True}]


def test_rotate_is_retired_and_worker_cannot_probe_the_account_catalog():
    assert "user.provider.rotate" not in METHOD_REGISTRY
    with pytest.raises(DaemonRequestError) as exc:
        METHOD_REGISTRY.invoke(
            object(),
            "user.provider.login",
            {"secret": "sentinel"},
            trusted_message_origin="worker",
        )
    assert exc.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert "sentinel" not in str(exc.value)


@pytest.mark.parametrize(
    "action,params",
    [
        ("login", {"provider": "demo", "kind": "api-key", "secret": "sensitive-input"}),
        (
            "login.callback",
            {
                "operationId": "flow1",
                "callbackUrl": "https://example.test/?code=sensitive-input",
            },
        ),
    ],
)
def test_account_error_does_not_return_upstream_body_or_write_only_value(
    action, params, caplog
):
    def fail(*args, **kwargs):
        raise ValueError("sensitive-input at /example/private")

    app = SimpleNamespace(
        provider_accounts=SimpleNamespace(callback=fail, import_key=fail)
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app, "user.provider." + action, params, trusted_message_origin="ipc"
        )
    assert caught.value.code == ipc_errors.DAEMON_ERROR
    assert caught.value.data is None and caught.value.__context__ is None
    assert "sensitive-input" not in str(caught.value) + caplog.text


@pytest.mark.parametrize(
    "flow, code, text",
    [
        ({"agent": "claude"}, ipc_errors.MODEL_CONFIGURATION_CONFLICT, "magpie accounts add claude"),
        ({}, ipc_errors.TARGET_NOT_FOUND, "Start the sign-in again"),
        ({"agent": 7}, ipc_errors.TARGET_NOT_FOUND, "Start the sign-in again"),
    ],
    ids=["claude", "missing", "number"],
)
def test_refused_callback_says_what_to_do_and_never_the_address(tmp_path, flow, code, text):
    from mobe.core.edge.adapters.provider.magpie.interface import MagpieAccounts, MagpieMutationPolicy

    sent = []
    logged = []

    def request(path, body=None):
        sent.append((path, body))
        return {"id": "flow1", "state": "waiting", **flow}

    app = SimpleNamespace(
        provider_accounts=MagpieAccounts(
            SimpleNamespace(request=request),
            policy=MagpieMutationPolicy(tmp_path / "gateway-ledger.json"),
            log=lambda *args, **fields: logged.append((args, fields)),
        )
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "user.provider.login.callback",
            {"operationId": "flow1", "callbackUrl": "https://example.test/?code=sensitive-input"},
            trusted_message_origin="ipc",
        )

    assert caught.value.code == code
    assert text in str(caught.value)
    assert sent == [("signin/flow1", None)]
    assert len(logged) == 1
    assert "sensitive-input" not in f"{caught.value} {caught.value.data} {logged}"


def test_provider_catalog_spec_migration_and_examples():
    assert "user.provider.catalog" in METHOD_REGISTRY
    assert "user.provider.catalog" in MIGRATED_METHODS
    assert set(METHOD_REGISTRY.names) == MIGRATED_METHODS
    assert "user.provider.setEnabled" in METHOD_REGISTRY

    binding = METHOD_REGISTRY.get("user.provider.catalog")
    assert binding is not None
    spec = binding.spec
    assert spec.mode == "unary"
    assert spec.mutates is False
    assert spec.retry == "safe"
    assert spec.audience == ("local-operator",)
    assert spec.http_exposed is True
    assert spec.http_binding == HttpBinding(IdentityBinding("none"))
    assert spec.params_schema["additionalProperties"] is False
    assert set(spec.params_schema["properties"]) == {"includeDirectory", "connectOnly"}
    assert not spec.params_schema["required"]
    assert "directory" in spec.result_schema["properties"]
    assert spec.result_schema["additionalProperties"] is False
    assert set(spec.result_schema["required"]) == {"choices", "capabilities"}

    login_props = METHOD_REGISTRY.get("user.provider.login").spec.params_schema["properties"]
    assert login_props["secret"]["writeOnly"] is True
    assert set(login_props) == {"provider", "kind", "secret", "new"}
    callback_props = METHOD_REGISTRY.get("user.provider.login.callback").spec.params_schema["properties"]
    assert callback_props["callbackUrl"]["writeOnly"] is True
    list_spec = METHOD_REGISTRY.get("user.provider.list").spec
    assert set(list_spec.params_schema["properties"]) == {"provider", "connectOnly"}
    assert set(list_spec.result_schema["properties"]) == {"providers"}
    provider = list_spec.result_schema["properties"]["providers"]["items"]
    assert "icon" not in provider["required"]
    assert provider["properties"]["icon"]["pattern"] == "^[a-z0-9][a-z0-9-]{0,63}$"

    validated = validate_method_example_sets(METHOD_REGISTRY.specs, ACCOUNT_EXAMPLES)
    by_method = {item.method: item for item in validated}
    assert "user.provider.catalog" in by_method
    catalog_examples = by_method["user.provider.catalog"]
    kinds = {case.kind for case in catalog_examples.cases}
    assert {"success", "empty", "invalid-params", "domain-error"} <= kinds
    for case in catalog_examples.cases:
        if case.result is None:
            continue
        for entry in case.result["capabilities"]:
            ordinary = entry["provider"] == "example"
            assert entry["canSetEnabled"] is ordinary
            for key in entry["keys"]:
                assert key["canSetEnabled"] is ordinary
            for account in entry["accounts"]:
                assert account["canSetEnabled"] is False


def test_provider_catalog_opts_into_the_directory_explicitly():
    result = {**_sample_catalog(), "directory": {"providers": [], "presets": []}}
    calls = []

    def read(*, include_directory):
        calls.append(include_directory)
        return result

    assert METHOD_REGISTRY.invoke(
        SimpleNamespace(provider_accounts=SimpleNamespace(catalog=read)),
        "user.provider.catalog", {"includeDirectory": True}, trusted_message_origin="ipc",
    ) == result
    assert calls == [True]


def test_provider_catalog_calls_port_without_args_and_returns_closed_shape():
    calls = []
    expected = _sample_catalog()

    def catalog(*args, **kwargs):
        calls.append((args, kwargs))
        return expected

    app = SimpleNamespace(provider_accounts=SimpleNamespace(catalog=catalog))
    result = METHOD_REGISTRY.invoke(
        app,
        "user.provider.catalog",
        {},
        trusted_message_origin="ipc",
    )
    assert calls == [((), {})]
    assert result == expected

    empty_app = SimpleNamespace(
        provider_accounts=SimpleNamespace(catalog=lambda: {"choices": [], "capabilities": []})
    )
    assert METHOD_REGISTRY.invoke(
        empty_app,
        "user.provider.catalog",
        {},
        trusted_message_origin="ipc",
    ) == {"choices": [], "capabilities": []}


@pytest.mark.parametrize(
    "bad_result",
    [
        {"choices": []},
        {"choices": [], "capabilities": [], "extra": True},
        {"choices": [{"provider": "demo", "label": "Demo", "kind": "other"}], "capabilities": []},
        {
            "choices": [{"provider": "demo", "label": "Demo", "kind": "api-key", "extra": 1}],
            "capabilities": [],
        },
        {
            "choices": [],
            "capabilities": [
                {
                    "provider": "demo",
                    "canImportKey": True,
                    "canAddAccount": False,
                    "keys": [],
                    "accounts": [],
                }
            ],
        },
        {
            "choices": [],
            "capabilities": [
                {
                    "provider": "demo",
                    "canImportKey": True,
                    "canAddAccount": False,
                    "canSetEnabled": False,
                    "keys": [{"keyId": "k1", "canRemove": True}],
                    "accounts": [],
                }
            ],
        },
        {
            "choices": [],
            "capabilities": [
                {
                    "provider": "demo",
                    "canImportKey": True,
                    "canAddAccount": False,
                    "canSetEnabled": False,
                    "keys": [],
                    "accounts": [
                        {
                            "accountId": "a1",
                            "canRemove": False,
                            "canSetEnabled": False,
                            "extra": True,
                        }
                    ],
                }
            ],
        },
    ],
)
def test_provider_catalog_rejects_malformed_result(bad_result):
    app = SimpleNamespace(provider_accounts=SimpleNamespace(catalog=lambda: bad_result))
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "user.provider.catalog",
            {},
            trusted_message_origin="ipc",
        )
    assert caught.value.code == ipc_errors.DAEMON_ERROR


@pytest.mark.parametrize("origin", [None, "worker", "http", "daemon"])
def test_provider_catalog_preauthorize_refuses_non_ipc_origin(origin):
    calls = []
    app = SimpleNamespace(
        provider_accounts=SimpleNamespace(catalog=lambda: calls.append("called") or _sample_catalog())
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "user.provider.catalog",
            {},
            trusted_message_origin=origin,
        )
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
    assert calls == []


@pytest.mark.parametrize("key", ["actor", "sessionRef"])
def test_provider_catalog_answers_identity_params_with_its_closed_schema(key):
    calls = []
    app = SimpleNamespace(
        provider_accounts=SimpleNamespace(catalog=lambda: calls.append("called") or _sample_catalog())
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "user.provider.catalog",
            {key: "agent:demo", "unexpected": 1},
            trusted_message_origin="ipc",
        )
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert calls == []


def test_provider_catalog_rejects_invalid_params_without_calling_port():
    calls = []
    app = SimpleNamespace(
        provider_accounts=SimpleNamespace(catalog=lambda: calls.append("called") or _sample_catalog())
    )
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            "user.provider.catalog",
            {"provider": "demo"},
            trusted_message_origin="ipc",
        )
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert calls == []


@pytest.mark.parametrize(
    "method,params,port_attr",
    [
        (
            "user.provider.login",
            {"provider": "demo-managed", "kind": "api-key", "secret": "sensitive-key"},
            "import_key",
        ),
        (
            "user.provider.login",
            {
                "provider": "demo-managed",
                "kind": "api-key",
                "secret": "sensitive-key",
                "new": True,
            },
            "import_key",
        ),
        (
            "user.provider.login",
            {"provider": "demo-managed", "kind": "subscription"},
            "begin",
        ),
        (
            "user.provider.logout",
            {"provider": "demo-managed", "keyId": "mk1"},
            "logout",
        ),
        (
            "user.provider.logout",
            {"provider": "demo-managed", "accountId": "ma1"},
            "logout",
        ),
    ],
)
def test_managed_provider_error_maps_to_conflict_and_allows_read_recovery(
    method, params, port_attr, caplog
):
    def refuse(*args, **kwargs):
        raise ModelProviderError("managed_provider")

    catalog_data = _sample_catalog()
    list_data = {
        "providers": [
            {
                "provider": "demo-managed",
                "enabled": True,
                "keys": [{"keyId": "mk1", "enabled": True}],
                "accounts": [{"accountId": "ma1", "enabled": True}],
            }
        ]
    }
    accounts = SimpleNamespace(
        import_key=refuse,
        begin=refuse,
        logout=refuse,
        catalog=lambda: catalog_data,
        list_accounts=lambda provider=None: list_data,
    )
    assert callable(getattr(accounts, port_attr))
    app = SimpleNamespace(provider_accounts=accounts)

    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(
            app,
            method,
            params,
            trusted_message_origin="ipc",
        )
    assert caught.value.code == ipc_errors.MODEL_CONFIGURATION_CONFLICT
    assert caught.value.data is None and caught.value.__context__ is None
    assert "sensitive-key" not in str(caught.value) + caplog.text

    recovered_catalog = METHOD_REGISTRY.invoke(
        app,
        "user.provider.catalog",
        {},
        trusted_message_origin="ipc",
    )
    managed = next(
        row for row in recovered_catalog["capabilities"] if row["provider"] == "demo-managed"
    )
    assert managed["canImportKey"] is False
    assert managed["canAddAccount"] is False
    assert managed["canSetEnabled"] is False
    assert all(
        not key["canRemove"] and not key["canSetEnabled"] for key in managed["keys"]
    )
    assert all(
        not account["canRemove"] and not account["canSetEnabled"]
        for account in managed["accounts"]
    )
    assert METHOD_REGISTRY.invoke(
        app,
        "user.provider.list",
        {},
        trusted_message_origin="ipc",
    ) == list_data


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("catalog", {}),
        ("login", {"provider": "demo", "kind": "subscription"}),
        ("login", {"provider": "demo", "kind": "api-key", "secret": "sample-input"}),
        ("logout", {"provider": "demo", "keyId": "sample-id"}),
    ],
)
def test_grant_ledger_unreadable_is_a_declared_local_store_failure(method, params):
    def unreadable(*args, **kwargs):
        raise ModelProviderError("grant_ledger_unreadable")

    accounts = SimpleNamespace(catalog=unreadable, begin=unreadable, import_key=unreadable, logout=unreadable)
    name = f"user.provider.{method}"
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(
            SimpleNamespace(provider_accounts=accounts), name, params, trusted_message_origin="ipc"
        )
    error = refused.value
    assert error.code == ipc_errors.PROVIDER_STORE_UNAVAILABLE
    assert error.data == {"reason": "grant-ledger-unreadable"}
    assert "grant ledger" in str(error).lower()
    assert "sample-input" not in str(error) and error.__context__ is None
    declared = {entry.code: entry for entry in METHOD_REGISTRY.get(name).spec.errors}
    assert declared[error.code].data_schema["properties"]["reason"]["const"] == error.data["reason"]


@pytest.mark.parametrize(
    "record",
    [b"invalid", b'{"version":true,"owned":[]}', b'{"version":1,"owned":[],"owned":[]}'],
)
def test_real_unreadable_grant_ledger_is_not_an_empty_catalog(tmp_path, monkeypatch, record):
    from mobe.core.app.composition import build_provider_accounts
    from mobe.core.edge.adapters.provider.magpie.interface import MagpieManagement
    from mobe.kernel import secure_private_directory, write_private_file_atomic

    ledger_dir = secure_private_directory(tmp_path / "service-grants", create=True)
    write_private_file_atomic(ledger_dir / "gateway-ledger.json", record)
    monkeypatch.setattr(MagpieManagement, "request", lambda *args: {"providers": [], "presets": []})
    app = SimpleNamespace(provider_accounts=build_provider_accounts(tmp_path))
    with pytest.raises(DaemonRequestError) as refused:
        METHOD_REGISTRY.invoke(app, "user.provider.catalog", {}, trusted_message_origin="ipc")
    assert refused.value.code == ipc_errors.PROVIDER_STORE_UNAVAILABLE
    assert refused.value.data == {"reason": "grant-ledger-unreadable"}


def test_f16_05_impact_is_read_only_for_local_operator():
    method = "user.provider.impact"
    assert method in MIGRATED_METHODS
    spec = METHOD_REGISTRY.get(method).spec
    assert not spec.mutates and spec.retry == "safe"
    assert spec.audience == ("local-operator",)
    assert spec.http_exposed and "connectOnly" not in spec.params_schema["properties"]
    params = {"provider": "example", "scope": "provider", "action": "disable"}
    app = SimpleNamespace(provider_accounts=SimpleNamespace(
        impact=lambda read, **target: {**target, "affected": read(), "possible": [], "complete": True,
                                       "change": "write", "lastEnabled": "unknown", "impactVersion": "a" * 64},
    ), model_impact_members=lambda: [])
    response = METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="ipc")
    assert response["provider"] == "example" and response["affected"] == []
    with pytest.raises(DaemonRequestError) as caught:
        METHOD_REGISTRY.invoke(app, method, params, trusted_message_origin="remote")
    assert caught.value.code == ipc_errors.LOCAL_OPERATOR_REQUIRED
