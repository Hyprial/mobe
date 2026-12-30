"""Operator update settings use the active receipt and the daemon's home."""

import io
import json
import threading
import urllib.error
import urllib.request
import urllib.response
from types import SimpleNamespace

import pytest

from mobe.core.app import updates
from mobe.core.app.configuration.daemon_proxy import DaemonProxy, StoreUnavailable
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.kernel import DaemonRequestError
from tests.support.upgrade_channel import channel_wheel, script_installation, wheel_name


class App(_IpcDispatchMixin):
    pass


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(updates, "read_installation", lambda: script_installation("2.0"))
    receipt = updates.write_install_receipt(
        track="nightly", installed_version="2.0", wheel_asset_name=wheel_name("2.0"),
        wheel_sha256="a" * 64, tool_dir=str(tmp_path / "tool"),
    )
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    (home / "settings.json").write_text('{"other":1}')
    return home, receipt


def app_for(home):
    app = App()
    app._autoupdate = SimpleNamespace(
        schedule=((3, 17), (15, 17)),
        settings=updates.UpdateSettings(home),
        status=lambda: {
            "running": True, "active": False, "pending": False, "nextRunAt": None, "retryAt": None,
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


@pytest.mark.parametrize("origin,params", [(None, {}), ("relay", {"enabled": True}), ("worker", {"actor": "x"})])
def test_operator_required_before_validation(origin, params):
    with pytest.raises(DaemonRequestError) as error:
        configure(App(), params, origin)
    assert error.value.code == "LOCAL_OPERATOR_REQUIRED"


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


def test_pending_recovery_preserves_preferences_across_homes(install):
    home, receipt = install
    other = home.parent / "other"
    other.mkdir(mode=0o700)
    first, second = app_for(home), app_for(other)
    assert configure(second, {"enabled": False})["autoUpgradeEnabled"] is False
    before = receipt.read_bytes()
    marker = receipt.with_name(".recovery-pending")
    marker.write_bytes(b"{broken")
    preferences = [root / "settings.json" for root in (home, other)]
    saved = [path.read_bytes() for path in preferences]
    for app in (first, second):
        with pytest.raises(DaemonRequestError) as invalid:
            configure(app, {"track": "stable", "enabled": False})
        assert invalid.value.code == "INVALID_ARGUMENT"
        with pytest.raises(DaemonRequestError) as refused:
            configure(app, {"track": "stable"})
        assert refused.value.code == "SERVICE_UNAVAILABLE"
        assert refused.value.data is None and str(marker.parent) not in str(refused.value)
        assert receipt.read_bytes() == before
        assert [path.read_bytes() for path in preferences] == saved
    assert marker.read_bytes() == b"{broken"


def test_pending_recovery_allows_enabled_only_without_changing_the_track(install):
    home, receipt = install
    before = receipt.read_bytes()
    marker = receipt.with_name(".recovery-pending")
    marker.write_bytes(b"{broken")
    changed = configure(app_for(home), {"enabled": False})
    assert changed["track"] == "nightly" and changed["autoUpgradeEnabled"] is False
    assert json.loads((home / "settings.json").read_bytes()) == {"other": 1, "autoUpgrade": False}
    assert receipt.read_bytes() == before and marker.read_bytes() == b"{broken"


def test_missing_scheduler_refuses_configure_with_not_ready():
    with pytest.raises(DaemonRequestError) as error:
        configure(App(), {"enabled": False})
    assert error.value.code == "DAEMON_NOT_READY"


def test_missing_scheduler_refuses_autoupdate_status_with_not_ready():
    status = METHOD_REGISTRY.get("autoupdate.status").handler
    with pytest.raises(DaemonRequestError) as error:
        status(App(), {})
    assert error.value.code == "DAEMON_NOT_READY"


def check(app, params=None, origin="ipc"):
    return METHOD_REGISTRY.invoke(app, "autoupdate.check", params or {}, trusted_message_origin=origin)


@pytest.mark.parametrize(("offered", "decision"), [("1.9", "downgrade"), ("2.0", "current"), ("2.1", "upgrade")])
def test_check_only_reads_the_installed_track(install, monkeypatch, offered, decision):
    home, receipt = install
    original = receipt.read_bytes()
    settings = (home / "settings.json").read_bytes()
    calls = []

    def probe(track, **kwargs):
        calls.append(track)
        return channel_wheel(offered)

    monkeypatch.setattr(updates, "resolve_channel_wheel", probe)
    binding = METHOD_REGISTRY.get("autoupdate.check")
    assert binding and not binding.spec.mutates and binding.spec.http_exposed
    assert binding.spec.audience == ("local-operator",)
    app = app_for(home)
    assert METHOD_REGISTRY.invoke(app, "autoupdate.status", {})["track"] == "nightly"
    assert not calls
    assert check(app) == {
        "currentVersion": "2.0", "availableVersion": offered, "track": "nightly", "availableDecision": decision,
    }
    assert calls == ["nightly"]
    assert original == receipt.read_bytes()
    assert settings == (home / "settings.json").read_bytes()


@pytest.mark.parametrize(("params", "origin", "code"), [
    ({"track": "stable"}, "ipc", "INVALID_ARGUMENT"),
    ({"url": "other"}, "ipc", "INVALID_ARGUMENT"),
    ({"version": "3"}, "ipc", "INVALID_ARGUMENT"),
    ({"track": "stable"}, "relay", "LOCAL_OPERATOR_REQUIRED"),
    ({}, "worker", "LOCAL_OPERATOR_REQUIRED"),
    ({}, "ipc", "DAEMON_NOT_READY"),
])
def test_check_refuses_nonlocal_or_unavailable_requests(params, origin, code):
    with pytest.raises(DaemonRequestError) as error:
        check(App(), params, origin)
    assert error.value.code == code


def test_check_rejects_a_developer_install_before_network_io(install, monkeypatch):
    home, _ = install
    monkeypatch.setattr(updates, "read_installation", lambda: updates.Installation("2.0", None, editable=True))
    monkeypatch.setattr(updates, "resolve_channel_wheel", lambda *a, **kw: pytest.fail("unexpected network"))
    with pytest.raises(DaemonRequestError) as error:
        check(app_for(home))
    assert error.value.code == "UNSUPPORTED_CAPABILITY"


def test_check_discards_changed_track_and_redacts_errors(install, monkeypatch):
    home, _ = install
    app = app_for(home)

    def changed(track, **kwargs):
        configure(app, {"track": "stable"})
        return channel_wheel("2.1", track=track)

    def failed(track, **kwargs):
        raise updates.UpdateProbeError("private endpoint")

    for probe in (changed, failed):
        monkeypatch.setattr(updates, "resolve_channel_wheel", probe)
        with pytest.raises(DaemonRequestError) as error:
            check(app)
        assert error.value.code == "SERVICE_UNAVAILABLE"
        assert "private endpoint" not in str(error.value)
        assert error.value.data is None


def test_check_discards_results_when_installation_changes(install, monkeypatch):
    home, _ = install
    installations = iter((script_installation("2.0"), script_installation("2.3")))
    monkeypatch.setattr(updates, "read_installation", lambda: next(installations))
    monkeypatch.setattr(updates, "resolve_channel_wheel", lambda *a, **kw: channel_wheel("2.1"))
    with pytest.raises(DaemonRequestError) as error:
        check(app_for(home))
    assert error.value.code == "SERVICE_UNAVAILABLE"


def test_check_fails_closed_before_network_access_when_proxy_unavailable(install, monkeypatch):
    home, _ = install

    def unavailable(*args, **kwargs):
        raise StoreUnavailable("private proxy settings")

    monkeypatch.setattr(DaemonProxy, "snapshot", unavailable)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", lambda *a, **kw: pytest.fail("unexpected network"))
    with pytest.raises(DaemonRequestError) as error:
        check(app_for(home))
    assert error.value.code == "SERVICE_UNAVAILABLE"
    assert "private proxy settings" not in str(error.value)


@pytest.mark.parametrize("response", ["complete", "truncated", "partial"])
def test_windows_check_shares_one_deadline_across_manifest_fallback(install, monkeypatch, response):
    home, _ = install
    calls = []

    def respond(self, url, *, timeout):
        calls.append((url.rsplit("/", 1)[-1], timeout))
        if url.endswith(".v2"):
            raise urllib.error.HTTPError(url, 404, "missing", {}, None)
        body = f"{'b' * 64}  mobe-2.1-cp312-abi3-win_amd64.whl\n".encode()
        length = len(body) + 1 if response == "truncated" else len(body)
        status = 206 if response == "partial" else 200
        return urllib.response.addinfourl(io.BytesIO(body), {"Content-Length": str(length)}, url, status)

    monkeypatch.setattr(updates.channel, "platform_pattern", lambda *_: "win_amd64")
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", respond)
    if response != "complete":
        with pytest.raises(DaemonRequestError) as error:
            check(app_for(home))
        assert error.value.code == "SERVICE_UNAVAILABLE"
    else:
        assert check(app_for(home))["availableDecision"] == "upgrade"
    assert [name for name, _ in calls] == ["SHA256SUMS.v2", "SHA256SUMS"]
    assert 0 < calls[1][1] < calls[0][1] <= updates.CHECK_TIMEOUT_SECONDS < 15


def test_check_deadline_does_not_stack_probes_or_block_settings(install, monkeypatch):
    home, _ = install
    app = app_for(home)
    release = threading.Event()
    finished = threading.Event()
    calls = []

    def slow(track, **kwargs):
        calls.append(track)
        release.wait(timeout=3)
        finished.set()
        return channel_wheel("2.1", track=track)

    monkeypatch.setattr(updates, "resolve_channel_wheel", slow)
    monkeypatch.setattr(updates, "CHECK_TIMEOUT_SECONDS", 0.2)
    try:
        for _ in range(2):
            with pytest.raises(DaemonRequestError) as error:
                check(app)
            assert error.value.code == "SERVICE_UNAVAILABLE"
        assert configure(app, {"track": "stable"})["track"] == "stable"
        assert calls == ["nightly"] and not finished.is_set()
    finally:
        release.set()
    assert finished.wait(timeout=3)
