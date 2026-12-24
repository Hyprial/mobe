# Decision record (file header; no inline comments by repository rule):
# - #2673: the source home is deleted after a move, so ``model-launch`` travels
#   with it.  The check runs before the stop (also for a dry run) and again
#   around the export; a name that vanishes meanwhile was a temporary file.
# - Login files stay behind: two machines using one login sign each other out.
#   A name that starts with one of ``LOGIN_FILES`` (with or without a leading
#   dot) is a backup or temporary copy.  Conversation folders hold no logins,
#   so a saved tool result with such a name travels.
# - Links the programs make themselves stay behind: Codex links its executable
#   under ``tmp/arg0*``, plugin downloads may hold links, and Claude points
#   ``debug/latest`` at its newest log.  Any other link refuses the move.
# - A folder is named after member, harness, model and ``bindingRef``.  The
#   reference is new on the target, so the source sends harness and model of
#   every folder whose name they reproduce; others keep their old name.
# - Files are compared with the manifest at their final place; only then is
#   Pi's header repointed, and that write is read back.
"""Carry every model launch folder of an agent home to the target."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import replace
from pathlib import Path

from mobe.core.engine.teleport.errors import TeleportError
from mobe.core.engine.transfer.archive.bundle import (
    EXCLUDED_DIR_NAMES,
    EXCLUDED_FILE_NAMES,
    BundlePathError,
    _is_platform_binary,
    _safe_relative,
    sha256_file,
)
from mobe.core.runtime.ports.interface import binding_directory, claude_project_dir_name
from mobe.identity import NATIVE_CREDENTIAL_FILES
from mobe.kernel import path_is_reparse, write_private_file_atomic

LOGIN_FILES = frozenset().union(*NATIVE_CREDENTIAL_FILES.values())
_CONVERSATIONS = ("claude/projects/", "sessions/", "archived_sessions/")
_PROGRAM_LINKS = ("tmp/arg0/", "tmp/arg0-linux/", "tmp/arg0-macos/", ".tmp/", "plugins/",
                  "claude/plugins/", "claude/debug/latest/")
_DROPPED = (EXCLUDED_DIR_NAMES | EXCLUDED_FILE_NAMES) - {".DS_Store"}
_MODEL_SETTINGS = {
    "claude": ("claude/settings.json", lambda value: value["model"]),
    "codex": ("models.json", lambda value: value["models"][0]["slug"]),
    "pi": ("agent/settings.json", lambda value: value["defaultModel"]),
}


def _is_login(name):
    return any(name.startswith((login, f".{login}")) for login in LOGIN_FILES)


def _stays(path, inner):
    info = path.lstat()
    linked = stat.S_ISLNK(info.st_mode) or path_is_reparse(info)
    if not stat.S_ISDIR(info.st_mode) or linked:
        login = _is_login(path.name) and not inner.startswith(_CONVERSATIONS)
        if login or (linked and inner.startswith(_PROGRAM_LINKS)):
            return True
        if stat.S_ISSOCK(info.st_mode) or stat.S_ISFIFO(info.st_mode):
            return False
        if linked or not stat.S_ISREG(info.st_mode):
            raise BundlePathError("not a regular file")
        path.open("rb").close()
    if inner.startswith(_CONVERSATIONS) and (path.name in _DROPPED or _is_platform_binary(path)):
        raise BundlePathError("the bundle would drop it")
    return False


def check_launches(home):
    """The paths of ``model-launch`` that stay behind; refuse what cannot travel."""

    root = Path(home) / "model-launch"
    stays, blocked = set(), {root} if root.is_symlink() else set()
    for current, folders, files in os.walk(root, onerror=lambda error: blocked.add(Path(error.filename))):
        for path in (Path(current, name) for name in (*folders, *files)):
            try:
                relative = _safe_relative(path.relative_to(home).as_posix())
                if _stays(path, "/".join((*path.relative_to(root).parts[1:], ""))):
                    stays.add(relative)
            except (OSError, BundlePathError):
                blocked.add(path)
    names = sorted(str(path) for path in blocked if os.path.lexists(path))
    if names:
        more = f" and {len(names) - 5} more" if len(names) > 5 else ""
        raise TeleportError("TELEPORT_RUNTIME_UNSUPPORTED", (
            f"these files of the agent cannot move: {', '.join(names[:5])}{more}. They are links, cannot be read, "
            "or are not conversation files. Copy them elsewhere, remove them and try again"))
    return stays


def launch_models(spec, home):
    """Harness and model of every launch folder whose name they reproduce."""

    models = {binding_directory(spec, home).name: [spec.harness, spec.model]}
    for folder in (home / "model-launch").glob("*"):
        for harness, (settings, read) in _MODEL_SETTINGS.items():
            try:
                model = read(json.loads((folder / settings).read_bytes()))
                if binding_directory(replace(spec, harness=harness, model=model), home) == folder:
                    models[folder.name] = [harness, model]
            except (OSError, ValueError, LookupError, TypeError):
                continue
    return models


def _repoint(path, cwd):
    line, separator, rest = path.read_bytes().partition(b"\n")
    try:
        header = json.loads(line)
    except ValueError:
        return
    if isinstance(header, dict) and header.get("type") == "session":
        header["cwd"] = cwd
        data = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode() + separator + rest
        write_private_file_atomic(path, data, mode=stat.S_IMODE(path.stat().st_mode))
        if path.read_bytes() != data:
            raise ValueError("Pi session differs after its header was repointed")


def place_launches(spec, home, location, entries):
    """Give each known folder its name here and compare every file with the manifest."""

    expected = {home / item.path: item for item in entries if item.path.startswith("model-launch/")}
    repoint = []

    def rename(source, target):
        nonlocal expected
        if not re.fullmatch(r"[A-Za-z0-9-]+", source.name):
            raise ValueError("Invalid launch folder name")
        if source != target and source.is_dir():
            if os.path.lexists(target):
                raise FileExistsError(target)
            source.rename(target)
            expected = {target / path.relative_to(source) if path.is_relative_to(source) else path: item
                        for path, item in expected.items()}

    for name, (harness, model) in location.get("launches", {}).items():
        folder = binding_directory(replace(spec, harness=harness, model=model), home)
        rename(folder.with_name(name), folder)
        if harness == "claude":
            projects = folder / "claude/projects"
            rename(projects / location["project"], projects / claude_project_dir_name(spec.cwd))
        elif harness == "pi":
            repoint.extend((folder / "sessions").rglob("*.jsonl"))
    found = {path for path in (home / "model-launch").rglob("*") if path.is_symlink() or not path.is_dir()}
    if found != expected.keys() or any(
        path.stat().st_size != item.size or sha256_file(path) != item.sha256 for path, item in expected.items()
    ):
        raise ValueError("Landed model folders differ from the bundle manifest")
    for path in repoint:
        _repoint(path, spec.cwd)
