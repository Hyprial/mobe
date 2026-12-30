"""F16.05 #3456: an account preview needs an existing authorization and saved model choices."""

import json
from types import SimpleNamespace

import pytest

from mobe.core.edge.adapters.provider.magpie.accounts import MagpieAccounts
from mobe.core.edge.adapters.provider.magpie.admin import MagpieManagement
from mobe.core.runtime.ports import ModelProviderError


class Gateway:
    def __init__(self):
        self.state = {
            "providers": [
                {"id": "vendor", "ready": True, "off": False, "keyList": [
                    {"id": "first", "on": True, "masked": "private"},
                    {"id": "second", "on": False},
                ], "models": [{"id": "test", "on": True}]},
                {"id": "another", "ready": True, "off": False, "models": [{"id": "demo", "on": True}]},
            ],
        }
        self.visible_models = ("vendor/test", "another/demo")

    def existing_session(self):
        return self

    def request(self, path):
        assert path == "providers"
        return self.state


class Policy:
    def require_readable(self):
        return frozenset()

    def protected(self, provider):
        return False


def preview(gateway, **target):
    accounts = MagpieAccounts(gateway, policy=Policy())
    rows = [("a", "main", "pi", "vendor/test", True),
            ("b", "aux", "pi", "another/demo", False),
            ("c", "old", "pi", "vendor/removed", False)]
    return accounts.impact(lambda: rows, provider="vendor", **target)


def test_f16_05_existing_authorization_only(tmp_path):
    service = SimpleNamespace(directory=tmp_path, ready=lambda *, connect_only: ("gateway", ()))
    with pytest.raises(ModelProviderError, match="management_unavailable"):
        MagpieManagement(service).existing_session()
    assert not list(tmp_path.iterdir())


def test_f16_05_provider_scope_uses_current_directory_only():
    gateway = Gateway()
    result = preview(gateway, action="disable", scope="provider")
    assert result["affected"] == [{"agentId": "a", "member": "main", "model": "vendor/test", "main": True}]
    assert [item["agentId"] for item in result["possible"]] == ["c"]
    assert not result["complete"]
    assert "private" not in json.dumps(result)
    assert result == preview(gateway, action="disable", scope="provider")
    gateway.state["providers"][0]["keyList"][0]["on"] = False
    assert result["impactVersion"] != preview(gateway, action="disable", scope="provider")["impactVersion"]


def test_f16_05_key_is_possible_and_last_enabled():
    result = preview(Gateway(), action="disable", scope="key", keyId="first")
    assert not result["affected"]
    assert result["possible"][0]["reason"] == "credential-changed"
    assert result["lastEnabled"] == "yes"
    unchanged = preview(Gateway(), action="disable", scope="key", keyId="second")
    assert unchanged["change"] == "none"
    assert not unchanged["possible"] and not unchanged["affected"]
    assert preview(Gateway(), action="logout", scope="key", keyId="second")["change"] == "write"


def test_f16_05_unknown_target_and_invalid_scope():
    with pytest.raises(ModelProviderError, match="target_not_found"):
        preview(Gateway(), action="disable", scope="key", keyId="unknown")
    with pytest.raises(ModelProviderError, match="invalid_target"):
        preview(Gateway(), action="disable", scope="account", accountId="one")




def test_f16_05_foreign_members_and_removed_bindings_do_not_appear(monkeypatch):
    from mobe.core.app.application.model_binding import diagnostics

    def saved(agent, member):
        return SimpleNamespace(agent_id=agent, member_id=member,
                               configuration=SimpleNamespace(harness="pi", model="vendor/test"))

    app = SimpleNamespace(
        owner="alice", _cell_runtime=object(),
        agents=SimpleNamespace(list=lambda: [
            SimpleNamespace(agent_id="mine", owner="alice", is_main=True),
            SimpleNamespace(agent_id="other", owner="bob", is_main=False),
        ]),
        desired_state=SimpleNamespace(load=lambda: SimpleNamespace(model_bindings=[
            saved("mine", "current"), saved("other", "current"), saved("mine", "retired"),
        ])),
    )
    monkeypatch.setattr(diagnostics, "owned_harness_members", lambda *args: [("mine", "current")])
    assert diagnostics.model_impact_members(app) == [("mine", "current", "pi", "vendor/test", True)]


def test_f16_05_managed_target_and_uncertain_fallback():
    gateway = Gateway()
    gateway.state["providers"][1]["fallback"] = ["vendor/test"]
    result = preview(gateway, scope="provider", action="disable")
    assert any(row["agentId"] == "b" and row["reason"] == "routing" for row in result["possible"])
    policy = Policy()
    policy.protected = lambda _: True
    account = MagpieAccounts(gateway, policy=policy)
    refused = account.impact(lambda: [], provider="vendor", scope="provider", action="disable")
    assert refused["refusal"] == "managed-account"
