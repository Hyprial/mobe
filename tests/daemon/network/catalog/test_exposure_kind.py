from __future__ import annotations

from mobe.core.app.bootstrap.discovery import ForwardingEndpoints
import json

import pytest

from mobe.core.edge.api.ipc import router
from mobe.core.edge.api.request_catalog import network as request_network
from mobe.core.edge.api.request_catalog.network import EXPOSE, EXPOSURES
from mobe.core.edge.services.forwarding import (
    ExposureStore,
    ForwardingSidecarSupervisor,
    policy,
)
from mobe.kernel import EXPOSURE_KINDS, MODEL_GATEWAY_KIND, DaemonRequestError, ipc_errors

from tests.daemon.network.catalog.test_network_catalog import _Host
from tests.daemon.network.test_network_exposure import _Controller

GENERAL = {"port": 8443, "target": "tcp:127.0.0.1:9443", "proxyProtocol": "none"}
GATEWAY = {**GENERAL, "kind": "model-gateway"}


def test_a_model_gateway_exposure_keeps_its_kind_off_the_sidecar_wire(tmp_path):
    host = _Host(tmp_path / "exposures.json")

    assert host.handle("network.expose", GATEWAY) == {"exposure": GATEWAY}

    assert host._forwarding_supervisor.calls == [("expose", GENERAL, "keys", [])]
    assert host.handle("network.exposures", {})["exposures"] == [GATEWAY]


def test_an_exposure_without_a_kind_stays_general(tmp_path):
    host = _Host(tmp_path / "exposures.json")

    assert host.handle("network.expose", GENERAL) == {"exposure": GENERAL}
    assert host.handle("network.exposures", {})["exposures"] == [GENERAL]


@pytest.mark.parametrize("kind", [None, "", "general", "Model-Gateway", 5, ["model-gateway"]])
def test_an_unknown_or_null_kind_is_refused_before_the_sidecar(tmp_path, kind):
    host = _Host(tmp_path / "exposures.json")

    with pytest.raises(DaemonRequestError) as caught:
        host.handle("network.expose", {**GENERAL, "kind": kind})

    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
    assert "kind" in str(caught.value)
    assert host.starts == 0
    assert host._forwarding_supervisor.calls == []


@pytest.mark.parametrize("first,second", [(GENERAL, GATEWAY), (GATEWAY, GENERAL)])
def test_changing_the_kind_of_an_exposed_port_needs_an_unexpose(tmp_path, first, second):
    host = _Host(tmp_path / "exposures.json")
    host.handle("network.expose", first)

    with pytest.raises(DaemonRequestError) as caught:
        host.handle("network.expose", second)

    assert "unexpose" in str(caught.value)
    assert host.handle("network.exposures", {})["exposures"] == [first]
    assert [call[0] for call in host._forwarding_supervisor.calls] == ["expose"]


def test_repeating_a_model_gateway_exposure_is_idempotent(tmp_path):
    host = _Host(tmp_path / "exposures.json")
    host.handle("network.expose", GATEWAY)
    host._forwarding_supervisor.ensure_exposure = lambda exposure: None

    assert host.handle("network.expose", GATEWAY) == {"exposure": GATEWAY}
    assert host.handle("network.exposures", {})["exposures"] == [GATEWAY]


@pytest.mark.parametrize("kind", ["something-else", None, 7])
def test_a_persisted_unknown_kind_is_rejected_and_not_served(tmp_path, kind):
    path = tmp_path / "exposures.json"
    host = _Host(path)
    host.handle("network.expose", GATEWAY)
    stored = json.loads(path.read_text())
    stored["exposures"][0]["kind"] = kind
    path.write_text(json.dumps(stored))

    result = host.handle("network.exposures", {})

    assert result["exposures"] == []
    assert [row["exposure"]["kind"] for row in result["rejected"]] == [kind]
    assert "kind" in result["rejected"][0]["reason"]


def test_a_sidecar_start_replays_the_wire_shape_and_skips_unknown_kinds(
    tmp_path, generation_scheduler
):
    path = tmp_path / "exposures.json"
    store = ExposureStore(path)
    store.set(GATEWAY)
    stored = json.loads(path.read_text())
    stored["exposures"].append({**GENERAL, "port": 8444, "kind": "something-else"})
    path.write_text(json.dumps(stored))
    made: list[_Controller] = []

    def factory(_environ, _on_exit):
        made.append(_Controller())
        return made[-1]

    supervisor = ForwardingSidecarSupervisor(
        {}, event_log=lambda *_args, **_kwargs: None, controller_factory=factory,
        scheduler=generation_scheduler, desired_exposures=store.list,
    endpoints_factory=ForwardingEndpoints)
    try:
        supervisor.ensure_started()
        assert made[0].applied == [GENERAL]
        assert made[0].admissions == [("keys", [])]
    finally:
        supervisor.close()


def test_the_catalog_declares_the_kinds_the_store_accepts():
    assert EXPOSURE_KINDS == {MODEL_GATEWAY_KIND}
    declared = EXPOSE.params_schema["properties"]["kind"]
    assert declared["x-mobe-http-forbidden"] is True
    assert tuple(declared["enum"]) == tuple(sorted(EXPOSURE_KINDS))
    item = EXPOSURES.result_schema["properties"]["exposures"]["items"]
    assert tuple(item["properties"]["kind"]["enum"]) == tuple(sorted(EXPOSURE_KINDS))
    assert "kind" not in item["required"]


@pytest.mark.parametrize("module", [policy, router, request_network])
def test_every_reader_of_the_kinds_uses_the_kernel_set(module):
    assert module.EXPOSURE_KINDS is EXPOSURE_KINDS



def _private_unix_target(tmp_path):
    directory = tmp_path / "gateway"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return f"unix:{directory / 'magpie.sock'}"


@pytest.mark.parametrize("unix", [False, True])
@pytest.mark.parametrize("proxy", [{"proxyProtocol": "v2"}, {}])
def test_a_model_gateway_with_a_proxy_preface_is_refused_before_the_sidecar(tmp_path, unix, proxy):
    host = _Host(tmp_path / "exposures.json")
    target = _private_unix_target(tmp_path) if unix else GATEWAY["target"]
    params = {"port": 8443, "target": target, "kind": "model-gateway", **proxy}

    with pytest.raises(DaemonRequestError) as caught:
        host.handle("network.expose", params)

    assert caught.value.code == "MODEL_GATEWAY_PROXY_UNSUPPORTED"
    assert "--proxy-protocol none" in str(caught.value)
    assert host.starts == 0
    assert host._forwarding_supervisor.calls == []
    assert host.handle("network.exposures", {})["exposures"] == []


def test_a_general_exposure_keeps_the_v2_default(tmp_path):
    host = _Host(tmp_path / "exposures.json")
    params = {"port": 8443, "target": _private_unix_target(tmp_path)}

    assert host.handle("network.expose", params) == {"exposure": {**params, "proxyProtocol": "v2"}}


def test_the_expose_method_declares_the_model_gateway_proxy_refusal():
    assert "MODEL_GATEWAY_PROXY_UNSUPPORTED" in {error.code for error in EXPOSE.errors}
    assert "MODEL_GATEWAY_PROXY_UNSUPPORTED" not in {error.code for error in EXPOSURES.errors}
