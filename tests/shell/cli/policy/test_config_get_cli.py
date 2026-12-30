"""``mobe config get`` reads back what ``mobe config set`` writes (#1452).

The read goes through the daemon's ``config.get`` request; the fake request
port below dispatches it to the real daemon handler on a test app.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import mobe.cli.runtime.entry  # noqa: F401
from mobe.cli.commands.common import support
from mobe.cli.commands.common.root import app as root_app
from mobe.core.app import updates
from mobe.core.app.configuration.operator_settings import _OperatorSettingsMixin
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.support.upgrade_channel import script_installation, wheel_name


class _App(_IpcDispatchMixin, _OperatorSettingsMixin):
    pass


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(updates, "read_installation", lambda: script_installation("2.0"))
    updates.write_install_receipt(
        track="nightly", installed_version="2.0", wheel_asset_name=wheel_name("2.0"), wheel_sha256="c" * 64,
    )
    path = tmp_path / "home"
    path.mkdir(mode=0o700)
    (path / "settings.json").write_text('{"owner":"someone"}\n', encoding="utf-8")
    monkeypatch.setenv("MOBE_HOME", str(path))
    return path


@pytest.fixture
def calls(home: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, object]]:
    recorded: list[tuple[str, object]] = []
    app = _App()
    app.mobe_home = home
    app._autoupdate = SimpleNamespace(settings=updates.UpdateSettings(home))

    def request(method, params=None, **_):
        recorded.append((method, params))
        return METHOD_REGISTRY.invoke(app, method, params or {}, trusted_message_origin="ipc")

    monkeypatch.setattr(support, "_daemon_request", request)
    return recorded


def invoke(*args: str):
    return CliRunner().invoke(root_app, ["config", *args])


@pytest.mark.parametrize(("key", "value", "expected"), [
    ("autoUpgrade", "false", False),
    ("updateTrack", "stable", "stable"),
    ("forwarding.mode", "off", "off"),
    ("org.fetchSource", "orgfs", "orgfs"),
    ("dispatch.reminder", "check the plan", "check the plan"),
    ("modelBinding.operationLimit", "20000", 20000),
])
def test_get_reads_back_every_settable_key(calls, key, value, expected):
    written = invoke("set", key, value, "--json")
    assert written.exit_code == 0, written.output
    result = invoke("get", key, "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, "key": key, "value": expected}
    assert calls[-1] == ("config.get", {})


def test_get_without_a_key_lists_every_setting(calls):
    result = invoke("get", "--json")
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert list(payload["settings"]) == [
        "autoUpgrade", "updateTrack", "forwarding.mode", "org.fetchSource",
        "dispatch.reminder", "modelBinding.operationLimit",
    ]
    assert payload["settings"]["updateTrack"] == "nightly"
    assert payload["invalid"] == []


def test_the_set_alias_reads_the_canonical_key(calls):
    result = invoke("get", "auto-upgrade", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, "key": "autoUpgrade", "value": True}


def test_human_output_prints_the_value_and_the_list(calls):
    single = invoke("get", "updateTrack")
    assert single.exit_code == 0, single.output
    assert single.stdout.strip() == "nightly"
    listing = invoke("get")
    assert listing.exit_code == 0, listing.output
    assert "updateTrack = nightly" in listing.stdout.splitlines()
    assert "autoUpgrade = true" in listing.stdout.splitlines()


def test_an_unknown_key_is_the_same_error_as_set(calls):
    result = invoke("get", "nope", "--json")
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["ok"] is False and payload["code"] == "INVALID_CONFIGURATION"
    assert "updateTrack" in payload["error"]
    assert payload["code"] == json.loads(invoke("set", "nope", "x", "--json").stdout)["code"]


def test_an_unreadable_value_is_invalid_configuration(calls, home):
    (home / "settings.json").write_text("{not json", encoding="utf-8")
    result = invoke("get", "forwarding.mode", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["code"] == "INVALID_CONFIGURATION"


def test_track_before_init_reads_the_installation_without_the_daemon(tmp_path, monkeypatch, home):
    absent = tmp_path / "absent"
    monkeypatch.setenv("MOBE_HOME", str(absent))

    def unreachable(*_args, **_kwargs):
        raise AssertionError("no daemon before init")

    monkeypatch.setattr(support, "_daemon_request", unreachable)
    result = invoke("get", "updateTrack", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, "key": "updateTrack", "value": "nightly"}
    assert not absent.exists()


@pytest.mark.parametrize("initialized", [False, True])
def test_pending_track_change_guides_recovery_without_saving(calls, home, monkeypatch, initialized):
    if not initialized:
        monkeypatch.setenv("MOBE_HOME", str(home.parent / "absent"))
    record = updates.receipt_path()
    marker = record.with_name(".recovery-pending")
    marker.write_bytes(b"broken")
    expected = record.read_bytes()
    result = invoke("set", "updateTrack", "stable", "--json")
    assert result.exit_code == 1, result.output
    error = json.loads(result.stdout)
    assert error["code"] == "INVALID_CONFIGURATION"
    message = error["error"].lower()
    assert "recover" in message and "mobe" in message and "retry" in message
    assert str(record.parent) not in message and marker.name not in message
    assert record.read_bytes() == expected and marker.read_bytes() == b"broken"
    marker.unlink()
    assert json.loads(invoke("get", "updateTrack", "--json").stdout)["value"] == "nightly"
    assert invoke("set", "updateTrack", "stable", "--json").exit_code == 0
    assert json.loads(invoke("get", "updateTrack", "--json").stdout)["value"] == "stable"
    if not initialized:
        assert not calls and not (home.parent / "absent").exists()


def test_get_lists_exactly_the_keys_set_accepts(calls):
    from mobe.core.app.updates import AUTOUPGRADE_KEY_ALIASES

    refused = json.loads(invoke("set", "nope", "x", "--json").stdout)["error"]
    settable = refused.split("supported: ", 1)[1].split(", ")
    listed = json.loads(invoke("get", "--json").stdout)["settings"]
    assert [key for key in settable if key not in AUTOUPGRADE_KEY_ALIASES[1:]] == list(listed)
