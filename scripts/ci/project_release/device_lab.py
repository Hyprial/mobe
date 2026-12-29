"""Discover only this run's provisioned test homes, never a developer login.

The long session key belongs in the manifest. A provider creates real, private
short directories for daemon sockets and owns their lifecycle. Neither arbitrary
paths nor symlinks from the manifest may select a home.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat

from .catalog import unique

TWO_GROUPS = frozenset({"F26.04", "F27.02"})


def private(path: Path, kind: int) -> os.stat_result:
    info = path.lstat()
    if (
        stat.S_IFMT(info.st_mode) != kind
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("unsafe device fixture")
    return info


def manifest(folder: Path) -> dict:
    path = folder / "scope.json"
    info = private(path, stat.S_IFREG)
    if info.st_nlink != 1 or info.st_size > 16384:
        raise ValueError("invalid device scope")
    data = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("invalid device scope")
    return data


def locate(work: Path, pair: dict, code: str) -> Path:
    role, session = pair["role"], pair["session"]
    if role not in ("A", "B") or not re.fullmatch("[a-f0-9]{64}", session):
        raise ValueError("invalid device request")
    folder = work
    for part in ("device-lab", session, role):
        folder /= part
        private(folder, stat.S_IFDIR)
    scope = manifest(folder)
    if scope["session"] != session or scope["role"] != role:
        raise ValueError("different device session")
    ident = scope["labId"]
    if not re.fullmatch("[a-f0-9]{24}", ident):
        raise ValueError("invalid device directory id")
    org, groups = scope["org"], scope["groups"]
    two_groups = code in TWO_GROUPS
    if (
        not isinstance(org, str)
        or not org.strip()
        or not isinstance(groups, list)
        or any(not isinstance(g, str) or not g.strip() for g in groups)
        or len(set(groups)) != len(groups)
        or (two_groups and len(groups) != 2)
    ):
        raise ValueError("invalid test organization or groups")
    root = Path("/tmp").resolve(strict=True) / f"mobe-lab-{ident}"
    private(root, stat.S_IFDIR)
    actors = {child.name for child in root.iterdir()}
    if actors != {"member"} and not (role == "A" and actors == {"member", "sender"}):
        raise ValueError("unexpected test actors")
    if two_groups and role == "A" and "sender" not in actors:
        raise ValueError("missing test sender")
    for actor in actors:
        base = root / actor
        private(base, stat.S_IFDIR)
        if manifest(base) != {"session": session, "role": role, "actor": actor}:
            raise ValueError("different device actor")
        private(base / "home", stat.S_IFDIR)
        private(base / "state", stat.S_IFDIR)
        endpoint = base / "state/daemon.sock"
        if len(os.fsencode(endpoint)) >= 104:
            raise ValueError("device socket path too long")
        private(endpoint, stat.S_IFSOCK)
    return root
