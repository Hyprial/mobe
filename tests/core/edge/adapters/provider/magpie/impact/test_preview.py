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


class MutableGateway(Gateway):
    def __init__(self):
        super().__init__()
        self.writes = []
        self.gateway = self
        self.fail_read = False

    def catalog(self):
        if self.fail_read:
            raise ModelProviderError("gateway_offline")
        return self.visible_models

    def request(self, path, body=None):
        if path == "providers":
            return self.state
        self.writes.append((path, body))
        row = self.state["providers"][0]
        if path == "provider/off":
            row["off"] = True
        elif path == "keys/off":
            key = next(item for item in row["keyList"] if item["id"] == body["ref"])
            key["on"] = False
        elif path == "keys/remove":
            row["keyList"] = [key for key in row["keyList"] if key["id"] != body["ref"]]
        else:
            pytest.fail(path)
        self.visible_models = ("another/demo",)
        return self.state


def _actor(tmp_path):
    from mobe.core.edge.adapters.provider.magpie.grants import MagpieMutationPolicy

    gateway = MutableGateway()
    accounts = MagpieAccounts(gateway, policy=MagpieMutationPolicy(tmp_path / "grants"))
    members = [("a", "main", "pi", "vendor/test", True)]
    return accounts, gateway, members


@pytest.mark.parametrize("changed", ["members", "target", "key"])
def test_f16_05_change_after_preview_never_writes(tmp_path, changed):
    accounts, gateway, members = _actor(tmp_path)
    def read():
        return members
    version = accounts.impact(read, action="disable", provider="vendor", scope="provider")["impactVersion"]
    if changed == "members":
        members.append(("a", "new", "pi", "vendor/test", False))
    elif changed == "target":
        gateway.state["providers"].pop(0)
    else:
        gateway.state["providers"][0]["keyList"][1]["on"] = True
    with pytest.raises(ModelProviderError, match="preview_stale"):
        accounts.apply_impact(read, "setEnabled", provider="vendor", enabled=False,
                              scope="provider", impactVersion=version)
    assert not gateway.writes


@pytest.mark.parametrize("logout", [True, False])
@pytest.mark.parametrize("failed", [True, False])
def test_f16_05_verified_change_reports_only_new_losses(tmp_path, logout, failed):
    accounts, gateway, members = _actor(tmp_path)
    members.append(("a", "old", "pi", "vendor/gone", False))
    def read():
        return members
    target = {"keyId": "first"} if logout else {}
    change = {} if logout else {"enabled": False, "scope": "provider"}
    preview = accounts.impact(read, provider="vendor", action="logout" if logout else "disable",
                              scope="key" if logout else "provider", **target)
    gateway.fail_read = failed
    result = accounts.apply_impact(read, "logout" if logout else "setEnabled", provider="vendor",
                                   impactVersion=preview["impactVersion"], **target, **change)
    assert len(gateway.writes) == 1
    if failed:
        assert result["impactAfter"] == "unknown" and "unavailable" not in result
    else:
        assert result["unavailable"] == [
            {"agentId": "a", "member": "main", "model": "vendor/test", "main": True}
        ]
        assert "impactAfter" not in result


def test_f16_05_enable_rejects_version_before_contacting_gateway(tmp_path):
    accounts, gateway, _ = _actor(tmp_path)
    with pytest.raises(ModelProviderError, match="invalid_target"):
        accounts.apply_impact(lambda: [], "setEnabled", provider="vendor", enabled=True,
                              scope="provider", impactVersion="b" * 64)
    assert not gateway.writes


def test_f16_05_lost_write_reply_is_never_retried(tmp_path, monkeypatch):
    accounts, gateway, members = _actor(tmp_path)
    def read():
        return members
    version = accounts.impact(read, provider="vendor", action="disable", scope="provider")["impactVersion"]
    original = gateway.request

    def lose_reply(path, body=None):
        result = original(path, body)
        if body is not None:
            raise ModelProviderError("gateway_response")
        return result

    monkeypatch.setattr(gateway, "request", lose_reply)
    with pytest.raises(ModelProviderError, match="outcome_unknown"):
        accounts.apply_impact(read, "setEnabled", provider="vendor", scope="provider",
                              enabled=False, impactVersion=version)
    assert len(gateway.writes) == 1


def test_f16_05_chosen_models_alone_invalidate_an_empty_preview(tmp_path):
    accounts, gateway, _ = _actor(tmp_path)
    provider = gateway.state["providers"][0]
    provider.update(chat=True, unlisted=False, chosen=["test"], fallback=[])
    provider["models"].append({"id": "other", "on": True})
    target = {"provider": "vendor", "scope": "provider"}
    before = accounts.impact(lambda: [], action="disable", **target)
    assert before["affected"] == before["possible"] == []
    provider["chosen"] = ["other"]
    with pytest.raises(ModelProviderError, match="preview_stale"):
        accounts.apply_impact(lambda: [], "setEnabled", **target, enabled=False, impactVersion=before["impactVersion"])
    assert not gateway.writes


@pytest.mark.parametrize("enabled", [True, False, None])
def test_f16_05_switch_support_belongs_to_the_selected_key(tmp_path, enabled):
    accounts, gateway, _ = _actor(tmp_path)
    selected, other = gateway.state["providers"][0]["keyList"]
    other.pop("on")
    if enabled is None:
        selected.pop("on")
    else:
        selected["on"] = enabled
    target = {"provider": "vendor", "scope": "key", "keyId": "first"}
    result = accounts.impact(lambda: [], action="disable", **target)
    assert result["lastEnabled"] == "unknown"
    params = {**target, "enabled": False, "impactVersion": result["impactVersion"]}
    if enabled is None:
        assert result["refusal"] == "change-unsupported"
        with pytest.raises(ModelProviderError, match="change_unsupported"):
            accounts.apply_impact(lambda: [], "setEnabled", **params)
        assert not gateway.writes
        return
    assert "refusal" not in result
    assert result["change"] == ("write" if enabled else "none")
    changed = accounts.apply_impact(lambda: [], "setEnabled", **params)
    assert changed["keyId"] == "first" and not changed["enabled"]
    expected = [("keys/off", {"id": "vendor", "ref": "first", "hours": 0})] if enabled else []
    assert gateway.writes == expected
    assert "on" not in other


@pytest.mark.parametrize("managed", ["policy", "name"])
def test_f16_05_managed_login_service_blocks_only_subscription_logout(tmp_path, managed):
    accounts, gateway, _ = _actor(tmp_path)
    provider, login = gateway.state["providers"]
    if managed == "policy":
        login["id"] = "mobe-grant-protected"
    else:
        login["name"] = "mobe-grant-protected"
    provider["account"] = {"agent": login["id"], "logins": [{"user": "one", "on": True}]}
    request = {"provider": "vendor", "accountId": "one"}
    result = accounts.impact(lambda: [], action="logout", scope="account", **request)
    assert result["refusal"] == "managed-account"
    with pytest.raises(ModelProviderError, match="managed_provider"):
        accounts.apply_impact(lambda: [], "logout", **request, impactVersion=result["impactVersion"])
    assert not gateway.writes
    key = accounts.impact(lambda: [], provider="vendor", action="logout", scope="key", keyId="first")
    assert "refusal" not in key
