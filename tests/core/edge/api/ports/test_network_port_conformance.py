"""Runtime conformance tests for the edge.api network port (#1357, #1414)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.daemon_wiring import daemon_dependencies
from mobe.core.edge.api.interface import NetworkPort
from mobe.core.edge.api.ipc.router import _IpcDispatchMixin
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from tests.support.application_port import FakeNetworkPort

_MEMBERS = (
    "network_expose",
    "network_unexpose",
    "network_exposures",
    "network_model_gateway",
    "network_peer_key",
)


def test_daemon_application_satisfies_the_network_port(tmp_path: Path) -> None:
    app = DaemonApplication(
        state_dir=tmp_path / "state",
        socket_path=tmp_path / "daemon.sock",
        node_id="node-port-check",
        mobe_home=tmp_path,
        owner="owner",
        **daemon_dependencies(),
    )
    try:
        assert isinstance(app, NetworkPort)
    finally:
        app._close()
        app._close_home_lease()


@pytest.mark.parametrize("name", _MEMBERS)
def test_the_port_member_is_the_router_producer(name: str) -> None:
    assert getattr(DaemonApplication, name) is getattr(_IpcDispatchMixin, name)
    assert not hasattr(DaemonApplication, f"_ipc_{name}")


@pytest.mark.parametrize("name", _MEMBERS)
def test_fake_base_satisfies_the_port_and_names_the_missing_method(name: str) -> None:
    fake = FakeNetworkPort()
    assert isinstance(fake, NetworkPort)
    member = getattr(fake, name)
    with pytest.raises(NotImplementedError, match=name):
        member() if name in {"network_exposures", "network_model_gateway"} else member({})


@pytest.mark.parametrize(
    ("method", "params", "expected"),
    [
        ("network.expose", {"port": 4100}, ("network_expose", {"port": 4100})),
        ("network.unexpose", {"port": 4100}, ("network_unexpose", {"port": 4100})),
        ("network.exposures", {}, ("network_exposures", None)),
        ("network.modelGateway", {}, ("network_model_gateway", None)),
        ("network.peerKey", {"addr": "[::1]:4100"}, ("network_peer_key", {"addr": "[::1]:4100"})),
    ],
)
def test_the_handler_only_calls_the_port(method: str, params: dict, expected: tuple) -> None:
    class Port(FakeNetworkPort):
        def network_expose(self, params):
            return ("network_expose", params)

        def network_unexpose(self, params):
            return ("network_unexpose", params)

        def network_exposures(self):
            return ("network_exposures", None)

        def network_model_gateway(self):
            return ("network_model_gateway", None)

        def network_peer_key(self, params):
            return ("network_peer_key", params)

    binding = METHOD_REGISTRY.get(method)
    assert binding is not None
    result = binding.handler(Port(), params)
    assert result == expected
    if expected[1] is not None:
        assert result[1] is params
