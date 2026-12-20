"""``config.get`` reads back every operator setting ``mobe config set`` writes (#1452)."""

import json
from types import SimpleNamespace

import pytest

from mobe.core.app import updates
from mobe.core.app.application.model_binding.configure.settings import write_model_binding_operation_limit
from mobe.core.app.configuration.impl.forwarding_config import write_forwarding_mode
from mobe.core.app.configuration.operator_settings import _OperatorSettingsMixin
from mobe.core.domain.cells.kinds.org.orgfs_migration import write_org_fetch_source
from mobe.core.domain.messaging.dispatch.matrix import workflow_reminders, write_workflow_reminder
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.upgrade_channel import script_installation, wheel_name

KEYS = [
    "autoUpgrade", "updateTrack", "forwarding.mode", "org.fetchSource",
    "dispatch.reminder", "modelBinding.operationLimit",
]


class App(_IpcDispatchMixin, _OperatorSettingsMixin):
    def _is_local_operator(self, params, origin):
        return origin == "ipc" and "actor" not in params


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(updates, "read_installation", lambda: script_installation("2.0"))
    updates.write_install_receipt(
        track="nightly", installed_version="2.0", wheel_asset_name=wheel_name("2.0"),
        wheel_sha256="a" * 64, tool_dir=str(tmp_path / "tool"),
    )
    path = tmp_path / "home"
    path.mkdir()
    (path / "settings.json").write_text('{"other":1}')
    return path


def app_for(home):
    app = App()
    app.mobe_home = home
    app._autoupdate = SimpleNamespace(settings=updates.UpdateSettings(home))
    return app


def get(app, params=None, origin="ipc"):
    return METHOD_REGISTRY.invoke(app, "config.get", {} if params is None else params, trusted_message_origin=origin)


def test_spec_is_a_safe_local_operator_read():
    binding = METHOD_REGISTRY.get("config.get")
    assert binding is not None
    assert binding.spec.mutates is False and binding.spec.retry == "safe"
    assert binding.spec.audience == ("local-operator",) and binding.spec.http_exposed is False


@pytest.mark.parametrize("origin", ["http", None])
def test_only_a_local_operator_over_ipc_reads(home, origin):
    with pytest.raises(DaemonRequestError) as raised:
        get(app_for(home), origin=origin)
    assert raised.value.code == ipc_errors.CALLER_NOT_AUTHORIZED


def test_defaults_cover_every_settable_key(home):
    result = get(app_for(home))
    assert list(result["settings"]) == KEYS
    assert result["invalid"] == []
    assert result["settings"] == {
        "autoUpgrade": True,
        "updateTrack": "nightly",
        "forwarding.mode": "auto",
        "org.fetchSource": "mesh",
        "dispatch.reminder": (workflow_reminders(home) or [""])[0],
        "modelBinding.operationLimit": 10_000,
    }


def test_written_values_are_read_back(home):
    updates.write_auto_upgrade(False, home)
    updates.write_receipt_track("stable")
    write_forwarding_mode("off", home)
    write_org_fetch_source("orgfs", home)
    write_workflow_reminder("", home)
    write_model_binding_operation_limit(20_000, home)
    assert get(app_for(home))["settings"] == {
        "autoUpgrade": False,
        "updateTrack": "stable",
        "forwarding.mode": "off",
        "org.fetchSource": "orgfs",
        "dispatch.reminder": "",
        "modelBinding.operationLimit": 20_000,
    }


def test_an_unreadable_settings_file_marks_its_keys_invalid(home):
    (home / "settings.json").write_text("{not json")
    result = get(app_for(home))
    assert result["invalid"] == ["autoUpgrade", "forwarding.mode", "org.fetchSource", "modelBinding.operationLimit"]
    assert all(result["settings"][key] is None for key in result["invalid"])
    assert result["settings"]["updateTrack"] == "nightly"


def test_developer_install_has_no_track_and_no_auto_upgrade(home, monkeypatch):
    monkeypatch.setattr(updates, "installation_kind", lambda *_: "developer-local")
    result = get(app_for(home))
    assert result["settings"]["updateTrack"] is None
    assert result["settings"]["autoUpgrade"] is False


@pytest.mark.parametrize("params", [{"key": "autoUpgrade"}, []])
def test_params_are_an_empty_object(home, params):
    with pytest.raises(DaemonRequestError) as raised:
        get(app_for(home), params)
    assert raised.value.code == ipc_errors.INVALID_ARGUMENT


def test_no_update_scheduler_is_not_ready(home):
    app = App()
    app.mobe_home = home
    app._autoupdate = None
    with pytest.raises(DaemonRequestError) as raised:
        get(app)
    assert raised.value.code == ipc_errors.DAEMON_NOT_READY


def test_settings_file_is_not_written(home):
    before = (home / "settings.json").read_bytes()
    get(app_for(home))
    assert (home / "settings.json").read_bytes() == before
    assert json.loads(before) == {"other": 1}
