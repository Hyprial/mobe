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
    version = None

    def open_session(self, *, connect_only=False):
        return self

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

    def request(self, path, body=None, *, connect_only=False):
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


def test_list_without_an_icon_keeps_the_original_shape():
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


def test_list_preserves_the_gateway_icon_name_without_other_metadata():
    management = Management()
    management.row.update(icon="deepseek-color", iconFrom="private", preset="private")
    accounts = MagpieAccounts(management, policy=FakePolicy())
    result = accounts.list_accounts("vendor")
    assert result["providers"][0]["icon"] == "deepseek-color"
    assert "private" not in json.dumps(result)
    assert management.calls == [("providers", None)]


@pytest.mark.parametrize(
    "icon",
    [
        None,
        42,
        {},
        "",
        "generic",
        "../icon",
        "file:abcdef0123456789.png",
        "https://",
        "data:image/svg+xml,bad",
        "kimi\n",
        "a" * 65,
    ],
)
def test_list_discards_non_builtin_icon_values_without_losing_the_row(icon):
    management = Management()
    management.row["icon"] = icon
    accounts = MagpieAccounts(management, policy=FakePolicy())
    (row,) = accounts.list_accounts()["providers"]
    assert row["provider"] == "vendor"
    assert "icon" not in row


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


@pytest.mark.parametrize(("extra", "kept"), [([], True), (["demo-2"], True), ([], False)])
def test_first_import_creates_a_preset_and_checks_the_saved_id(extra, kept):
    calls = []

    def request(path, body=None):
        calls.append(path)
        if path == "providers" and (len(calls) == 1 or not kept):
            return {"providers": [], "presets": [{"id": "demo"}]}
        if path == "providers":
            return {"providers": [{"id": "demo", "off": False, "keyList": [{"id": "one", "on": True}]}]}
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
    if extra or not kept:
        with pytest.raises(ModelProviderError, match="outcome_unknown"):
            accounts.import_key("demo", "sample")
    else:
        assert accounts.import_key("demo", "sample") == {
            "provider": "demo",
            "state": "ready",
        }
    assert calls == ["providers", "provider/save", *([] if extra else ["providers"])]


def test_unknown_preset_is_rejected_before_save():
    management = Management()
    with pytest.raises(ModelProviderError, match="unknown_preset"):
        MagpieAccounts(management, policy=FakePolicy()).import_key("absent", "sample")
    assert management.calls == [("providers", None)]


def test_partial_catalog_cannot_confirm_absence():
    management = Management()
    management.request = lambda path, *, connect_only: {"providers": [], "fileError": "/private/path"}
    with pytest.raises(ModelProviderError, match="gateway_response"):
        MagpieAccounts(management, policy=FakePolicy()).list_accounts()


def test_callback_reads_that_flow_and_drops_tokens():
    calls = []

    def request(path, body=None):
        calls.append((path, body))
        if body:
            return {}
        return {"id": "one", "agent": "codex", "state": "done", "access_token": "private"}

    management = Management()
    management.request = request
    result = MagpieAccounts(management, policy=FakePolicy()).callback(
        "one", "http://localhost/callback?code=private"
    )
    assert calls == [
        ("signin/one", None),
        ("signin/one/callback", {"url": "http://localhost/callback?code=private"}),
        ("signin/one", None),
    ]
    assert result == {"operationId": "one", "state": "done"}


def _signin_transport(agent):
    """A management transport that knows one vendor row and the flows it began."""
    management = Management()
    management.row["account"]["agent"] = agent

    def request(path, body=None):
        management.calls.append((path, body))
        if path == "providers":
            return {"providers": [deepcopy(management.row)]}
        if path == "signin":
            assert body == {"agent": agent}
            return {"id": "flow-1", "agent": agent, "state": "waiting"}
        if path == "signin/flow-1/callback":
            return {}
        assert path == "signin/flow-1" and body is None
        return {"id": "flow-1", "agent": agent, "state": "waiting"}

    management.request = request
    return management


def test_callback_for_a_claude_sign_in_is_refused_before_the_address_is_sent():
    management = _signin_transport("claude")
    MagpieAccounts(management, policy=FakePolicy()).begin("vendor")
    assert management.calls[-1] == ("signin", {"agent": "claude"})
    management.calls.clear()
    restarted = MagpieAccounts(management, policy=FakePolicy())

    with pytest.raises(ModelProviderError) as caught:
        restarted.callback("flow-1", "http://localhost/callback?code=private")

    assert caught.value.reason == "local_signin_only"
    assert management.calls == [("signin/flow-1", None)]
    assert "private" not in f"{caught.value} {caught.value.detail} {caught.value.guidance}"


@pytest.mark.parametrize(
    "flow",
    [{}, {"agent": None}, {"agent": ""}, {"agent": 7}, {"agent": ["claude"]}],
    ids=["missing", "null", "empty", "number", "list"],
)
def test_callback_is_refused_when_the_sign_in_does_not_say_whose_it_is(flow):
    management = Management()

    def request(path, body=None):
        management.calls.append((path, body))
        return {"id": "flow-1", "state": "waiting", **flow}

    management.request = request

    with pytest.raises(ModelProviderError) as caught:
        MagpieAccounts(management, policy=FakePolicy()).callback(
            "flow-1", "http://localhost/callback?code=private"
        )

    assert caught.value.reason == "unknown_signin"
    assert management.calls == [("signin/flow-1", None)]
    assert "private" not in f"{caught.value} {caught.value.detail} {caught.value.guidance}"


def test_callback_for_another_sign_in_is_forwarded_unchanged():
    management = _signin_transport("codex")
    accounts = MagpieAccounts(management, policy=FakePolicy())
    accounts.begin("vendor")
    management.calls.clear()

    result = accounts.callback("flow-1", "http://localhost/callback?code=private")

    assert result == {"operationId": "flow-1", "state": "waiting"}
    assert [call for call in management.calls if call[1] is not None] == [
        ("signin/flow-1/callback", {"url": "http://localhost/callback?code=private"})
    ]


@pytest.mark.parametrize("operation", ["../other", "two/other", "one?code=private"])
def test_operation_reference_cannot_change_management_route(operation):
    management = Management()
    with pytest.raises(ModelProviderError, match="invalid_operation"):
        MagpieAccounts(management, policy=FakePolicy()).status(operation)
    assert management.calls == []


def test_directory_is_opt_in_and_projects_only_the_current_management_read():
    management = Management()
    management.row.update(
        name="Fixture 3", host="vendor", ready=True, chosen=["demo"],
        models=[
            {"id": "demo", "name": "Demo", "on": True, "context": 8192, "headers": "private"},
            {"id": "alt", "on": False, "context": 0, "output": 512},
        ],
        fallback=["group/work", "partner/fallback"], unlisted=True, listOff=True,
        speaks=["chat"], proxy="private", chat="private",
        key={"set": True, "masked": "private", "optional": False},
    )
    state = {
        "providers": [management.row],
        "gateway": {"groups": [
            {"id": "group/work", "name": "Work", "context": 4096, "members": ["private"]},
            {"id": "auto/demo", "name": "Demo"},
        ]},
        "presets": [
            {"id": "vendor", "name": "Vendor API", "kind": "vendor", "icon": "kimi", "added": True, "chat": "private"},
            {"id": "blocked", "name": "private", "kind": "vendor"},
        ],
    }

    def read(path):
        management.calls.append(path)
        return state

    management.request = read
    port = MagpieAccounts(management, policy=FakePolicy({"blocked"}))
    original = port.catalog()
    assert "directory" not in original
    full = port.catalog(include_directory=True)
    assert management.calls == ["providers", "providers"]
    assert "private" not in json.dumps(full)
    directory = full.pop("directory")
    assert full == original
    assert directory["groups"] == [
        {"id": "group/work", "name": "Work", "context": 4096},
        {"id": "auto/demo", "name": "Demo"},
    ]
    assert directory["presets"] == [
        {"provider": "vendor", "name": "Vendor API", "category": "vendor", "icon": "kimi", "added": True}
    ]
    (row,) = directory["providers"]
    assert len(row.pop("revision")) == 64
    assert row == {
        "provider": "vendor", "name": "Fixture 3", "host": "vendor", "ready": True, "canEditModels": False,
        "subscription": True, "keyOptional": False, "hasKey": True, "mode": "selected",
        "unlisted": True, "listOff": True, "protocols": ["chat"],
        "models": [
            {"id": "demo", "name": "Demo", "on": True, "context": 8192},
            {"id": "alt", "name": "alt", "on": False, "output": 512},
        ],
        "fallback": ["group/work", "partner/fallback"],
    }
    management.row["ready"] = False
    assert port.catalog(include_directory=True)["directory"]["providers"][0]["ready"] is False


@pytest.mark.parametrize("bad", [None, 3, [{"id": "demo"}], [{"id": "demo", "on": "false"}]])
def test_directory_never_fabricates_empty_models_or_discloses_urls(bad):
    management = Management()
    management.row.update(
        host="user:private@vendor", name="https://private", models=bad,
        fallback=["group/work", "https://private"], iconFrom="private",
    )
    port = MagpieAccounts(management, policy=FakePolicy())
    directory = port.catalog(include_directory=True)["directory"]
    assert "private" not in json.dumps(directory)
    (row,) = directory["providers"]
    assert len(row.pop("revision")) == 64
    assert row == {"provider": "vendor", "name": "vendor", "subscription": True, "canEditModels": False}
    assert "groups" not in directory


def test_member_choices_use_exact_visible_ids_and_exclude_configuration():
    management = Management()
    management.visible_models = (
        "auto/demo", "group/team", "one/demo", "two/demo", "two/hidden",
        "disabled/demo", "unlisted/demo", "offline/demo", "missing/demo", "two/no-api",
    )
    row = {
        **management.row, "id": "one", "off": False, "name": "One", "ready": True,
        "icon": "kimi", "models": [
            {
                "id": "demo", "name": "Demo", "on": True, "context": 8192,
                "default": "private", "images": True, "imageSet": True,
                "efforts": ["low", "high"], "kept": ["high"],
            },
            {"id": "hidden", "on": False}, {"id": "absent", "on": True},
            {"id": "no-api", "on": True, "noAPI": True},
        ],
        "host": "private", "fallback": ["private"],
    }
    management.request = lambda path: {
        "providers": [
            row, {**row, "id": "two", "name": "Two"},
            {**row, "id": "disabled", "off": True}, {**row, "id": "unlisted", "unlisted": True},
            {**row, "id": "offline", "ready": False},
        ],
        "gateway": {"groups": [{"id": "group/team"}, {"id": "auto/demo"}, {"id": "group/gone"}]},
        "deciders": [{"id": "two/judge", "provider": "two", "name": "Judge", "proxy": "private"}],
    }
    accounts = MagpieAccounts(management, policy=FakePolicy())
    for harness in ("pi", "claude", "codex"):
        reply = accounts.model_choices(harness)
        assert [x["id"] for x in reply["models"]] == ["auto/demo", "group/team", "one/demo", "two/demo"]
        assert reply["models"][0]["kind"] == "group"
        assert reply["models"][2] == {
            "id": "one/demo", "name": "Demo", "kind": "model", "provider": "one",
            "label": "One", "icon": "kimi", "context": 8192,
        }
        assert "private" not in json.dumps(reply)
        assert "alice" not in json.dumps(reply)
    management.visible_models = ()
    assert [x["id"] for x in accounts.model_choices("jev")["models"]] == ["two/judge"]
    with pytest.raises(ModelProviderError):
        accounts.model_choices("agy")


def test_member_choices_skip_malformed_rows_and_mark_partial():
    management = Management()
    management.visible_models = ("group/team", "good/demo", "good/kept", "twin/demo", "loose/demo")
    good = {"id": "good", "off": False, "ready": True, "name": "Good", "models": [
        {"id": "demo", "name": "Demo", "on": True}, {"id": "kept", "on": True},
        {"id": "bad", "on": "yes"}, {"id": "bad id", "on": True}, "not-a-row",
    ]}
    providers = [
        good, {**good, "id": "twin"}, {**good, "id": "twin"}, {**good, "id": "bad id"},
        {**good, "id": "loose", "off": "no"}, 7,
    ]
    groups = [{"id": "group/team"}, {"id": "plain"}]
    management.request = lambda path: {"providers": deepcopy(providers), "gateway": {"groups": groups}}
    accounts = MagpieAccounts(management, policy=FakePolicy())
    reply = accounts.model_choices("codex")
    assert [x["id"] for x in reply["models"]] == ["group/team", "good/demo", "good/kept"]
    assert reply["partial"] is True
    disabled = {key: value for key, value in good.items() if key != "ready"}
    providers[:] = [{**good, "models": good["models"][:2]}, {**disabled, "id": "parked", "off": True}]
    groups[:] = [{"id": "group/team"}]
    assert "partial" not in accounts.model_choices("codex")
    for state, detail in (({"providers": {}}, "directory_shape"),
                          ({"providers": [], "fileError": "x"}, "directory_file_error")):
        management.request = lambda path, state=state: state
        with pytest.raises(ModelProviderError) as caught:
            accounts.model_choices("pi")
        assert (caught.value.reason, caught.value.detail) == ("gateway_response", detail)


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
                "canSetEnabled": True,
                "keys": [{"keyId": "k1", "canRemove": True, "canSetEnabled": True}],
                "accounts": [{"accountId": "alice", "canRemove": True, "canSetEnabled": False}],
            },
            {
                "provider": "vendor-extra",
                "canImportKey": True,
                "canAddAccount": True,
                "canSetEnabled": True,
                "keys": [],
                "accounts": [],
            },
            {
                "provider": "shared-sub",
                "canImportKey": True,
                "canAddAccount": True,
                "canSetEnabled": True,
                "keys": [],
                "accounts": [{"accountId": "carol", "canRemove": True, "canSetEnabled": False}],
            },
            {
                "provider": "key-only",
                "canImportKey": True,
                "canAddAccount": False,
                "canSetEnabled": True,
                "keys": [{"keyId": "k2", "canRemove": True, "canSetEnabled": True}],
                "accounts": [],
            },
            {
                "provider": "bad-agent-row",
                "canImportKey": True,
                "canAddAccount": False,
                "canSetEnabled": True,
                "keys": [{"keyId": "k3", "canRemove": True, "canSetEnabled": True}],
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

    management = Management()
    accounts = MagpieAccounts(management, policy=MagpieMutationPolicy(ledger))
    assert accounts.catalog()["capabilities"][0]["canImportKey"]
    assert accounts.import_key("vendor", "synthetic-input")["state"] == "ready"
    assert accounts.begin("vendor")["state"] == "waiting"
    assert accounts.logout("vendor", keyId="two")["state"] == "removed"
    assert accounts.logout("vendor", accountId="bob")["state"] == "removed"
    management.calls.clear()
    for ident in (owned_id, "mobe-grant-reserved", "MOBE-GRANT-mixed"):
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            accounts.import_key(ident, "synthetic-input")
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            accounts.begin(ident)
        with pytest.raises(ModelProviderError, match="^managed_provider$"):
            accounts.logout(ident, keyId="gk")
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
    accounts = MagpieAccounts(management, policy=MagpieMutationPolicy(ledger))
    with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
        accounts.catalog()
    for target in ("vendor", "mobe-grant-reserved"):
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.import_key(target, "synthetic-input")
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.begin(target)
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.logout(target, keyId="two")
        with pytest.raises(ModelProviderError, match="^grant_ledger_unreadable$"):
            accounts.logout(target, accountId="bob")
    assert management.calls == []
