"""Private ``hc`` state, binary, socket, and session path helpers.

2026-12-03 (hc-intg S1/S3 merge): an implicit hc home is the home authority's
answer (``default_mobe_home`` in ``configuration/home``), not a home this
module derives from the user's directory by itself.  ``_resolve_home`` is the
one place in this module that turns ``None`` into a home.
"""

from __future__ import annotations

import hashlib
from pathlib import Path, PureWindowsPath

from mobe.kernel.impl.configuration.home import default_mobe_home
from mobe.kernel.impl.manysys.process.ports import hc_core_local_endpoint


def _resolve_home(home: Path | None) -> Path:
    candidate = default_mobe_home()[0] if home is None else Path(home)
    return candidate.resolve()


def _validate_hc_version(version: str) -> str:
    if (
        not isinstance(version, str)
        or not version
        or version in {".", ".."}
        or "/" in version
        or "\\" in version
        or "\x00" in version
        or ":" in version
        or PureWindowsPath(version).drive
        or Path(version).name != version
    ):
        raise ValueError("hc version must be one safe path segment")
    return version


def hc_state_root(home: Path | None = None) -> Path:
    return _resolve_home(home) / "state" / "hc"


def hc_bin_root(home: Path | None = None) -> Path:
    return hc_state_root(home) / "bin"


def hc_version_root(version: str, home: Path | None = None) -> Path:
    return hc_bin_root(home) / _validate_hc_version(version)


def hc_core_root(home: Path | None = None) -> Path:
    return hc_state_root(home) / "core"


def hc_core_socket_path(home: Path | None = None) -> Path:
    resolved = _resolve_home(home)
    return hc_core_local_endpoint(hc_core_root(resolved), hc_session_name(resolved))


def hc_session_name(home: Path | None = None) -> str:
    digest = hashlib.sha256(str(_resolve_home(home)).encode("utf-8")).hexdigest()[:12]
    return f"mobe-{digest}"


__all__ = [
    "hc_bin_root",
    "hc_core_root",
    "hc_core_socket_path",
    "hc_session_name",
    "hc_state_root",
    "hc_version_root",
]
