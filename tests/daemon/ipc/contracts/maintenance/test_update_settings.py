"""Operator update settings use the active receipt and the daemon's home."""

import json
from types import SimpleNamespace

import pytest

from mobe.core.app import updates
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.support.upgrade_channel import script_installation, wheel_name


class App(_IpcDispatchMixin):
    def _is_local_operator(self, params, origin):
        return origin == "ipc" and "actor" not in params


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(updates, "read_installation", lambda: script_installation("2.0"))
    receipt = updates.write_install_receipt(
        track="nightly", installed_version="2.0", wheel_asset_name=wheel_name("2.0"),
        wheel_sha256="a" * 64, tool_dir=str(tmp_path / "tool"),
    )
    home = tmp_path / "home"
    home.mkdir()
    (home / "settings.json").write_text('{"other":1}')
    return home, receipt


def app_for(home):
    app = App()
    app._autoupdate = SimpleNamespace(
        schedule=((3, 17), (15, 17)),
        settings=updates.UpdateSettings(home),
        status=lambda: {
            "running": True, "active": False, "pending": False, "nextRunAt": None,
            "lastTriggeredAt": None, "lastTrigger": None, "lastExitCode": None,
            "autoUpgradeEnabled": None, "lastSkipReason": None, "lastRun": None,
        },
    )
    return app


def configure(app, params, origin="ipc"):
    return METHOD_REGISTRY.invoke(app, "autoupdate.configure", params, trusted_message_origin=origin)


def test_update_contract_and_current_policy_across_homes(install):
    binding = METHOD_REGISTRY.get("autoupdate.configure")
    assert binding and binding.spec.mutates and binding.spec.http_exposed
    assert binding.spec.retry == "never" and binding.spec.audience == ("local-operator",)
    home, receipt = install
    original = json.loads(receipt.read_text())
    app = app_for(home)
    result = METHOD_REGISTRY.invoke(app, "autoupdate.status", {})
    assert result["autoUpgradeEnabled"] is True
    assert result["track"] == "nightly"
    assert result["supportedTracks"] == ["stable", "nightly", "internal"]
    assert configure(app, {"enabled": False})["autoUpgradeEnabled"] is False
    assert json.loads((home / "settings.json").read_text()) == {"other": 1, "autoUpgrade": False}
    assert json.loads(receipt.read_text()) == original
    assert configure(app, {"track": "stable"})["track"] == "stable"
    original["install"]["track"] = "stable"
    assert json.loads(receipt.read_text()) == original
    assert METHOD_REGISTRY.invoke(app_for(home), "autoupdate.status", {})["autoUpgradeEnabled"] is False
    other = METHOD_REGISTRY.invoke(app_for(home.parent / "another"), "autoupdate.status", {})
    assert other["autoUpgradeEnabled"] is True and other["track"] == "stable"


@pytest.mark.parametrize("params", [
    {}, {"enabled": 1}, {"enabled": "false"}, {"enabled": False, "track": "internal"},
    {"track": "beta"}, {"track": None}, {"track": "stable", "force": True},
])
def test_invalid_write_preserves_both_files(install, params):
    home, receipt = install
    before = receipt.read_bytes()
    with pytest.raises(DaemonRequestError) as error:
        configure(app_for(home), params)
    assert error.value.code == "INVALID_ARGUMENT"
    assert receipt.read_bytes() == before and (home / "settings.json").read_text() == '{"other":1}'


@pytest.mark.parametrize("origin,params", [(None, {}), ("relay", {"enabled": True}), ("ipc", {"actor": "x"})])
def test_operator_required_before_validation(origin, params):
    with pytest.raises(DaemonRequestError) as error:
        configure(App(), params, origin)
    assert error.value.code == "CALLER_NOT_AUTHORIZED"


@pytest.mark.parametrize("installation", [
    updates.Installation("2.0", None, from_package_index=True),
    updates.Installation("2.0", "git:source", vcs=True),
    updates.Installation("2.0", None, editable=True),
    script_installation("2.1"),
])
def test_developer_install_never_uses_leftover_receipt(install, monkeypatch, installation):
    home, receipt = install
    monkeypatch.setattr(updates, "read_installation", lambda: installation)
    app = app_for(home)
    status = METHOD_REGISTRY.invoke(app, "autoupdate.status", {})
    assert status["track"] is None and status["supportedTracks"] == []
    assert status["installKind"].startswith("developer-") and not status["autoUpgradeEnabled"]
    before = receipt.read_bytes()
    for params in ({"enabled": False}, {"track": "internal"}):
        with pytest.raises(DaemonRequestError) as error:
            configure(app, params)
        assert error.value.code == "UNSUPPORTED_CAPABILITY"
    assert receipt.read_bytes() == before and (home / "settings.json").read_text() == '{"other":1}'


def test_malformed_settings_are_preserved_without_leaking_details(install):
    home, _ = install
    path = home / "settings.json"
    path.write_text("{broken")
    with pytest.raises(DaemonRequestError) as error:
        configure(app_for(home), {"enabled": True})
    assert error.value.code == "SERVICE_UNAVAILABLE"
    assert str(home) not in str(error.value) and path.read_text() == "{broken"


def test_unconfirmed_write_does_not_report_success_or_retry(install, monkeypatch):
    home, _ = install
    calls = []
    monkeypatch.setattr(updates, "write_auto_upgrade", lambda enabled, path: calls.append(enabled))
    with pytest.raises(DaemonRequestError) as error:
        configure(app_for(home), {"enabled": False})
    assert error.value.code == "SUBMIT_OUTCOME_UNKNOWN" and calls == [False]


def test_missing_scheduler_refuses_configure_with_not_ready():
    with pytest.raises(DaemonRequestError) as error:
        configure(App(), {"enabled": False})
    assert error.value.code == "DAEMON_NOT_READY"


def test_missing_scheduler_refuses_autoupdate_status_with_not_ready():
    status = METHOD_REGISTRY.get("autoupdate.status").handler
    with pytest.raises(DaemonRequestError) as error:
        status(App(), {})
    assert error.value.code == "DAEMON_NOT_READY"
