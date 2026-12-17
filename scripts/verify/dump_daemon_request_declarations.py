#!/usr/bin/env python3
# Decision record (boundary-gui-host move-A, 2026-12-08):
# - The HTTP request entry and GUI admission compare the daemon's
#   ``daemon.catalog`` declarations with this package's own, and project
#   per-operation examples into the served OpenAPI.  They read a projection of
#   the Daemon Request contract instead of the daemon's in-process method
#   registry, so the GUI side needs no core import for it.
# - The installed wheel must carry that data, but not the whole 5 MB contract:
#   the projection keeps only the declaration fields of ``x-mobe-methods`` that
#   the declaration digest reads (``DECLARATION_FIELDS`` plus ``preview`` and
#   ``previewOf``, each kept only where the contract has it, because the digest
#   reads absent and null alike but the two preview keys by presence) and the
#   ``x-mobe-examples`` of every ``paths`` operation, keyed by ``operationId``.
#   The owner map is read from the kept ``owner`` field.
# - The script reads only the committed contract file and imports nothing from
#   ``mobe``: its declared sources are that file and this script, so a
#   regeneration never depends on the product tree.  The field list here is
#   pinned to ``request_http.catalog.DECLARATION_FIELDS`` by a test.
"""Write or check the packaged Daemon Request declaration projection.

``--check`` is the CI/test-facing mode; ``--write`` is the reviewed
regeneration step after ``scripts/verify/dump_daemon_openapi.py --write``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "contract" / "daemon-request" / "openapi.json"
TARGET = (
    ROOT / "src" / "mobe" / "kernel" / "impl" / "contracts" / "daemon"
    / "request_declarations" / "declarations.json"
)
SCHEMA_VERSION = 1
DECLARATION_FIELDS = (
    "name",
    "owner",
    "httpExposed",
    "httpBinding",
    "mode",
    "mutates",
    "retry",
    "confirmation",
    "audience",
    "paramsSchema",
    "resultSchema",
    "errors",
    "ipcParamValidation",
)
PRESENCE_FIELDS = ("preview", "previewOf", "timeoutSeconds")


def project(contract: dict[str, Any]) -> dict[str, Any]:
    """Reduce the contract to the declaration fields and operation examples."""

    kept = DECLARATION_FIELDS + PRESENCE_FIELDS
    methods = sorted(
        (
            {field: entry[field] for field in kept if field in entry}
            for entry in contract["x-mobe-methods"]
        ),
        key=lambda entry: str(entry["name"]),
    )
    examples = {
        operation["operationId"]: operation["x-mobe-examples"]
        for path in contract["paths"].values()
        for operation in path.values()
        if "x-mobe-examples" in operation
    }
    return {
        "schemaVersion": SCHEMA_VERSION,
        "source": SOURCE.relative_to(ROOT).as_posix(),
        "methods": methods,
        "examples": examples,
    }


def dumps(document: object) -> str:
    return json.dumps(document, sort_keys=True, indent=1, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="compare the projection")
    mode.add_argument("--write", action="store_true", help="rewrite the projection")
    args = parser.parse_args(argv)
    try:
        contract = json.loads(SOURCE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"missing {SOURCE.relative_to(ROOT)}", file=sys.stderr)
        return 1
    expected = dumps(project(contract))
    if args.write:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(expected, encoding="utf-8", newline="\n")
        print(f"wrote {TARGET.relative_to(ROOT)}")
        return 0
    try:
        actual = TARGET.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"missing {TARGET.relative_to(ROOT)}; run with --write", file=sys.stderr)
        return 1
    if actual != expected:
        print(
            f"{TARGET.relative_to(ROOT)} is stale; run "
            "`uv run python scripts/verify/dump_daemon_request_declarations.py --write`",
            file=sys.stderr,
        )
        return 1
    print(f"PASS {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
