"""Embedded HTTP request package and catalog surface."""

from __future__ import annotations

import json
from pathlib import Path
import time

import pytest

from mobe import __version__
from mobe.core.edge.api.interface import daemon_catalog as local_catalog
from mobe.gui.request.request_http import (
    RequestHttpConfig,
    RequestHttpServer,
)
from mobe.gui.request.request_http.config import Budgets

OWNER = "native-host-owner"
ACTOR = f"user:{OWNER}"
NONCE = "0123456789abcdef0123456789abcdef"
ROOT = Path(__file__).resolve().parents[4]


def _config(tmp_path: Path) -> RequestHttpConfig:
    return RequestHttpConfig(
        socket_path=Path("/tmp/daemon.sock"),
        owner=OWNER,
        actor=ACTOR,
        allowed_hosts=("127.0.0.1",),
        budgets=Budgets(15.0, 5.0, 262144, 8388608, 8, 5.0),
    )


def _entries() -> list[dict]:
    entries = []
    for entry in local_catalog()["methods"]:
        item = dict(entry)
        item["declared"] = True
        item["state"] = "available" if entry["httpExposed"] else "disabled"
        item["callable"] = item["state"] == "available"
        item["reason"] = None if item["state"] == "available" else "SERVICE_NOT_READY"
        entries.append(item)
    return entries


def _fake():
    def request_once(method: str, params: dict, **_kwargs):
        if method == "ping":
            return {
                "version": __version__,
                "nodeId": "native-host-node",
                "owner": OWNER,
                "epoch": "epoch-1",
                "phase": "serving",
                "restorePending": False,
            }
        return {
            "schemaVersion": 1,
            "catalogVersion": "1",
            "epoch": "epoch-1",
            "packageVersion": __version__,
            "methods": _entries(),
        }

    return request_once


def test_catalog_has_no_host_contract(tmp_path: Path) -> None:
    server = RequestHttpServer(_config(tmp_path), request_once=_fake())
    server.start()
    try:
        envelope = server._catalog("no-host-contract", time.monotonic())
    finally:
        server.shutdown()
    assert "hostContract" not in envelope.payload
    assert "hostContractVersion" not in envelope.payload
    contract = json.loads(
        (ROOT / "contract" / "http-request" / "http-contract.v1.json").read_text(
            encoding="utf-8"
        )
    )
    catalog = contract["catalogResponse"] if "catalogResponse" in contract else contract
    text = json.dumps(catalog)
    assert "hostContract" not in text
    assert not (ROOT / "contract" / "native-host").exists()


def test_external_promotion_modules_are_gone() -> None:
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mobe.gui.request.request_http.bootstrap.external")
    assert not hasattr(
        importlib.import_module("mobe.gui.request.request_http.catalog"),
        "host_contract_document",
    )


def test_the_launch_nonce_and_owner_stop_channel_are_gone(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        RequestHttpServer(_config(tmp_path), request_once=_fake(), launch_nonce=NONCE)
    assert not hasattr(RequestHttpServer(_config(tmp_path), request_once=_fake()), "launch_nonce")


def test_a_local_bootstrap_principal_is_refused(tmp_path: Path) -> None:
    from dataclasses import replace

    from mobe.gui.request.request_http.server import StartupRefusal

    config = replace(
        _config(tmp_path), principal_kind="local-bootstrap", owner=None, actor=None
    )
    with pytest.raises(StartupRefusal) as refusal:
        RequestHttpServer(config, request_once=_fake())
    assert refusal.value.code == "UNSUPPORTED_PRINCIPAL"


def test_the_ownerless_http_login_host_is_gone() -> None:
    import importlib

    import mobe.daemon as daemon_face

    assert not hasattr(daemon_face, "BootstrapHttpHost")
    assert "BootstrapHttpHost" not in daemon_face.__all__
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mobe.core.app.application.onboarding.http")
    package = importlib.import_module("mobe.gui.request.request_http.bootstrap")
    assert not hasattr(package, "bootstrap_http")
    assert not hasattr(package, "serve_bootstrap")
    assert not (ROOT / "contract" / "wire" / "daemon-login-http-bootstrap.md").exists()


def test_every_face_name_resolves_without_loading_bootstrap_gui() -> None:
    import subprocess
    import sys

    probe = (
        "import json, sys\n"
        "import mobe.gui.request.request_http as face\n"
        "gui = 'mobe.gui.request.request_http.bootstrap.gui'\n"
        "resolved = [name for name in face.__all__ if getattr(face, name, None) is not None]\n"
        "from mobe.gui.request.request_http import catalog, server\n"
        "same = [face.CatalogProblem is catalog.CatalogProblem, face.build_view is catalog.build_view,"
        " face.Rebound is server.Rebound]\n"
        "print(json.dumps({'names': sorted(face.__all__), 'resolved': sorted(resolved),"
        " 'same': same, 'gui_loaded': gui in sys.modules}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", probe], capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0, result.stderr
    names = [
        "CatalogProblem",
        "Rebound",
        "RequestHttpConfig",
        "RequestHttpServer",
        "StartupRefusal",
        "build_view",
    ]
    assert json.loads(result.stdout) == {
        "names": names,
        "resolved": names,
        "same": [True] * 3,
        "gui_loaded": False,
    }


def test_request_http_has_no_standalone_entry() -> None:
    import subprocess
    import sys

    from mobe.gui.request import request_http

    result = subprocess.run(
        [sys.executable, "-B", "-m", request_http.__name__],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert (result.returncode, hasattr(request_http, "serve")) == (1, False)
    assert "cannot be directly executed" in result.stderr


def test_the_http_post_reply_response_is_gone() -> None:
    import importlib

    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mobe.gui.request.request_http.bootstrap.response")
    app_module = importlib.import_module("mobe.gui.request.request_http.app")
    assert not hasattr(app_module, "after_reply_response")
    assert not hasattr(app_module, "InitializeResponse")
