"""Compatibility delegates until mesh step 5 (#2312) migrates the remaining readers."""

from pathlib import Path

import mobe.core.runtime.ports as ports

LEFT_ORGS_RELPATH = ports.LEFT_ORGS_RELPATH


def left_orgs_path(home: Path) -> Path:
    return ports.left_orgs_path(home)


def read_left_orgs(home: Path) -> list[str]:
    return ports.read_left_orgs(home)


__all__ = ["LEFT_ORGS_RELPATH", "left_orgs_path", "read_left_orgs"]
