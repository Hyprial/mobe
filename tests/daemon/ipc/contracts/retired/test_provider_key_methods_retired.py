# Decision record (coordinator ruling 2026-12-10, Batch B inventory table 1;
# no inline comments by repository rule):
# - The five provider-key request methods below had no caller left but their
#   own CLI commands once the old GUI pages were removed, so they leave with
#   those commands and without compatibility or migration code.
# - Each name leaves every table that names a method: the registry, the
#   migrated record, the live catalog, the live and committed OpenAPI
#   documents and the committed request declarations; the router answers
#   METHOD_NOT_FOUND, the same code as a name that never existed.
# - The CLI commands `mobe agent provider grant-key|allow|revoke|status|logout`
#   and `mobe agent secret provider-write` leave the live command tree, the
#   committed surface snapshot and the generated command inventory.
# - agent.provider.default, agent.provider.login, agent.secret.grant and
#   agent.secret.provider-list stay, as do `mobe agent provider login|default`
#   and `mobe agent secret grant`.
"""The provider-key methods and commands retired on 2026-12-10 are gone."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mobe.cli.runtime import entry as cli
from mobe.cli.surface import extract_cli_surface
from mobe.core.app.application import DaemonRequestError
from mobe.core.edge.api.request_catalog import daemon_catalog, daemon_openapi
from mobe.core.edge.api.request_catalog.migration import MIGRATED_METHODS
from mobe.core.edge.api.request_catalog.registry import METHOD_REGISTRY
from tests.identity.agents.registry.entity.support import (
    _close_test_applications as _close_test_applications,
    application,
)

METHODS = (
    "agent.provider.logout",
    "agent.provider.allow",
    "agent.provider.revoke",
    "agent.provider.status",
    "agent.secret.provider-write",
)
KEPT = (
    "agent.provider.default",
    "agent.provider.login",
    "agent.secret.grant",
    "agent.secret.provider-list",
)
COMMANDS = (
    "mobe agent provider grant-key",
    "mobe agent provider allow",
    "mobe agent provider revoke",
    "mobe agent provider status",
    "mobe agent provider logout",
    "mobe agent secret provider-write",
)
KEPT_COMMANDS = (
    "mobe agent provider login",
    "mobe agent provider default",
    "mobe agent secret grant",
)
ROOT = Path(__file__).resolve().parents[5]
SNAPSHOT = ROOT / "contract" / "daemon-request" / "openapi.json"
DECLARATIONS = ROOT / "src" / "mobe" / "kernel" / "impl" / "contracts" / "daemon" / "request_declarations" / "declarations.json"
CLI_SURFACE = ROOT / "contract" / "cli" / "surface.json"
CLI_INVENTORY = ROOT / "docs" / "reference" / "cli-command-inventory.json"


def test_the_registry_and_the_migrated_record_do_not_name_them() -> None:
    assert [name for name in METHODS if name in METHOD_REGISTRY.names] == []
    assert [name for name in METHODS if name in MIGRATED_METHODS] == []
    assert [name for name in KEPT if name not in METHOD_REGISTRY.names] == []


def test_the_live_catalog_does_not_list_them() -> None:
    names = [entry["name"] for entry in daemon_catalog()["methods"]]
    assert [name for name in METHODS if name in names] == []
    assert [name for name in KEPT if name not in names] == []


def test_the_live_and_committed_openapi_do_not_list_them() -> None:
    for document in (daemon_openapi(), json.loads(SNAPSHOT.read_text(encoding="utf-8"))):
        names = [entry["name"] for entry in document["x-mobe-methods"]]
        paths = [path.rsplit("/", 1)[-1] for path in document["paths"]]
        assert [name for name in METHODS if name in names] == []
        assert [name for name in METHODS if name in paths] == []
        assert [name for name in KEPT if name not in names] == []


def test_the_committed_declarations_do_not_name_them() -> None:
    text = DECLARATIONS.read_text(encoding="utf-8")
    assert [name for name in METHODS if f'"{name}"' in text] == []
    assert [name for name in KEPT if f'"{name}"' not in text] == []


@pytest.mark.parametrize("method", METHODS)
def test_the_router_answers_method_not_found(tmp_path: Path, method: str) -> None:
    app = application(tmp_path)

    with pytest.raises(DaemonRequestError) as raised:
        app.handle(method, {}, _trusted_message_origin="ipc")

    assert raised.value.code == "METHOD_NOT_FOUND"


def test_the_cli_tree_and_its_records_do_not_register_the_commands() -> None:
    live = {entry["path"] for entry in extract_cli_surface(cli.app)["commands"]}
    surface = {
        entry["path"]
        for entry in json.loads(CLI_SURFACE.read_text(encoding="utf-8"))["commands"]
    }
    inventory = {
        f"mobe {entry['path']}"
        for entry in json.loads(CLI_INVENTORY.read_text(encoding="utf-8"))["commands"]
    }

    for paths in (live, surface, inventory):
        assert [path for path in COMMANDS if path in paths] == []
        assert [path for path in KEPT_COMMANDS if path not in paths] == []
