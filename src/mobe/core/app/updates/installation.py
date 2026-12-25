# Decisions (owner 2026-12-10, script-install auto-upgrade):
# - Ordinary users install with install.sh / install.ps1 only.  Only that kind of
#   install ("script") upgrades itself; package-index, VCS and local installs are
#   developer installs, reported and skipped, never refused with an error.
# - A script install is a file:// wheel whose basename and version match the
#   installer receipt.  A bare file:// wheel is not enough (a developer can build
#   and install one by hand), and the receipt alone is not enough (it outlives
#   the tool environment); the pair is what binds receipt to active install.
# - autoUpgrade stays a per-home settings.json key.  An explicit true/false
#   wins; when absent, script installs default on and every other kind off.  An
#   unreadable settings.json is off (fail closed): the scheduler must not crash.
# - The uv used for upgrades is found where install.sh finds it: PATH first,
#   then ${UV_INSTALL_DIR:-~/.local/bin}.  Nothing else is guessed.
"""Installed-mobe discovery, install kind, autoUpgrade switch and uv guards."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from importlib.metadata import distribution as package_distribution
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

from mobe.kernel import atomic_json_write

from .environment import clear_update_environment
from .receipt import InstallReceipt, read_install_receipt

Json = dict[str, Any]


UV_INSTALL_TIMEOUT = 900.0


UV_TOOL_DIR_PROBE_TIMEOUT = 10.0


INSTALL_KIND_SCRIPT = "script"


INSTALL_KIND_INDEX = "developer-index"


INSTALL_KIND_VCS = "developer-vcs"


INSTALL_KIND_LOCAL = "developer-local"


DEVELOPER_UPGRADE_HINTS = {
    INSTALL_KIND_INDEX: "developer install from a package index: upgrade it yourself (uv tool upgrade mobe)",
    INSTALL_KIND_VCS: "developer install from a git source: upgrade it yourself by reinstalling from source",
    INSTALL_KIND_LOCAL: "developer install from a local checkout or wheel: upgrade it yourself",
}


class UpdateProbeError(RuntimeError):
    """The update channel, the installation or uv could not be determined."""


@dataclass(frozen=True, slots=True)
class Installation:
    """What the current mobe install is, per its PEP 610 packaging metadata."""

    version: str | None
    url: str | None
    from_package_index: bool = False
    vcs: bool = False
    editable: bool = False
    archive: bool = False
    archive_sha256: str | None = None


def read_installation(dist_name: str = "mobe") -> Installation:
    """Read the installed distribution's version and PEP 610 origin."""

    try:
        dist = package_distribution(dist_name)
    except PackageNotFoundError:
        return Installation(version=None, url=None)
    version = dist.version
    try:
        raw = dist.read_text("direct_url.json")
    except OSError:
        return Installation(version=version, url=None)
    if raw is None:
        return Installation(version=version, url=None, from_package_index=True)
    try:
        record = json.loads(raw)
    except json.JSONDecodeError:
        return Installation(version=version, url=None)
    if not isinstance(record, dict):
        return Installation(version=version, url=None)
    raw_url = record.get("url")
    url = raw_url if isinstance(raw_url, str) and raw_url else None
    dir_info = record.get("dir_info")
    archive = record.get("archive_info")
    digest = None
    if isinstance(archive, dict):
        hashes = archive.get("hashes")
        legacy_hash = archive.get("hash")
        if isinstance(hashes, dict) and "sha256" in hashes:
            digest = str(hashes["sha256"]).lower()
        elif isinstance(legacy_hash, str) and legacy_hash.startswith("sha256="):
            digest = legacy_hash.removeprefix("sha256=").lower()
    return Installation(
        version=version,
        url=url,
        vcs=isinstance(record.get("vcs_info"), dict),
        editable=isinstance(dir_info, dict) and dir_info.get("editable") is True,
        archive=isinstance(archive, dict),
        archive_sha256=digest,
    )


def _local_wheel_basename(installation: Installation) -> str | None:
    if installation.url is None or not installation.archive:
        return None
    try:
        parts = urlsplit(installation.url)
    except ValueError:
        return None
    if parts.scheme.lower() != "file":
        return None
    name = PurePosixPath(unquote(parts.path)).name
    return name if name.endswith(".whl") else None


def installation_kind(
    installation: Installation, receipt: InstallReceipt | None
) -> str:
    """Classify the active install: ``script`` or one of the developer kinds."""

    if installation.from_package_index:
        return INSTALL_KIND_INDEX
    if installation.editable:
        return INSTALL_KIND_LOCAL
    if installation.vcs:
        if (installation.url or "").lower().startswith(("file:", "git+file:")):
            return INSTALL_KIND_LOCAL
        return INSTALL_KIND_VCS
    wheel = _local_wheel_basename(installation)
    if (
        wheel is not None
        and receipt is not None
        and receipt.wheel_asset_name == wheel
        and receipt.installed_version == installation.version
        and installation.archive_sha256 in (None, receipt.wheel_sha256)
    ):
        return INSTALL_KIND_SCRIPT
    return INSTALL_KIND_LOCAL


def current_install_kind(environ: Mapping[str, str] | None = None) -> str:
    """The kind of the install this process runs from."""

    return installation_kind(read_installation(), read_install_receipt(environ))


def installation_origin(installation: Installation) -> str | None:
    """Return the PEP 610 origin exactly as recorded, for reporting."""

    return installation.url


AUTOUPGRADE_SETTINGS_KEY = "autoUpgrade"


AUTOUPGRADE_KEY_ALIASES = (AUTOUPGRADE_SETTINGS_KEY, "auto-upgrade")


AUTOUPGRADE_DISABLED_REASON = "disabled"


def explicit_auto_upgrade(mobe_home: Path) -> bool | None:
    """The explicit ``settings.json`` ``autoUpgrade`` value, or None when unset.

    An unreadable file or a non-boolean value reads as an explicit ``False``.
    """

    path = Path(mobe_home) / "settings.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(record, dict):
        return False
    if AUTOUPGRADE_SETTINGS_KEY not in record:
        return None
    return record[AUTOUPGRADE_SETTINGS_KEY] is True


def auto_upgrade_enabled(
    mobe_home: Path, *, install_kind: str | None = None
) -> bool:
    """Whether scheduled upgrades run for this home and install."""

    kind = current_install_kind() if install_kind is None else install_kind
    if kind != INSTALL_KIND_SCRIPT:
        return False
    explicit = explicit_auto_upgrade(mobe_home)
    return True if explicit is None else explicit


def write_auto_upgrade(enabled: bool, mobe_home: Path) -> Path:
    """Persist the ``autoUpgrade`` switch; refuse to clobber an unparseable file."""

    path = Path(mobe_home) / "settings.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        record = {}
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot parse {path}: {error}") from error
    if not isinstance(record, dict):
        raise ValueError(f"cannot parse {path}: top level is not an object")
    record[AUTOUPGRADE_SETTINGS_KEY] = bool(enabled)
    atomic_json_write(path, record)
    return path


SERVICE_UV_PATH_ENV = "MOBE_SERVICE_UV_PATH"


def find_uv(
    environ: Mapping[str, str] | None = None,
    *,
    include_service_record: bool = False,
) -> str | None:
    """Find uv on PATH, in the installer directory, and optionally via the service record."""

    env = os.environ if environ is None else environ
    found = shutil.which("uv", path=env.get("PATH"))
    if found:
        return found
    install_dir = env.get("UV_INSTALL_DIR") or str(Path.home() / ".local" / "bin")
    found = shutil.which("uv", path=install_dir)
    if found:
        return found
    if include_service_record:
        recorded = env.get(SERVICE_UV_PATH_ENV)
        if recorded:
            try:
                candidate = Path(recorded)
                if (
                    candidate.is_absolute()
                    and candidate.is_file()
                    and os.access(candidate, os.X_OK)
                ):
                    return str(candidate)
            except (OSError, ValueError):
                pass
    return None


def locate_uv(environ: Mapping[str, str] | None = None) -> str:
    """Find uv on PATH, in the installer directory, or via the service record."""

    found = find_uv(environ, include_service_record=True)
    if found:
        return found
    env = os.environ if environ is None else environ
    install_dir = env.get("UV_INSTALL_DIR") or str(Path.home() / ".local" / "bin")
    raise UpdateProbeError(
        f"uv was not found on PATH or in {install_dir}; the installer uses these "
        "two places, so mobe cannot upgrade itself without one of them"
    )


def resolve_uv_tool_dir(
    environ: Mapping[str, str] | None = None,
    runner: Callable[..., Any] | None = None,
    *,
    uv: str = "uv",
) -> Json:
    """Resolve where ``uv tool install`` will write, by uv's own precedence."""

    env = os.environ if environ is None else environ
    explicit = env.get("UV_TOOL_DIR")
    if explicit:
        return {
            "toolDir": str(Path(explicit).expanduser()),
            "toolDirSource": "UV_TOOL_DIR",
        }
    run = runner if runner is not None else subprocess.run
    try:
        completed = run(
            [uv, "tool", "dir"],
            text=True,
            capture_output=True,
            check=False,
            timeout=UV_TOOL_DIR_PROBE_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        completed = None
    if completed is not None and completed.returncode == 0:
        first = (completed.stdout or "").strip().splitlines()
        if first and os.path.isabs(first[0].strip()):
            return {
                "toolDir": first[0].strip(),
                "toolDirSource": "uv-tool-dir",
            }
    xdg = env.get("XDG_DATA_HOME")
    if xdg:
        conventional = Path(xdg).expanduser() / "uv" / "tools"
    elif env.get("HOME"):
        conventional = Path(env["HOME"]) / ".local" / "share" / "uv" / "tools"
    else:
        return {"toolDir": None, "toolDirSource": "unresolved"}
    return {
        "toolDir": str(conventional),
        "toolDirSource": "convention",
    }


def _prefix_within(prefix: str, tool_dir: Path) -> bool:
    try:
        resolved_prefix = Path(prefix).resolve()
        resolved_root = Path(tool_dir).expanduser().resolve()
    except OSError:
        return False
    return resolved_prefix == resolved_root or resolved_root in resolved_prefix.parents


def uv_tool_dir_guard(
    environ: Mapping[str, str] | None = None,
    runner: Callable[..., Any] | None = None,
    *,
    uv: str = "uv",
) -> Json:
    """Allow ``uv tool install`` only when this process lives where uv writes."""

    resolution = resolve_uv_tool_dir(environ, runner, uv=uv)
    tool_dir = resolution["toolDir"]
    prefix = str(Path(sys.prefix).resolve())
    allowed = tool_dir is not None and _prefix_within(prefix, Path(tool_dir))
    return {
        "allowed": allowed,
        "toolDir": str(tool_dir) if tool_dir is not None else None,
        "toolDirSource": resolution["toolDirSource"],
        "sysPrefix": prefix,
    }


APPLY_LOG_FILENAME = "autoupdate-apply.log"


def spawn_pending_restart(state_dir: Path) -> int:
    """Launch the installed CLI to apply a scheduler restart outside its parent session."""
    from mobe.kernel import harden_private_path, spawn_detached_daemon

    environment = dict(os.environ)
    clear_update_environment(environment)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_path = state_dir / APPLY_LOG_FILENAME
    with log_path.open("a", encoding="utf-8") as stream:
        harden_private_path(log_path, mode=0o600)
        process = spawn_detached_daemon(
            [sys.executable, "-P", "-m", "mobe.cli", "daemon", "upgrade", "apply", "--json"],
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.STDOUT,
            env=environment,
        )
    return process.pid
