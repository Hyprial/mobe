# Decision record (manysys/process/ports, W1-MANYSYS & W2B-1 2026-11-21):
# - Migrated from kernel/impl/platform/ports.py into manysys/process.
# - Extended in W2B-1 with executable_filename, open_descriptor_count,
#   and posix_runtime_bus_dir so caller modules do not carry
#   platform branches or POSIX path literals outside manysys.
# - hc holders outlive the core and keep their own pipes, so a missing core pipe
#   alone does not prove that no member runs (2026-12-24). The search follows
#   hc 0.1.22 runtime.rs holder_prefix/attach_all, including the older names. It
#   raises when the pipe directory cannot be read; an empty listing counts as
#   unreadable, because Python turns ERROR_FILE_NOT_FOUND into an empty list.
"""Public capability ports for platform-owned process, path and I/O behavior."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path, PureWindowsPath
import platform
import re
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING

from mobe.kernel.impl.manysys.fs.account import current_uid

if TYPE_CHECKING:
    from mobe.kernel.impl.manysys.process.owned_process import OwnedProcessGroup


def create_owned_process_group(*, label: str) -> OwnedProcessGroup:
    """Construct the native ownership handle without changing its label."""
    from mobe.kernel.impl.manysys.process.owned_process import OwnedProcessGroup

    if sys.platform == "win32":
        from mobe.kernel.impl.manysys.process.windows_owned_process import (
            WindowsOwnedProcessGroup,
        )

        return WindowsOwnedProcessGroup(label=label)
    return OwnedProcessGroup(label=label)


def is_windows_owned_process_group(process_group: object) -> bool:
    """Keep native class identity checks at their implementation owner."""
    if sys.platform != "win32":
        return False
    from mobe.kernel.impl.manysys.process.windows_owned_process import (
        WindowsOwnedProcessGroup,
    )

    return isinstance(process_group, WindowsOwnedProcessGroup)


def loopback_inbound_supported() -> bool:
    """Whether managed forwarding uses the Windows loopback TCP transport."""
    return sys.platform == "win32"


def user_service_manager() -> str | None:
    """Identify the native per-user service manager supported on this platform."""
    return {"linux": "systemd", "darwin": "launchd"}.get(sys.platform)


def system_config_directories(environ: Mapping[str, str]) -> tuple[Path, ...]:
    """Where a machine-wide program configuration is looked up on this platform."""
    if sys.platform == "win32":
        return (Path(environ["PROGRAMDATA"]),) if environ.get("PROGRAMDATA") else ()
    shared = environ.get("XDG_CONFIG_DIRS") or "/etc/xdg"
    return (*(Path(item) for item in shared.split(os.pathsep) if item), Path("/etc"))


def file_modes_are_significant() -> bool:
    """Whether a checkout preserves the executable mode bit as tracked content."""
    return sys.platform != "win32"


def native_app_uses_applications_folder() -> bool:
    """Whether the native mobe app installs into an Applications folder on this platform (macOS)."""
    return sys.platform == "darwin"


def terminal_agents_supported() -> bool:
    """Whether an Agent can run in a terminal here; Windows has no working terminal host yet (#2772)."""
    return sys.platform != "win32"


def executable_filename(stem: str) -> str:
    """Return ``stem`` with ``.exe`` on Windows and unchanged elsewhere."""
    return f"{stem}.exe" if sys.platform == "win32" else stem


def open_descriptor_count() -> int | None:
    """Return open file descriptor count where ``/dev/fd`` is available, else ``None``."""
    if sys.platform == "win32" or os.name == "nt":
        return None
    try:
        return len(os.listdir("/dev/fd")) - 1
    except OSError:
        return None


def posix_runtime_bus_dir(uid: int | None = None) -> Path | None:
    """Return ``/run/user/<uid>`` on POSIX hosts, or ``None`` on Windows."""
    if sys.platform == "win32" or os.name == "nt":
        return None
    resolved_uid = current_uid() if uid is None else uid
    return Path(f"/run/user/{resolved_uid}")


def managed_launcher_names(name: str) -> tuple[str, str]:
    """npm-bin launcher candidates in this platform's preference order."""
    if sys.platform == "win32":
        return (f"{name}.cmd", name)
    return (name, f"{name}.cmd")


_MANAGED_PI_LAUNCHERS = ("pi", "pi.cmd", "pi.ps1")
_MANAGED_PI_MARKER = {"kind": "pi-managed-install", "schemaVersion": 1, "layout": "releases-v1"}


def _npm_manifest_matches(root: Path, package_name: str) -> bool:
    path = root / "package.json"
    if not path.is_file():
        return False
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return False
    return isinstance(manifest, dict) and manifest.get("name") == package_name


def _managed_text(path: Path) -> str:
    """Read one small managed-install file; Windows PowerShell may add a BOM."""
    with path.open("rb") as handle:
        return handle.read(64 * 1024).decode("utf-8-sig").strip()


def _find_managed_package_root(resolved: Path, package_name: str) -> Path | None:
    """Resolve the release that the launcher of the official Pi installer runs.

    The launcher is ``<agent>/bin/pi`` and the package is in
    ``<agent>/install/releases/<current-version>/node_modules``. The checks are
    those of the installer and its launcher. ``None`` means that this is not
    such an install; ``ValueError`` says why such an install is not usable. No
    other release is tried, because the launcher would not run it either.
    """
    install = resolved.parent.parent / "install"
    marker_path = install / "managed-install.json"
    if resolved.parent.name != "bin" or resolved.name not in _MANAGED_PI_LAUNCHERS:
        return None
    if not marker_path.is_file():
        return None
    try:
        marker = json.loads(_managed_text(marker_path))
    except (OSError, ValueError) as error:
        raise ValueError("the managed install marker managed-install.json is not readable") from error
    if not isinstance(marker, dict) or any(marker.get(key) != value for key, value in _MANAGED_PI_MARKER.items()):
        raise ValueError("the managed install marker managed-install.json describes an unknown layout")
    try:
        version = _managed_text(install / "current-version")
    except (OSError, ValueError) as error:
        raise ValueError("the managed install file current-version is missing or not readable") from error
    if version in {".", ".."} or re.fullmatch(r"[0-9A-Za-z._+-]+", version) is None:
        raise ValueError("the managed install file current-version does not hold a valid version")
    releases = install / "releases"
    root = releases / version / "node_modules" / package_name
    if not root.is_dir():
        raise ValueError(f"the managed release {version} does not contain {package_name}")
    root = root.resolve(strict=True)
    if not root.is_relative_to(releases.resolve(strict=True) / version):
        raise ValueError(f"the managed release {version} leads outside its own directory")
    if not _npm_manifest_matches(root, package_name):
        raise ValueError(f"the package in the managed release {version} is not {package_name}")
    return root


def find_npm_package_root(executable: Path, package_name: str) -> Path | None:
    """Resolve an exact npm launcher path without consulting PATH or npm config.

    A package can enclose the resolved entry point or sit beside a shim under
    node_modules. In the second layout the shim must name the package in its
    first 64 KiB. Both layouts require a matching package.json name. The third
    layout is the managed install of the official Pi installer; a broken one
    raises ValueError with the reason.
    """
    resolved = executable.resolve(strict=True)
    for parent in (resolved, *resolved.parents):
        if _npm_manifest_matches(parent, package_name):
            return parent
    sibling = resolved.parent / "node_modules" / package_name
    if not sibling.is_dir():
        return _find_managed_package_root(resolved, package_name)
    try:
        with resolved.open("rb") as handle:
            head = handle.read(64 * 1024).decode("utf-8", errors="replace")
    except OSError:
        return None
    target = r"node_modules[\\/]" + r"[\\/]".join(map(re.escape, package_name.split("/"))) + r"[\\/]"
    if not re.search(target, head):
        return None
    root = sibling.resolve(strict=True)
    return root if _npm_manifest_matches(root, package_name) else None


def node_of_managed_package(package_root: Path) -> str | None:
    """The Node.js that the official Pi installer brought for this package.

    The installer keeps it out of PATH on POSIX, and its launcher prefers it to
    any other Node.js. ``None`` when the package is not in a managed install, or
    when the installer used the Node.js of the machine. The user directories of
    this process are read, because an Agent gets a HOME of its own.
    """
    if len(package_root.parents) < 6 or not (package_root.parents[5] / "install" / "managed-install.json").is_file():
        return None
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        node = Path(local) / "pi-node" / "current" / "node.exe" if local else None
    else:
        data = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
        node = Path(data) / "pi-node" / "current" / "bin" / "node"
    return str(node) if node is not None and os.access(node, os.X_OK) else None


def isolated_launch_search_path() -> tuple[str, ...]:
    """The fixed isolated-launch search path; empty where POSIX dirs do not exist."""
    if sys.platform == "win32":
        return ()
    return ("/usr/bin", "/bin", "/usr/sbin", "/sbin")


def native_profile_environment(
    home: Path, source: Mapping[str, str]
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Native user-profile environment and search paths below a managed home."""
    if sys.platform != "win32":
        return {}, ()
    profile = PureWindowsPath(str(home))
    app_data = profile / "AppData"
    environment = {
        "USERPROFILE": str(profile),
        "APPDATA": str(app_data / "Roaming"),
        "LOCALAPPDATA": str(app_data / "Local"),
    }
    path_parts: list[str] = []
    system_root = source.get("SYSTEMROOT") or source.get("WINDIR")
    if system_root:
        root = PureWindowsPath(system_root)
        path_parts.extend([str(root), str(root / "System32")])
    for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"):
        value = source.get(key)
        if value:
            environment[key] = value
    return environment, tuple(path_parts)


def _require_windows() -> None:
    if sys.platform != "win32" and os.name != "nt":
        raise OSError("Windows named pipes are unavailable on this platform")


def windows_process_identity(pid: int) -> str:
    """Read the native birth identity at its platform owner."""
    _require_windows()
    from mobe.kernel.impl.manysys.process.windows_process import process_identity

    return process_identity(pid)


def host_hc_release_target(
    system: str | None = None,
    machine: str | None = None,
) -> str | None:
    """Map an operating system and machine name to a pinned hc target."""
    system_name = (sys.platform if system is None else system).lower()
    machine_name = (platform.machine() if machine is None else machine).lower()
    if system_name in {"darwin", "macos", "mac"}:
        prefix = "macos"
    elif system_name.startswith("linux"):
        prefix = "linux"
    elif system_name in {"win32", "windows", "nt"}:
        prefix = "windows"
    else:
        return None
    if machine_name in {"arm64", "aarch64"}:
        architecture = "aarch64"
    elif machine_name in {"x86_64", "amd64", "x64"}:
        architecture = "x86_64"
    else:
        return None
    if prefix == "windows" and architecture != "x86_64":
        return None
    return f"{prefix}-{architecture}"


def unregister_macos_app_bundle(app_path: Path) -> bool:
    """Unregister an application bundle before removing its files."""
    if sys.platform != "darwin":
        return True
    executable = (
        "/System/Library/Frameworks/CoreServices.framework/Versions/A/"
        "Frameworks/LaunchServices.framework/Versions/A/Support/lsregister"
    )
    try:
        completed = subprocess.run(
            [executable, "-u", os.fspath(app_path)],
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def posix_runtime_dir_environment(source: Mapping[str, str]) -> dict[str, str]:
    """Return the Linux runtime directory setting required by a private hc core."""
    if not sys.platform.startswith("linux"):
        return {}
    runtime_dir = source.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        return {"XDG_RUNTIME_DIR": runtime_dir}
    bus_dir = posix_runtime_bus_dir()
    if bus_dir is not None and bus_dir.is_dir():
        return {"XDG_RUNTIME_DIR": str(bus_dir)}
    return {}


def hc_core_local_endpoint(core_root: Path, session_name: str) -> Path:
    """Return the private hc core local IPC endpoint for ``core_root`` and ``session_name``."""
    if sys.platform == "win32":
        return Path(f"\\\\.\\pipe\\hc-{session_name}.sock")
    return core_root / "hc.sock"


def hc_holder_pipe_present(core_pipe: Path) -> bool:
    """Whether a holder of the hc session at ``core_pipe`` still has its Windows pipe."""
    directory, _, leaf = str(core_pipe).rpartition("\\")
    if directory.lower() != "\\\\.\\pipe" or not leaf.lower().endswith(".sock"):
        raise ValueError("not a private hc core pipe")
    names = os.listdir(directory + "\\")
    if not names:
        raise OSError("the Windows named pipe directory could not be read")
    holder = leaf.lower().removesuffix(".sock") + ".holder."
    return any(
        name.startswith(holder) and name.endswith(".sock")
        for name in map(str.lower, names)
    )


def cleanup_private_hc_runtime_dirs(
    hc_session: str,
    runtime_dir: Path | None = None,
) -> tuple[Path, ...]:
    """Remove this session's direct hc runtime directories and report failures."""
    if not sys.platform.startswith("linux"):
        return ()
    root = runtime_dir
    if root is None:
        source = os.environ.get("XDG_RUNTIME_DIR")
        root = Path(source) if source else posix_runtime_bus_dir()
    if root is None or not root.is_dir():
        return ()
    failures: list[Path] = []
    try:
        candidates = tuple(root.iterdir())
    except OSError:
        return ()
    for candidate in candidates:
        if not candidate.is_dir() or not (
            candidate.name.startswith("hc-serve-") or candidate.name.startswith("hc-hold-")
        ):
            continue
        try:
            environment = (candidate / "env").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not any(
            line == f"HC_SESSION={hc_session}"
            for line in (part.strip() for part in environment.splitlines())
        ):
            continue
        try:
            shutil.rmtree(candidate)
        except OSError:
            failures.append(candidate)
    return tuple(failures)
