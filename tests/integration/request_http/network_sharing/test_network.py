import json
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from mobe.kernel import daemon_request_once
from tests.integration.request_http.conftest import DaemonProcess, running_http


@pytest.fixture
def network(isolation):
    class Gateway(BaseHTTPRequestHandler):
        def do_GET(self):
            assert self.path == "/" and "Authorization" not in self.headers
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"name":"magpie","pid":123}')

    folder = isolation.user / "magpie"
    folder.mkdir(mode=0o700)
    isolation.env["XDG_CONFIG_HOME"] = str(isolation.user)
    with HTTPServer(("127.0.0.1", 0), Gateway) as server:
        port = server.server_port
        receipt = folder / "gateway.json"
        receipt.write_text(json.dumps({"pid": 123, "addr": f"127.0.0.1:{port}"}))
        receipt.chmod(0o600)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        daemon = DaemonProcess(
            isolation, pythonpath=Path(__file__).parent, module="daemon_with_supervisor"
        )
        try:
            daemon.start()
            with running_http(isolation) as http:
                yield http, port, receipt
        finally:
            daemon.stop()
            server.shutdown()
            thread.join(timeout=5)


def test_gateway_read_and_controlled_refusals(network, isolation):
    http, port, receipt = network
    path = "/daemon/request/network."
    status, _, body = http.request("POST", path + "modelGateway", body={})
    assert status == 200 and body["result"] == {
        "ready": True,
        "port": port,
        "exposurePort": None,
    }
    for extra in (
        {"target": "unix:/private"},
        {"kind": "model-gateway"},
        {"proxyProtocol": "none"},
        {"unknown": True},
        {"port": True},
        {"port": 0},
        {"port": 65536},
    ):
        status, _, body = http.request(
            "POST", path + "expose", body={"port": port, **extra}
        )
        assert status == 400 and body["code"] == "INVALID_ARGUMENT"
    status, _, _ = http.request("POST", path + "expose", body={})
    assert status == 400
    receipt.unlink()
    _, _, body = http.request("POST", path + "expose", body={"port": port})
    assert body["code"] == "FORWARDING_UNAVAILABLE"
    assert not (isolation.state / "network-exposures.json").exists()


def test_http_exposures_preserve_rejected_count_and_hide_details(network, isolation):
    http, port, _ = network
    row = {
        "port": port,
        "target": f"tcp:127.0.0.1:{port}",
        "kind": "model-gateway",
        "proxyProtocol": "none",
    }
    (isolation.state / "network-exposures.json").write_text(
        json.dumps(
            {
                "version": 1,
                "exposures": [row, {"target": "private"}, "raw"],
            }
        )
    )
    raw = daemon_request_once(
        "network.exposures", {}, socket_path=isolation.socket_path, timeout=10
    )
    assert raw["exposures"] == [row] and raw["rejected"][1]["exposure"] == "raw"
    status, _, body = http.request("POST", "/daemon/request/network.exposures", body={})
    assert status == 200
    assert body["result"] == {
        "exposures": [{"port": port, "kind": "model-gateway", "proxyProtocol": "none"}],
        "rejected": [{}, {}],
    }


def test_controlled_expose_repeats_without_disclosing_target(network, isolation):
    http, port, _ = network
    for _ in range(2):
        status, _, body = http.request(
            "POST", "/daemon/request/network.expose", body={"port": port}
        )
        assert status == 200
        assert body["result"] == {
            "exposure": {"port": port, "kind": "model-gateway", "proxyProtocol": "none"}
        }
    _, _, body = http.request("POST", "/daemon/request/network.modelGateway", body={})
    assert body["result"] == {"ready": True, "port": port, "exposurePort": port}
    raw = daemon_request_once(
        "network.exposures", {}, socket_path=isolation.socket_path, timeout=10
    )
    assert raw["exposures"][0]["target"] == f"tcp:127.0.0.1:{port}"
