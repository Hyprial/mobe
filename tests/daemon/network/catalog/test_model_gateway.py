import json

import pytest

from mobe.core.app.composition import build_model_provider
from mobe.core.edge.adapters.provider.magpie.gateway import Gateway
from mobe.kernel import DaemonRequestError

from tests.daemon.network.catalog.test_network_catalog import _Host

PORT = 9421
TARGET = f"tcp:127.0.0.1:{PORT}"
RECORD = {
    "port": PORT,
    "target": TARGET,
    "kind": "model-gateway",
    "proxyProtocol": "none",
}
UNAVAILABLE = {"ready": False, "port": None, "exposurePort": None}


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    host = _Host(tmp_path / "exposures.json")
    host.model_provider = build_model_provider(tmp_path)
    monkeypatch.setenv("MAGPIE_ADDR", f"127.0.0.1:{PORT}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    folder = tmp_path / "magpie"
    folder.mkdir(mode=0o700)
    receipt = folder / "gateway.json"
    receipt.write_text(json.dumps({"addr": TARGET[4:], "pid": 23}))
    receipt.chmod(0o600)
    identity = {"name": "magpie", "pid": 23}

    def get(self, path, *, token=None):
        assert path == "/" and token is None
        assert self.host == "127.0.0.1" and self.port == PORT
        return identity

    monkeypatch.setattr(Gateway, "get", get)
    return host, receipt, identity


def test_only_the_verified_port_can_be_exposed_and_repeated(gateway, monkeypatch):
    host, _, _ = gateway
    assert host.handle("network.modelGateway", {}) == {
        "ready": True,
        "port": PORT,
        "exposurePort": None,
    }
    for extra in (
        {"port": PORT + 1},
        {"kind": "model-gateway"},
        {"proxyProtocol": "none"},
        {"target": None},
    ):
        with pytest.raises(DaemonRequestError):
            host.handle("network.expose", {"port": PORT, **extra})
    assert host.starts == 0
    supervisor = host._forwarding_supervisor
    monkeypatch.setattr(
        supervisor, "ensure_exposure", lambda record: None, raising=False
    )
    for _ in range(2):
        assert host.handle("network.expose", {"port": PORT}) == {"exposure": RECORD}
    assert supervisor.calls == [
        ("expose", {k: v for k, v in RECORD.items() if k != "kind"}, "keys", [])
    ]
    assert host.handle("network.modelGateway", {}) == {
        "ready": True,
        "port": PORT,
        "exposurePort": PORT,
    }


@pytest.mark.parametrize("fault", ["missing", "stale", "name", "remote"])
def test_write_rechecks_receipt_and_gateway_identity(gateway, fault):
    host, receipt, identity = gateway
    assert host.handle("network.modelGateway", {})["ready"]
    if fault == "missing":
        receipt.unlink()
    elif fault == "stale":
        identity["pid"] += 1
    elif fault == "name":
        identity["name"] = "other"
    else:
        receipt.write_text(json.dumps({"addr": "192.0.2.1:9421", "pid": 23}))
    with pytest.raises(DaemonRequestError):
        host.handle("network.expose", {"port": PORT})
    assert host.handle("network.modelGateway", {}) == UNAVAILABLE
    assert host.starts == 0 and host._exposure_store.list() == []


def test_other_exposure_port_and_ambiguous_matches(gateway):
    host, _, _ = gateway
    host._exposure_store.set({**RECORD, "port": PORT + 1})
    assert host.handle("network.modelGateway", {})["exposurePort"] == PORT + 1
    with pytest.raises(DaemonRequestError):
        host.handle("network.expose", {"port": PORT})
    host._exposure_store.set(RECORD)
    assert host.handle("network.modelGateway", {}) == UNAVAILABLE
    with pytest.raises(DaemonRequestError):
        host.handle("network.expose", {"port": PORT})
    assert host.starts == 0


@pytest.mark.parametrize(
    "record",
    [
        {**RECORD, "target": "tcp:127.0.0.1:9422"},
        {k: v for k, v in RECORD.items() if k != "kind"},
    ],
)
def test_conflicting_port_is_never_replaced(gateway, record):
    host, _, _ = gateway
    host._exposure_store.set(record)
    assert host.handle("network.modelGateway", {})["exposurePort"] is None
    with pytest.raises(DaemonRequestError):
        host.handle("network.expose", {"port": PORT})
    assert host.starts == 0 and host._exposure_store.list() == [record]


def test_gateway_query_does_not_accept_a_caller_target(gateway):
    host, _, _ = gateway
    with pytest.raises(DaemonRequestError) as error:
        host.handle("network.modelGateway", {"target": TARGET})
    assert error.value.code == "INVALID_ARGUMENT"


def test_rejected_port_cannot_be_overwritten_by_controlled_expose(gateway):
    host, _, _ = gateway
    path = host._exposure_store._path
    rejected = {**RECORD, "kind": "unknown"}
    path.write_text(json.dumps({"version": 1, "exposures": [rejected]}))
    with pytest.raises(DaemonRequestError):
        host.handle("network.expose", {"port": PORT})
    assert host.starts == 0
    assert host._exposure_store.rejected()[0]["exposure"] == rejected


def test_unexpected_sidecar_receipt_is_rolled_back(gateway, monkeypatch):
    host, _, _ = gateway
    supervisor = host._forwarding_supervisor
    monkeypatch.setattr(
        supervisor, "expose", lambda record, **kw: {**record, "target": "unix:/other"}
    )
    with pytest.raises(DaemonRequestError):
        host.handle("network.expose", {"port": PORT})
    assert supervisor.calls == [("unexpose", PORT)]
    assert host._exposure_store.list() == []


def test_controlled_expose_preserves_unrelated_rejected_records(gateway):
    host, _, _ = gateway
    path = host._exposure_store._path
    other = {"port": PORT + 1, "target": TARGET, "proxyProtocol": "none"}
    rejected = [{**RECORD, "port": PORT + 2, "kind": "unknown"}, {"missing": "port"}, "raw", None]
    path.write_text(json.dumps({"version": 1, "exposures": [other, *rejected]}))

    assert host.handle("network.expose", {"port": PORT}) == {"exposure": RECORD}
    persisted = _Host(path).handle("network.exposures", {})
    assert persisted["exposures"] == [RECORD, other]
    assert [row["exposure"] for row in persisted["rejected"]] == rejected
