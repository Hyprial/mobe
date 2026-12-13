# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Consolidates the leaf left-orgs reader from
#   forwarding/membership/hardening/left_orgs.py into
#   tailnet/maintenance/left_orgs.py so consumers import via the public
#   tailnet face (or org.network.state within domain/org).
"""Leaf: the orgs this node has left (``state/tailcat/left-orgs.json``)."""

from __future__ import annotations

import json
from pathlib import Path

LEFT_ORGS_RELPATH = "state/tailcat/left-orgs.json"


def left_orgs_path(home: Path) -> Path:
    return Path(home) / LEFT_ORGS_RELPATH


def read_left_orgs(home: Path) -> list[str]:
    """The orgs this node has left; an absent or corrupt file means none."""
    try:
        raw = left_orgs_path(home).read_text(encoding="utf-8")
    except OSError:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(value, list):
        return []
    return sorted({org for org in value if isinstance(org, str)})


__all__ = [
    "LEFT_ORGS_RELPATH",
    "left_orgs_path",
    "read_left_orgs",
]
