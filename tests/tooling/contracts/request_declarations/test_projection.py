"""The packaged Daemon Request declaration projection equals the registry.

The HTTP request entry and GUI admission read the projection instead of the
daemon's in-process registry, so the digest they compare with ``daemon.catalog``,
the OpenAPI owner tags and the OpenAPI examples must be exactly what the
registry gives.  Tests may import the registry; product code on the GUI side
may not.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from mobe.gui.request.request_http.catalog import (
    DECLARATION_FIELDS,
    OPTIONAL_DECLARATION_FIELDS,
    declaration_digest,
    declaration_document,
)
from mobe.core.edge.api.interface import daemon_openapi
from mobe.core.edge.api.interface import daemon_catalog
from mobe.kernel import daemon_request_declarations, daemon_request_examples

ROOT = Path(__file__).resolve().parents[4]
GENERATOR = "scripts/verify/dump_daemon_request_declarations.py"
CONTRACT = "contract/daemon-request/openapi.json"
PROJECTION = "src/mobe/kernel/impl/contracts/daemon/request_declarations/declarations.json"


def _generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("dump_daemon_request_declarations", ROOT / GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _owners(entries: list[dict]) -> dict[str, str]:
    return {
        entry["name"]: entry["owner"]
        for entry in entries
        if isinstance(entry.get("name"), str) and isinstance(entry.get("owner"), str)
    }


def _check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(root / GENERATOR), "--check"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def test_declarations_digest_equals_the_registry_catalog() -> None:
    registry = daemon_catalog()["methods"]
    packaged = daemon_request_declarations()

    assert declaration_document(packaged) == declaration_document(registry)
    assert declaration_digest(packaged) == declaration_digest(registry)
    assert sorted(entry["name"] for entry in packaged) == sorted(entry["name"] for entry in registry)


def test_owner_map_equals_the_registry_catalog() -> None:
    assert _owners(daemon_request_declarations()) == _owners(daemon_catalog()["methods"])


def test_examples_equal_the_registry_openapi_operations() -> None:
    expected = {
        operation["operationId"]: operation["x-mobe-examples"]
        for path in daemon_openapi()["paths"].values()
        for operation in path.values()
        if "x-mobe-examples" in operation
    }

    assert expected
    assert daemon_request_examples() == expected


def test_generator_keeps_exactly_the_digest_fields() -> None:
    generator = _generator()

    assert generator.DECLARATION_FIELDS == DECLARATION_FIELDS
    assert generator.PRESENCE_FIELDS == OPTIONAL_DECLARATION_FIELDS == ("preview", "previewOf", "timeoutSeconds")


def test_callers_get_independent_copies() -> None:
    first = daemon_request_declarations()
    first[0]["owner"] = "changed"
    examples = daemon_request_examples()
    examples.clear()

    assert daemon_request_declarations()[0]["owner"] != "changed"
    assert daemon_request_examples()


def test_check_passes_on_the_committed_projection() -> None:
    result = _check(ROOT)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"PASS {PROJECTION}"


def test_check_fails_on_a_changed_projection_or_contract(tmp_path: Path) -> None:
    for relative in (GENERATOR, CONTRACT, PROJECTION):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)
    assert _check(tmp_path).returncode == 0

    projection = tmp_path / PROJECTION
    document = json.loads(projection.read_text(encoding="utf-8"))
    document["methods"][0]["owner"] = "changed"
    projection.write_text(json.dumps(document, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    changed = _check(tmp_path)
    assert changed.returncode == 1
    assert "is stale" in changed.stderr

    shutil.copy2(ROOT / PROJECTION, projection)
    contract = tmp_path / CONTRACT
    document = json.loads(contract.read_text(encoding="utf-8"))
    document["x-mobe-methods"][0]["owner"] = "changed"
    contract.write_text(json.dumps(document, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    assert _check(tmp_path).returncode == 1

    projection.unlink()
    missing = _check(tmp_path)
    assert missing.returncode == 1
    assert "run with --write" in missing.stderr
