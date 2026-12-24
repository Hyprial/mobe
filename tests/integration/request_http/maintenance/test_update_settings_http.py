"""Exercise update preferences through HTTP, real IPC and a private wheel receipt."""

import json

from mobe.core.app import updates
from mobe.gui.request.request_http import server as request_server
from tests.integration.request_http.conftest import DaemonProcess, running_http
from tests.support.upgrade_channel import wheel_name


def test_script_preferences_over_http(isolation, monkeypatch):
    monkeypatch.setattr(request_server, "__version__", "2.0")
    metadata = isolation.root / "mobe-2.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Metadata-Version: 2.1\nName: mobe\nVersion: 2.0\n")
    wheel = wheel_name("2.0")
    (metadata / "direct_url.json").write_text(json.dumps({
        "url": (isolation.root / wheel).as_uri(), "archive_info": {"hashes": {"sha256": "a" * 64}},
    }))
    isolation.env["XDG_CONFIG_HOME"] = str(isolation.root / "config")
    receipt = updates.write_install_receipt(
        track="nightly", installed_version="2.0", wheel_asset_name=wheel,
        wheel_sha256="a" * 64, environ=isolation.env,
    )
    daemon = DaemonProcess(isolation, pythonpath=isolation.root)
    daemon.start()
    try:
        with running_http(isolation) as http:
            configure = "/daemon/request/autoupdate.configure"
            status, _, payload = http.request("POST", configure, body={"enabled": True, "track": "stable"})
            assert (status, payload["code"], payload["dispatch"]) == (400, "INVALID_ARGUMENT", "not-dispatched")
            for change in ({"enabled": False}, {"track": "stable"}):
                status, _, payload = http.request("POST", configure, body=change)
                assert status == 200 and payload["dispatch"] == "dispatched", payload
            _, _, current = http.request("POST", "/daemon/request/autoupdate.status", body={})
            assert current["result"]["autoUpgradeEnabled"] is False
            assert current["result"]["track"] == "stable"
            assert json.loads(receipt.read_text())["install"]["track"] == "stable"
            assert json.loads((isolation.home / "settings.json").read_text())["autoUpgrade"] is False
    finally:
        daemon.stop()
