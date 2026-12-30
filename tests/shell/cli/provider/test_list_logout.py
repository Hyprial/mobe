import json

import pytest

from .conftest import invoke


def test_list_renders_gateway_references(daemon):
    daemon.answers['user.provider.list'] = {'providers': [{'provider': 'vendor', 'enabled': True,
        'keys': [{'keyId': 'key1', 'enabled': False}], 'accounts': [{'accountId': 'user1', 'enabled': True}]}]}
    result = invoke(['provider', 'list', '--provider', 'vendor'])
    assert result.exit_code == 0
    assert daemon.calls == [('user.provider.list', {'provider': 'vendor'})]
    assert 'keyId=key1 (disabled)' in result.stdout and 'accountId=user1' in result.stdout


@pytest.mark.parametrize(('flag', 'field'), [('--key-id', 'keyId'), ('--account-id', 'accountId')])
def test_logout_targets_exactly_one_entry(daemon, flag, field):
    target = {'provider': 'vendor', field: 'entry1'}
    daemon.answers['user.provider.logout'] = {**target, 'state': 'removed'}
    command = ['provider', 'logout', 'vendor', flag, 'entry1', '--json']
    assert json.loads(invoke(command).stdout)['code'] == 'CONFIRMATION_REQUIRED'
    assert not daemon.calls
    result = invoke([*command, '--yes'])
    assert json.loads(result.stdout) == {'ok': True, **target, 'state': 'removed'}
    assert daemon.calls == [('user.provider.logout', target)]


@pytest.mark.parametrize("command", ["logout", "disable"])
def test_f16_05_preview_and_confirm_exact_target(daemon, command):
    version = "b" * 64
    target = {"provider": "vendor", "keyId": "one"}
    args = ["provider", command, "vendor", "--key-id", "one", "--json"]
    daemon.answers["user.provider.impact"] = {"impactVersion": version, "complete": True,
        "possible": [], "affected": [], "lastEnabled": "no", "change": "write"}
    result = invoke([*args, "--dry-run"])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["impactVersion"] == version
    assert daemon.calls == [("user.provider.impact", {**target, "scope": "key", "action": command})]
    method = "user.provider.logout" if command == "logout" else "user.provider.setEnabled"
    extra = {} if command == "logout" else {"enabled": False, "scope": "key"}
    daemon.answers[method] = {**target, **extra, "unavailable": []}
    assert invoke([*args, "--impact-version", version, "--yes"]).exit_code == 0
    assert daemon.calls[1:] == [(method, {**target, **extra, "impactVersion": version})]


def test_f16_05_scope_and_confirmation_are_mandatory(daemon):
    for flags in [["--yes"], ["--provider-wide", "--yes"], ["--account-id", "one", "--dry-run"],
                  ["--key-id", "one", "--provider-wide", "--dry-run"]]:
        assert invoke(["provider", "disable", "vendor", "--json", *flags]).exit_code != 0
    assert not daemon.calls
    assert invoke(["provider", "enable", "vendor", "--json", "--provider-wide", "--yes"]).exit_code == 0
    assert daemon.calls == [("user.provider.setEnabled", {"scope": "provider", "provider": "vendor", "enabled": True})]


@pytest.mark.parametrize("accepted", [True, False])
def test_f16_05_interactive_disable_keeps_preview_and_honors_cancel(daemon, tty, accepted):
    tty(True)
    member = {"agentId": "assistant", "member": "main", "model": "vendor/model", "main": True}
    preview = {"provider": "vendor", "scope": "provider", "action": "disable", "impactVersion": "e" * 64,
               "affected": [member], "possible": [], "complete": False, "change": "write",
               "lastEnabled": "unknown"}
    daemon.answers["user.provider.impact"] = preview
    daemon.answers["user.provider.setEnabled"] = {"provider": "vendor", "enabled": False, "impactAfter": "unknown"}
    result = invoke(["provider", "disable", "vendor", "--provider-wide"], stdin="y\n" if accepted else "n\n")
    assert "main Agent" in result.stderr and "could not be checked" in result.stderr
    if accepted:
        assert result.exit_code == 0 and "Could not verify" in result.stdout
        assert daemon.calls[1:] == [("user.provider.setEnabled", {
            "provider": "vendor", "scope": "provider", "enabled": False, "impactVersion": "e" * 64,
        })]
    else:
        assert result.exit_code != 0 and daemon.methods() == ["user.provider.impact"]


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("wide", [False, True])
def test_f16_05_text_identifies_the_changed_target(daemon, enabled, wide):
    action = "enable" if enabled else "disable"
    scope = "provider" if wide else "key"
    flags = ["--provider-wide"] if wide else ["--key-id", "first"]
    target = {"provider": "vendor", "scope": scope}
    if not wide:
        target["keyId"] = "first"
    daemon.answers["user.provider.setEnabled"] = {**target, "enabled": enabled}
    version = [] if enabled else ["--impact-version", "a" * 64]
    result = invoke(["provider", action, "vendor", *flags, *version, "--yes"])
    assert result.exit_code == 0
    label = "vendor provider" if wide else "vendor keyId=first"
    assert result.stdout.strip() == f"{label} {action}d"


@pytest.mark.parametrize("scope,field", [("key", "keyId"), ("account", "accountId")])
def test_f16_05_plain_preview_pairs_reference_and_version(daemon, scope, field):
    version = "b" * 64
    daemon.answers["user.provider.impact"] = {
        "provider": "vendor", "scope": scope, field: "first", "action": "logout", "impactVersion": version,
        "complete": True, "possible": [], "affected": [], "lastEnabled": "no", "change": "write",
    }
    result = invoke(["provider", "logout", "vendor", f"--{scope}-id", "first", "--dry-run"])
    assert result.exit_code == 0
    assert f"vendor {field}=first" in result.stdout
    assert f"Impact version: {version}" in result.stdout
