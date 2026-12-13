# Decision record (boundary-gui-host move-A, 2026-12-08):
# - Rule M1 lets the GUI side read kernel and the Daemon Request contract, never
#   core.  The HTTP request entry and GUI admission used to read the daemon's
#   in-process method registry for two things: the declaration entries whose
#   digest is compared with the daemon's ``daemon.catalog`` answer
#   (``DECLARATION_MISMATCH``), and the owners and per-operation examples of
#   the served OpenAPI.  They now read ``declarations.json``, a projection of
#   ``contract/daemon-request/openapi.json`` written by
#   ``scripts/verify/dump_daemon_request_declarations.py`` and registered as a
#   declared generated output, so CI proves it equals the contract and the
#   contract equals the registry.
# - Place: kernel, next to the other Daemon Request contract types.  Both
#   sides may import kernel (core today, the GUI package once ``request_http``
#   moves there), so the data does not move again with that step and no
#   import edge is added.  The data is a package file read with
#   ``importlib.resources``; the wheel ships everything under ``src/mobe``.
# - The file is parsed once per process; every call returns a deep copy, as
#   ``daemon_catalog()`` did, so a caller cannot change what the next one reads.
"""Packaged Daemon Request declarations: the contract's declaration projection."""

from __future__ import annotations

import copy
import functools
from importlib.resources import files
import json
from typing import Any

RESOURCE = "declarations.json"
SCHEMA_VERSION = 1


@functools.lru_cache(maxsize=1)
def _document() -> dict[str, Any]:
    document = json.loads(files(__name__).joinpath(RESOURCE).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(f"{RESOURCE}: schemaVersion is not {SCHEMA_VERSION}")
    if not isinstance(document.get("methods"), list) or not isinstance(document.get("examples"), dict):
        raise ValueError(f"{RESOURCE}: methods or examples has the wrong shape")
    return document


def daemon_request_declarations() -> list[dict[str, Any]]:
    """Return the declaration entries of every Daemon Request method, by name."""

    return copy.deepcopy(_document()["methods"])


def daemon_request_examples() -> dict[str, list[dict[str, Any]]]:
    """Return the ``x-mobe-examples`` of every HTTP operation, by ``operationId``."""

    return copy.deepcopy(_document()["examples"])


__all__ = ["daemon_request_declarations", "daemon_request_examples"]
