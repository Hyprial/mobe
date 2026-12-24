"""``teleport.run`` through the registry: refused while teleport is rebuilt."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from mobe.core.edge.api.interface import AgentDirectory
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from mobe.core.edge.api.request_catalog.teleport import teleport_run
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.application_port.node.agent import FakeTeleportPort

CATALOG = "mobe.core.edge.api.request_catalog.teleport"
WIRING = "mobe.core.engine.teleport.wiring.source"


APP = FakeTeleportPort(Mock(spec=AgentDirectory))


def _invoke(params: dict) -> Any:
    return METHOD_REGISTRY.invoke(APP, "teleport.run", params)


def test_wiring_entry_point_exists() -> None:
    wiring = importlib.import_module(WIRING)
    assert callable(wiring.source_service)
    catalog = importlib.import_module(CATALOG)
    assert catalog.TELEPORT_BINDINGS
    assert catalog.TELEPORT_BINDINGS[0][0] is catalog.TELEPORT_RUN_SPEC


@pytest.mark.parametrize("extra", [{}, {"dryRun": True}, {"dryRun": False}])
def test_run_and_dry_run_are_refused_before_anything_is_read(extra: dict) -> None:
    app = SimpleNamespace()
    with pytest.raises(DaemonRequestError) as caught:
        teleport_run(app, {"agent": "w1", "to": "node-b", **extra})
    assert caught.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert caught.value.data is None
    message = str(caught.value)
    assert "being rebuilt" in message
    assert "was not changed" in message
    assert "stays on this device" in message


def test_the_registry_answers_with_the_declared_refusal() -> None:
    with pytest.raises(DaemonRequestError) as caught:
        _invoke({"agent": "w1", "to": "node-b"})
    assert caught.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert APP.agents.mock_calls == []


@pytest.mark.parametrize(
    "params",
    [{"agent": "w1"}, {"agent": "w1", "to": "node-b", "force": True}, {"agent": 1, "to": "x"}],
)
def test_bad_params_are_invalid_argument_before_the_refusal(params: dict) -> None:
    with pytest.raises(DaemonRequestError) as caught:
        _invoke(params)
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT
