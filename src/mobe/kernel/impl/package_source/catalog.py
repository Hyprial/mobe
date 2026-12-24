"""The package indexes mobe may choose from, and when it must not choose.

This list is the only one in the product.  A mirror joins it only after its
published terms were read: the terms and the sources left out are recorded in
``docs/design/package-source-selection-2026-12-24.md``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mobe.kernel.impl.manysys import system_config_directories


@dataclass(frozen=True, slots=True)
class PackageSource:
    """One package index and the address its files are served from."""

    name: str
    index_url: str
    files_url: str
    files_on_index_host: bool = True


@dataclass(frozen=True, slots=True)
class PackageSample:
    """The fixed file whose first bytes every source must serve identically."""

    project: str
    path: str
    size: int
    sha256: str


OFFICIAL_SOURCE = PackageSource(
    name="pypi",
    index_url="https://pypi.org/simple",
    files_url="https://files.pythonhosted.org",
    files_on_index_host=False,
)

MIRROR_SOURCES = (
    PackageSource(
        name="huaweicloud",
        index_url="https://repo.huaweicloud.com/repository/pypi/simple",
        files_url="https://repo.huaweicloud.com/repository/pypi",
    ),
)

SAMPLE = PackageSample(
    project="iniconfig",
    path=(
        "packages/f1/29/74242b7d72385e29bcc5563fba67dad94943d7cd03552bac320d597f29b2/"
        "greenlet-3.2.4-cp310-cp310-musllinux_1_2_aarch64.whl"
    ),
    size=1 << 20,
    sha256="d5dcbcfd3d1b1aaa791238d8db1a18debcf393e06f6a31a035fa0ae48024d3af",
)

_TRUE = ("1", "true", "t", "yes", "y", "on")

NETWORK_ISOLATED_NAME = "MOBE_NETWORK_ISOLATED"

USER_INDEX_NAMES = (
    "UV_DEFAULT_INDEX",
    "UV_INDEX_URL",
    "UV_INDEX",
    "UV_EXTRA_INDEX_URL",
    "UV_FIND_LINKS",
    "UV_NO_INDEX",
    "UV_OFFLINE",
    "UV_CONFIG_FILE",
)


def _uv_config_files(environ: Mapping[str, str]) -> tuple[Path, ...]:
    """Where uv looks for the user's and the system's ``uv.toml``."""

    roots: list[Path] = []
    configured = environ.get("XDG_CONFIG_HOME")
    if configured:
        roots.append(Path(configured))
    elif environ.get("HOME"):
        roots.append(Path(environ["HOME"]) / ".config")
    if environ.get("APPDATA"):
        roots.append(Path(environ["APPDATA"]))
    roots.extend(system_config_directories(environ))
    return tuple(root / "uv" / "uv.toml" for root in roots)


def _exists(path: Path) -> bool:
    """An unreadable location counts as configured: the user's setting wins."""

    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return True


def why_not_to_choose(environ: Mapping[str, str]) -> str | None:
    """The reason to leave uv's own source alone, or ``None`` to choose one."""

    if NETWORK_ISOLATED_NAME in environ or NETWORK_ISOLATED_NAME in os.environ:
        return "network isolated"
    if any(environ.get(name) for name in USER_INDEX_NAMES):
        return "set by the user"
    if environ.get("UV_NO_CONFIG", "").lower() not in _TRUE and any(map(_exists, _uv_config_files(environ))):
        return "set by the user"
    return None
