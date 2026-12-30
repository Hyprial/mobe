"""Exercise update preferences through HTTP, real IPC and a private wheel receipt."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mobe.core.app import updates
from mobe.gui.request.request_http import server as request_server
from tests.integration.request_http.conftest import DaemonProcess, running_http
from tests.support.upgrade_channel import wheel_name


@pytest.fixture
def installation(isolation, monkeypatch):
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
    return receipt


def test_script_preferences_over_http(isolation, installation):
    receipt = installation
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


@pytest.mark.parametrize("phase", ["before-switch", "candidate-in-place", "receipt-committed"])
def test_pending_recovery_rejects_track_changes_until_an_explicit_retry(isolation, installation, phase):
    receipt = installation
    marker = receipt.with_name(".recovery-pending")
    origin = isolation.root / "mobe-2.0.dist-info" / "direct_url.json"
    old_metadata = origin.read_bytes()
    configure = "/daemon/request/autoupdate.configure"
    status = "/daemon/request/autoupdate.status"
    daemon = DaemonProcess(isolation, pythonpath=isolation.root)
    daemon.start()
    try:
        with running_http(isolation) as http:
            _, _, opened = http.request("POST", status, body={})
            assert opened["result"]["track"] == "nightly"
            pending = b"{damaged" if phase == "candidate-in-place" else b"{}"
            marker.write_bytes(pending)
            if phase != "before-switch":
                metadata = json.loads(old_metadata)
                metadata["archive_info"]["hashes"]["sha256"] = "b" * 64
                origin.write_text(json.dumps(metadata))
            if phase == "receipt-committed":
                updates.write_install_receipt(
                    track="internal", installed_version="2.0", wheel_asset_name=wheel_name("2.0"),
                    wheel_sha256="b" * 64, environ=isolation.env,
                )
            before = receipt.read_bytes()
            code, _, refused = http.request("POST", configure, body={"track": "stable"})
            assert (code, refused.get("code"), refused["dispatch"]) == (500, "SERVICE_UNAVAILABLE", "dispatched")
            assert str(receipt.parent) not in str(refused) and ".recovery-pending" not in str(refused)
            assert marker.read_bytes() == pending and receipt.read_bytes() == before

            if phase == "candidate-in-place":
                origin.write_bytes(old_metadata)
            marker.unlink()
            _, _, recovered = http.request("POST", status, body={})
            assert recovered["result"]["track"] == json.loads(before)["install"]["track"]
            assert receipt.read_bytes() == before
            code, _, saved = http.request("POST", configure, body={"track": "stable"})
            assert code == 200 and saved["result"]["track"] == "stable"
            _, _, reopened = http.request("POST", status, body={})
            assert reopened["result"]["track"] == "stable"
            expected = json.loads(before)
            expected["install"]["track"] = "stable"
            assert json.loads(receipt.read_bytes()) == expected
    finally:
        daemon.stop()


@pytest.mark.parametrize("failure", ["http-error", "truncated", "partial", "content-range", "multipart"])
def test_explicit_check_retries_a_failed_manifest_without_installing(isolation, installation, failure):
    before = installation.read_bytes()
    paths = []
    versions = iter((("2.2", failure), ("2.0", None), ("2.1", None), ("1.9", None)))

    class Mirror(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            paths.append(self.path)
            if self.path != "/wheel/nightly/SHA256SUMS":
                self.send_error(404)
                return
            version, fault = next(versions)
            if fault == "http-error":
                self.send_error(503)
                return
            tags = ("manylinux_2_17_x86_64", "manylinux_2_17_aarch64", "macosx_13_0_arm64",
                    "macosx_13_0_x86_64", "win_amd64")
            manifest = "".join(f"{'b' * 64}  mobe-{version}-cp312-abi3-{tag}.whl\n" for tag in tags).encode()
            self.send_response(206 if fault == "partial" else 200)
            byte_range = f"bytes 0-{len(manifest) - 1}/{len(manifest) + 1}"
            if fault in ("partial", "content-range"):
                self.send_header("Content-Range", byte_range)
            if fault == "multipart":
                self.send_header("Content-Type", "multipart/byteranges; boundary=part")
                manifest = f"--part\r\nContent-Range: {byte_range}\r\n\r\n".encode() + manifest + b"\r\n--part--\r\n"
            if failure != "http-error":
                length = len(manifest) + 1 if fault == "truncated" else len(manifest)
                self.send_header("Content-Length", str(length))
            self.end_headers()
            self.wfile.write(manifest)

    with HTTPServer(("127.0.0.1", 0), Mirror) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        isolation.env["MOBE_DL_BASE"] = f"http://127.0.0.1:{server.server_port}"
        daemon = DaemonProcess(isolation, pythonpath=isolation.root)
        try:
            daemon.start()
            with running_http(isolation) as http:
                check = "/daemon/request/autoupdate.check"
                status, _, payload = http.request("POST", check, body={"track": "stable"})
                assert (status, payload["code"]) == (400, "INVALID_ARGUMENT")
                assert not paths
                status, _, payload = http.request("POST", check, body={})
                assert (status, payload.get("code")) == (500, "SERVICE_UNAVAILABLE")
                assert "result" not in payload
                assert isolation.env["MOBE_DL_BASE"] not in str(payload)
                for version, decision in (("2.0", "current"), ("2.1", "upgrade"), ("1.9", "downgrade")):
                    status, _, payload = http.request("POST", check, body={})
                    assert status == 200
                    assert payload["result"] == {
                        "currentVersion": "2.0", "availableVersion": version,
                        "track": "nightly", "availableDecision": decision,
                    }
        finally:
            daemon.stop()
            server.shutdown()
            worker.join(timeout=5)
    assert not worker.is_alive()
    assert [p for p in paths if not p.endswith(".v2")] == ["/wheel/nightly/SHA256SUMS"] * 4
    assert installation.read_bytes() == before
