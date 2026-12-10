# Decision record (owner 2026-12-10, legacy disposition #554 section 7; no
# inline comments by repository rule):
# - The ten methods below had no caller left once the old GUI pages were
#   removed: the old provider-key reads/writes behind those pages,
#   message.history (the CLI and the GUI read conversations.history),
#   org.execute (an alias of org.join) and the onboarding.firstRun wizard.
#   onboarding.initialize and onboarding.device.ensure stay.
# - Each name leaves every table that names a method: the registry, the
#   migrated record, the live catalog, the live and committed OpenAPI
#   documents and the committed request declarations; the router answers
#   METHOD_NOT_FOUND, the same code as a name that never existed.
"""The legacy request methods retired on 2026-12-10 are not daemon methods."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe.core.app.application import DaemonRequestError
from mobe.core.edge.api.request_catalog import daemon_catalog, daemon_openapi
from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)

METHODS = (
    "agent.provider.auth.list",
    "agent.secret.provider-configure",
    "agent.secret.provider-test",
    "message.history",
    "org.execute",
    "onboarding.firstRun.begin",
    "onboarding.firstRun.bind",
    "onboarding.firstRun.cancel",
    "onboarding.firstRun.confirm",
    "onboarding.firstRun.skip",
)
KEPT = ("onboarding.initialize", "onboarding.device.ensure", "org.join", "conversations.history")
ROOT = Path(__file__).resolve().parents[5]
SNAPSHOT = ROOT / "contract" / "daemon-request" / "openapi.json"
DECLARATIONS = ROOT / "src" / "mobe" / "kernel" / "impl" / "contracts" / "daemon" / "request_declarations" / "declarations.json"


def test_the_registry_and_the_migrated_record_do_not_name_them() -> None:
    assert [name for name in METHODS if name in METHOD_REGISTRY.names] == []
    assert [name for name in METHODS if name in MIGRATED_METHODS] == []
    assert [name for name in KEPT if name not in METHOD_REGISTRY.names] == []


def test_the_live_catalog_does_not_list_them() -> None:
    names = [entry["name"] for entry in daemon_catalog()["methods"]]
    assert [name for name in METHODS if name in names] == []


def test_the_live_and_committed_openapi_do_not_list_them() -> None:
    for document in (daemon_openapi(), json.loads(SNAPSHOT.read_text(encoding="utf-8"))):
        names = [entry["name"] for entry in document["x-mobe-methods"]]
        paths = [path.rsplit("/", 1)[-1] for path in document["paths"]]
        assert [name for name in METHODS if name in names] == []
        assert [name for name in METHODS if name in paths] == []


def test_the_committed_declarations_do_not_name_them() -> None:
    text = DECLARATIONS.read_text(encoding="utf-8")
    assert [name for name in METHODS if f'"{name}"' in text] == []


@pytest.mark.parametrize("method", METHODS)
def test_the_router_answers_method_not_found(tmp_path: Path, method: str) -> None:
    app = application(tmp_path)

    with pytest.raises(DaemonRequestError) as raised:
        app.handle(method, {}, _trusted_message_origin="ipc")

    assert raised.value.code == "METHOD_NOT_FOUND"
