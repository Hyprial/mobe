import inspect
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from threading import Event, Lock

import pytest

from mobe.core.edge.adapters.provider.magpie.accounts import MagpieAccounts
from mobe.core.edge.adapters.provider.magpie.grants import (
    MagpieMutationPolicy,
    OwnedOrigin,
    provider_id,
)
from mobe.core.runtime.ports import ModelProviderError


class FakePolicy:
    def __init__(self, protected=()):
        self.protected_ids = set(protected)
        self.lock = Lock()
        self.guard_entries = 0

    @contextmanager
    def guard(self):
        with self.lock:
            self.guard_entries += 1
            yield

    def require_readable(self):
        return frozenset(self.protected_ids)

    def protected(self, provider):
        return provider in self.require_readable()


class Management:
    def __init__(self):
        self.row = {
            "id": "vendor",
            "off": False,
            "keyList": [
                {"id": key, "on": True, "masked": "private"} for key in ("one", "two")
            ],
            "account": {
                "agent": "subscription",
                "logins": [
                    {"user": user, "on": True, "token": "private"}
                    for user in ("alice", "bob")
                ],
            },
            "headers": {"Authorization": "private"},
        }
        self.calls = []

    def request(self, path, body=None):
        self.calls.append((path, body))
        if path == "providers":
            return {"providers": [deepcopy(self.row)]}
        if path == "keys/remove":
            assert body == {"id": "vendor", "ref": "two"}
            self.row["keyList"].pop()
        elif path == "login/forget":
            assert body == {"agent": "subscription", "user": "bob"}
            self.row["account"]["logins"].pop()
        elif path == "signin":
            assert body == {"agent": "subscription"}
            return {
                "id": "flow-1",
                "state": "waiting",
                "url": "https://example.test/device",
                "code": "AB-CD",
                "proxy": "private",
                "error": "private",
            }
        elif path == "keys/import":
            assert body == {"id": "vendor", "key": "synthetic-input"}
            return {"added": 1, "headers": {"Authorization": "private"}}
        else:
            assert path == "signin/flow-1/cancel"
        return {}


def test_list_projects_only_account_references_and_enabled_state():
    accounts = MagpieAccounts(Management(), policy=FakePolicy())
    assert accounts.list_accounts() == {
        "providers": [
            {
                "provider": "vendor",
                "enabled": True,
                "keys": [{"keyId": key, "enabled": True} for key in ("one", "two")],
                "accounts": [
                    {"accountId": user, "enabled": True} for user in ("alice", "bob")
                ],
            }
        ]
    }


@pytest.mark.parametrize(
    ("field", "removed", "remaining"),
    [
        ("keyId", "two", "one"),
        ("accountId", "bob", "alice"),
    ],
)
def test_remove_targets_one_entry_and_reads_back(field, removed, remaining):
    management = Management()
    accounts = MagpieAccounts(management, policy=FakePolicy())
    target = {"provider": "vendor", field: removed}
    assert accounts.logout(**target) == {**target, "state": "removed"}
    assert management.calls[0] == management.calls[-1] == ("providers", None)
    assert remaining in str(accounts.list_accounts())


def test_key_import_and_signin_disclose_only_the_declared_result():
    accounts = MagpieAccounts(Management(), policy=FakePolicy())
    assert accounts.import_key("vendor", "synthetic-input") == {
        "state": "ready",
        "provider": "vendor",
    }
    assert accounts.begin("subscription") == {
        "operationId": "flow-1",
        "state": "waiting",
        "verificationUrl": "https://example.test/device",
        "userCode": "AB-CD",
    }
    assert (
        accounts.cancel("flow-1")
        == accounts.cancel("flow-1")
        == {"operationId": "flow-1", "accepted": True}
    )


@pytest.mark.parametrize("extra", [[], ["demo-2"]])
def test_first_import_creates_a_preset_and_checks_the_saved_id(extra):
    calls = []

    def request(path, body=None):
        calls.append(path)
        if path == "providers":
            return {"providers": [], "presets": [{"id": "demo"}]}
        assert path == "provider/save"
        assert body == {"id": "demo", "preset": "demo", "key": "sample", "new": True}
        return {
            "providers": [
                {"id": ident, "off": False, "keyList": [{"id": "one", "on": True}]}
                for ident in ["demo", *extra]
            ]
        }

    management = Management()
    management.request = request
    accounts = MagpieAccounts(management, policy=FakePolicy())
    if extra:
        with pytest.raises(ModelProviderError, match="outcome_unknown"):
            accounts.import_key("demo", "sample")
    else:
        assert accounts.import_key("demo", "sample") == {
            "provider": "demo",
            "state": "ready",
        }
    assert calls == ["providers", "provider/save"]


def test_unknown_preset_is_rejected_before_save():
    management = Management()
    with pytest.raises(ModelProviderError, match="unknown_preset"):
        MagpieAccounts(management, policy=FakePolicy()).import_key("absent", "sample")
    assert management.calls == [("providers", None)]


def test_partial_catalog_cannot_confirm_absence():
    management = Management()
    management.request = lambda *args: {"providers": [], "fileError": "/private/path"}
    with pytest.raises(ModelProviderError, match="gateway_response"):
        MagpieAccounts(management, policy=FakePolicy()).list_accounts()


def test_callback_reads_that_flow_and_drops_tokens():
    calls = []

    def request(path, body=None):
        calls.append((path, body))
        if body:
            return {}
        return {"id": "one", "state": "done", "access_token": "private"}

    management = Management()
    management.request = request
    result = MagpieAccounts(management, policy=FakePolicy()).callback(
        "one", "http://localhost/callback?code=private"
    )
    assert calls == [
        ("signin/one/callback", {"url": "http://localhost/callback?code=private"}),
        ("signin/one", None),
    ]
    assert result == {"operationId": "one", "state": "done"}


@pytest.mark.parametrize("operation", ["../other", "two/other", "one?code=private"])
def test_operation_reference_cannot_change_management_route(operation):
    management = Management()
    with pytest.raises(ModelProviderError, match="invalid_operation"):
        MagpieAccounts(management, policy=FakePolicy()).status(operation)
    assert management.calls == []


def test_catalog_uses_single_read_allowlists_choices_and_projects_capabilities():
    state = {
        "presets": [
            {"id": "demo", "name": "Opaque Label", "baseUrl": "https://example.test/raw"},
            {"id": "demo", "name": "Duplicate"},
            {"id": "shared", "label": "Opaque"},
            {"id": "bad/preset"},
            {"id": "has space"},
            {"id": "-leading"},
            {"id": "a" * 129},
            {"id": "mobe-grant-0123456789abcdef01234567"},
            {"id": "MOBE-GRANT-uppercase"},
            {"id": "protected-preset"},
        ],
        "providers": [
            {
                "id": "vendor",
                "name": "Opaque Vendor",
                "off": False,
                "keyList": [{"id": "k1", "on": True, "masked": "private"}],
                "account": {
                    "agent": "subscription",
                    "logins": [{"user": "alice", "on": True, "token": "private"}],
                },
                "headers": {"Authorization": "private"},
            },
            {
                "id": "vendor-extra",
                "off": True,
                "keyList": [],
                "account": {"agent": "subscription", "logins": []},
            },
            {
                "id": "shared-sub",
                "off": False,
                "account": {"agent": "shared", "logins": [{"user": "carol", "on": False}]},
            },
            {
                "id": "key-only",
                "off": False,
                "keyList": [{"id": "k2", "on": False}],
            },
            {
                "id": "bad-agent-row",
                "off": False,
                "keyList": [{"id": "k3", "on": True}],
                "account": {
                    "agent": "bad/agent",
                    "logins": [{"user": "dave", "on": True}],
                },
            },
            {
                "id": "mobe-grant-0123456789abcdef01234567",
                "name": "mobe-grant-0123456789abcdef01234567",
                "off": False,
                "keyList": [{"id": "gk", "on": True}],
                "account": {
                    "agent": "grant-agent",
                    "logins": [{"user": "grant-user", "on": True}],
                },
            },
            {
                "id": "policy-managed",
                "off": False,
                "keyList": [{"id": "pk", "on": True}],
                "account": {
                    "agent": "policy-agent",
                    "logins": [{"user": "policy-user", "on": True}],
                },
            },
            {
                "id": "ambiguous-row",
                "name": "mobe-grant-fedcba9876543210fedcba98",
                "off": False,
                "keyList": [{"id": "ak", "on": True}],
                "account": {
                    "agent": "ambiguous-agent",
                    "logins": [{"user": "ambiguous-user", "on": True}],
                },
            },
        ],
    }
    management = Management()
    management.request = lambda path, body=None: (
        management.calls.append((path, body)) or deepcopy(state)
    )
    policy = FakePolicy(
        protected={
            "protected-preset",
            "policy-managed",
            "mobe-grant-0123456789abcdef01234567",
            "MOBE-GRANT-uppercase",
        }
    )
    result = MagpieAccounts(management, policy=policy).catalog()

    assert management.calls == [("providers", None)]
    assert result == {
        "choices": [
            {"provider": "demo", "label": "demo", "kind": "api-key"},
            {"provider": "shared", "label": "shared", "kind": "api-key"},
            {"provider": "subscription", "label": "subscription", "kind": "subscription"},
            {"provider": "shared", "label": "shared", "kind": "subscription"},
        ],
        "capabilities": [
            {
                "provider": "vendor",
                "canImportKey": True,
                "canAddAccount": True,
                "canSetEnabled": False,
                "keys": [{"keyId": "k1", "canRemove": True, "canSetEnabled": False}],
                "accounts": [{"accountId": "alice", "canRemove": True, "canSetEnabled": False}],
            },
            {
                "provider": "vendor-extra",
                "canImportKey": True,
                "canAddAccount": True,
                "canSetEnabled": False,
                "keys": [],
                "accounts": [],
            },
            {
                "provider": "shared-sub",
                "canImportKey": True,
                "canAddAccount": True,
                "canSetEnabled": False,
                "keys": [],
                "accounts": [{"accountId": "carol", "canRemove": True, "canSetEnabled": False}],
            },
            {
                "provider": "key-only",
                "canImportKey": True,
                "canAddAccount": False,
                "canSetEnabled": False,
                "keys": [{"keyId": "k2", "canRemove": True, "canSetEnabled": False}],
                "accounts": [],
            },
            {
                "provider": "bad-agent-row",
                "canImportKey": True,
                "canAddAccount": False,
                "canSetEnabled": False,
                "keys": [{"keyId": "k3", "canRemove": True, "canSetEnabled": False}],
                "accounts": [{"accountId": "dave", "canRemove": False, "canSetEnabled": False}],
            },
            {
                "provider": "mobe-grant-0123456789abcdef01234567",
                "canImportKey": False,
                "canAddAccount": False,
                "canSetEnabled": False,
                "keys": [{"keyId": "gk", "canRemove": False, "canSetEnabled": False}],
                "accounts": [{"accountId": "grant-user", "canRemove": False, "canSetEnabled": False}],
            },
            {
                "provider": "policy-managed",
                "canImportKey": False,
                "canAddAccount": False,
                "canSetEnabled": False,
                "keys": [{"keyId": "pk", "canRemove": False, "canSetEnabled": False}],
                "accounts": [{"accountId": "policy-user", "canRemove": False, "canSetEnabled": False}],
            },
            {
                "provider": "ambiguous-row",
                "canImportKey": False,
                "canAddAccount": False,
                "canSetEnabled": False,
                "keys": [{"keyId": "ak", "canRemove": False, "canSetEnabled": False}],
                "accounts": [{"accountId": "ambiguous-user", "canRemove": False, "canSetEnabled": False}],
            },
        ],
    }
    assert "Opaque" not in str(result)
    assert "private" not in str(result)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"providers": [], "fileError": "/private/path"},
        {"providers": None},
        {"providers": ["bad"]},
        {"providers": [], "presets": "bad"},
        {"providers": [], "presets": ["bad"]},
        {"providers": [], "presets": [{}]},
        {"providers": [], "presets": [{"id": 123}]},
        {"providers": [{"id": "bad/id", "off": False}]},
        {"providers": [{"id": "dup", "off": False}, {"id": "dup", "off": False}]},
        {"providers": [{"id": "vendor", "off": "no"}]},
        {"providers": [{"id": "vendor", "off": False, "account": "bad"}]},
    ],
)
def test_catalog_rejects_file_error_and_malformed_output(payload):
    management = Management()
    management.request = lambda *args: payload
    with pytest.raises(ModelProviderError, match="^gateway_response$"):
        MagpieAccounts(management, policy=FakePolicy()).catalog()


def test_begin_resolves_existing_subscription_agent_when_id_differs():
    management = Management()
    accounts = MagpieAccounts(management, policy=FakePolicy())
    assert accounts.begin("vendor") == {
        "operationId": "flow-1",
        "state": "waiting",
        "verificationUrl": "https://example.test/device",
        "userCode": "AB-CD",
    }
    assert management.calls == [
        ("providers", None),
        ("signin", {"agent": "subscription"}),
    ]


@pytest.mark.parametrize(
    ("provider", "protected"),
    [
        ("mobe-grant-0123456789abcdef01234567", None),
        ("MOBE-GRANT-mixed", None),
        ("vendor", ("vendor",)),
    ],
)
def test_reserved_namespace_and_policy_deny_ordinary_writes_before_management(
    tmp_path, provider, protected
):
    management = Management()
    policy = (
        MagpieMutationPolicy(tmp_path / "state" / "gateway-ledger.json")
        if protected is None
        else FakePolicy(protected)
    )
    accounts = MagpieAccounts(management, policy=policy)

    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.import_key(provider, "synthetic-input")
    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.logout(provider, keyId="one")
    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.logout(provider, accountId="alice")
    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.begin(provider)
    assert management.calls == []


def test_ambiguous_managed_row_denies_writes_before_mutating():
    management = Management()
    management.row["name"] = "mobe-grant-0123456789abcdef01234567"
    accounts = MagpieAccounts(management, policy=FakePolicy())

    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.import_key("vendor", "synthetic-input")
    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.logout("vendor", keyId="two")
    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.logout("vendor", accountId="bob")
    with pytest.raises(ModelProviderError, match="^managed_provider$"):
        accounts.begin("vendor")
    assert all(path == "providers" for path, _ in management.calls)


def test_policy_guard_serializes_account_mutations_with_grant_updates():
    policy = FakePolicy()
    management = Management()
    accounts = MagpieAccounts(management, policy=policy)
    held = Event()
    release = Event()

    def hold_guard_and_protect():
        with policy.guard():
            held.set()
            assert release.wait(5)
            policy.protected_ids.add("vendor")

    with ThreadPoolExecutor(2) as pool:
        holder = pool.submit(hold_guard_and_protect)
        assert held.wait(5)
        writer = pool.submit(accounts.import_key, "vendor", "synthetic-input")
        assert management.calls == []
        release.set()
        holder.result(timeout=5)
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            writer.result(timeout=5)
    assert management.calls == []
    assert policy.guard_entries >= 2


def test_catalog_handles_missing_presets_and_waits_for_concurrent_grant_withdrawal():
    grant_id = "mobe-grant-0123456789abcdef01234567"
    policy = FakePolicy(protected={grant_id})
    rows = [{"id": grant_id, "name": grant_id, "off": False, "keyList": []}]
    management = Management()
    management.request = lambda path, body=None: {"providers": deepcopy(rows)}
    accounts = MagpieAccounts(management, policy=policy)
    held = Event()
    release = Event()

    def withdraw_grant():
        with policy.guard():
            held.set()
            assert release.wait(5)
            rows.clear()
            policy.protected_ids.discard(grant_id)

    with ThreadPoolExecutor(2) as pool:
        holder = pool.submit(withdraw_grant)
        assert held.wait(5)
        reader = pool.submit(accounts.catalog)
        release.set()
        holder.result(timeout=5)
        assert reader.result(timeout=5) == {"choices": [], "capabilities": []}
    assert policy.guard_entries >= 2


def test_accounts_requires_keyword_only_policy():
    param = inspect.signature(MagpieAccounts.__init__).parameters["policy"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty

    with pytest.raises(TypeError):
        inspect.signature(MagpieAccounts).bind(Management())


def test_real_policy_allows_ordinary_writes_and_protects_owned_and_reserved(tmp_path):
    ledger = tmp_path / "state" / "gateway-ledger.json"
    ledger.parent.mkdir(mode=0o700)
    origin = OwnedOrigin("org-a", "grantor-b", "grant-c")
    owned_id = provider_id(origin)
    ledger.write_text(
        json.dumps({"version": 1, "owned": [[origin.org, origin.grantor, origin.grant_id]]})
    )
    ledger.chmod(0o600)

    policy = MagpieMutationPolicy(ledger)
    management = Management()
    original = management.request
    extra_rows = [
        {"id": owned_id, "name": owned_id, "off": False, "keyList": [{"id": "gk", "on": True}]},
        {
            "id": "ambiguous-row",
            "name": "mobe-grant-fedcba9876543210fedcba98",
            "off": False,
            "keyList": [{"id": "ak", "on": True}],
        },
    ]

    def request(path, body=None):
        if path == "providers":
            management.calls.append((path, body))
            return {
                "providers": [deepcopy(management.row), *deepcopy(extra_rows)],
                "presets": [
                    {"id": "demo"},
                    {"id": owned_id},
                    {"id": "mobe-grant-reserved"},
                ],
            }
        return original(path, body)

    management.request = request
    accounts = MagpieAccounts(management, policy=policy)

    catalog = accounts.catalog()
    assert catalog["choices"] == [
        {"provider": "demo", "label": "demo", "kind": "api-key"},
        {"provider": "subscription", "label": "subscription", "kind": "subscription"},
    ]
    by_provider = {row["provider"]: row for row in catalog["capabilities"]}
    assert by_provider["vendor"]["canImportKey"] is True
    assert by_provider[owned_id]["canImportKey"] is False
    assert by_provider["ambiguous-row"]["canImportKey"] is False

    assert accounts.import_key("vendor", "synthetic-input") == {
        "provider": "vendor",
        "state": "ready",
    }
    assert accounts.begin("vendor") == {
        "operationId": "flow-1",
        "state": "waiting",
        "verificationUrl": "https://example.test/device",
        "userCode": "AB-CD",
    }
    assert accounts.logout("vendor", keyId="two") == {
        "provider": "vendor",
        "keyId": "two",
        "state": "removed",
    }
    assert accounts.logout("vendor", accountId="bob") == {
        "provider": "vendor",
        "accountId": "bob",
        "state": "removed",
    }

    management.calls.clear()
    for managed_id in (owned_id, "mobe-grant-reserved", "MOBE-GRANT-mixed"):
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            accounts.import_key(managed_id, "synthetic-input")
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            accounts.begin(managed_id)
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            accounts.logout(managed_id, keyId="gk")
    assert management.calls == []


@pytest.mark.parametrize("setup", ["corrupt-json", "parent-file"])
@pytest.mark.parametrize("empty_catalog", [True, False], ids=["empty", "populated"])
def test_unreadable_ledger_raises_before_gateway_mutations(tmp_path, setup, empty_catalog):
    ledger = tmp_path / "state" / "gateway-ledger.json"
    if setup == "parent-file":
        ledger.parent.write_text("not a directory")
    else:
        ledger.parent.mkdir(mode=0o700)
        ledger.write_text("{")
        ledger.chmod(0o600)

    management = Management()
    if empty_catalog:
        management.request = lambda path, body=None: (
            management.calls.append((path, body)) or {"providers": [], "presets": []}
        )
    else:
        original = management.request

        def populated_request(path, body=None):
            if path == "providers":
                management.calls.append((path, body))
                return {
                    "providers": [
                        deepcopy(management.row),
                        {
                            "id": "mobe-grant-0123456789abcdef01234567",
                            "name": "mobe-grant-0123456789abcdef01234567",
                            "off": False,
                            "keyList": [{"id": "k1", "on": True}],
                        },
                    ],
                    "presets": [{"id": "demo"}],
                }
            return original(path, body)

        management.request = populated_request

    accounts = MagpieAccounts(management, policy=MagpieMutationPolicy(ledger))

    with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
        accounts.catalog()
    for target in ("vendor", "mobe-grant-0123456789abcdef01234567"):
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.import_key(target, "synthetic-input")
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.begin(target)
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.logout(target, keyId="two")
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.logout(target, accountId="bob")
    assert management.calls == []
