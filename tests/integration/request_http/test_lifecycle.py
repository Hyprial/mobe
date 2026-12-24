"""Startup refusals from the in-process HTTP dispatch."""

from pathlib import Path

import pytest

from mobe import __version__
from mobe.core.edge.api.interface import daemon_catalog as local_catalog
from mobe.gui.request.request_http.config import Budgets, RequestHttpConfig
from mobe.gui.request.request_http.server import RequestHttpServer, StartupRefusal

from .conftest import ACTOR, NODE, OWNER, operator_config


def test_unreachable_backend_refuses_startup(isolation) -> None:
    server = RequestHttpServer(operator_config(isolation))
    with pytest.raises(StartupRefusal) as failure:
        server.start()
    assert (failure.value.code, failure.value.exit_code) == ("BACKEND_UNAVAILABLE", 3)


def test_actor_from_another_owner_refuses_startup(isolation, daemon) -> None:
    from dataclasses import replace

    server = RequestHttpServer(replace(operator_config(isolation), actor="user:other-owner"))
    with pytest.raises(StartupRefusal) as failure:
        server.start()
    assert failure.value.code == "PRINCIPAL_CONFIG_MISMATCH"


def test_declaration_mismatch_refuses_before_binding(tmp_path: Path) -> None:
    config = RequestHttpConfig(
        socket_path=Path("/tmp/daemon.sock"),
        owner=OWNER,
        actor=ACTOR,
        allowed_hosts=("127.0.0.1",),
        budgets=Budgets(15.0, 5.0, 262144, 8388608, 8, 5.0),
    )
    (tmp_path / "runtime").mkdir(mode=0o700)
    entries = []
    for entry in local_catalog()["methods"]:
        item = dict(entry)
        item["declared"] = True
        item["state"] = "available" if entry["httpExposed"] else "disabled"
        item["callable"] = item["state"] == "available"
        item["reason"] = None
        entries.append(item)
    entries[0]["owner"] = "daemon.other"

    def request_once(method: str, params: dict, **_kwargs):
        if method == "ping":
            return {
                "version": __version__,
                "nodeId": NODE,
                "owner": OWNER,
                "epoch": "epoch-1",
                "phase": "serving",
            }
        return {
            "schemaVersion": 1,
            "catalogVersion": "1",
            "epoch": "epoch-1",
            "packageVersion": __version__,
            "methods": entries,
        }

    server = RequestHttpServer(config, request_once=request_once)
    with pytest.raises(StartupRefusal, match="declarations differ"):
        server.start()
    assert not (tmp_path / "runtime" / "server.json").exists()
