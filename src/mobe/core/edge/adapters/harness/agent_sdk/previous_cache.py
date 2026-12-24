"""Keep using the SDK that a Claude Agent downloaded before an update (#2237).

0.5.6.2 started the worker without ``--cache-dir``, so uv used the cache of the
Agent's own environment. The cache that a MOBE_HOME shares since #1919 is empty
after an update. As long as it has no SDK and the Agent's own cache has one,
the worker is started with the command of 0.5.6.2. A wrong answer here costs at
most a download. This only reads directories: Agents start at the same time,
and only uv may write to its caches.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from mobe.kernel import manysys


def keep_previous_cache(command: tuple[str, ...], environment: Mapping[str, str], version: str) -> tuple[str, ...]:
    """Drop ``--cache-dir`` from *command* if only the Agent's own cache has the SDK *version*."""

    if "--cache-dir" not in command:
        return command
    at = command.index("--cache-dir")
    try:
        own = _own_cache(environment)
        if own is None or _has_sdk(Path(command[at + 1]), version) or not _has_sdk(own, version):
            return command
    except OSError:
        return command
    return (*command[:at], *command[at + 2 :])


def _own_cache(environment: Mapping[str, str]) -> Path | None:
    """The cache that uv 0.13.8 takes from *environment* without the option, None if unknown.

    ``~/Library/Caches/uv`` is an old macOS place that uv still prefers if it exists.
    A worker gets no ``LOCALAPPDATA`` on Windows; uv then asks the system for the
    folder of the user, which is the one in the environment of this process.
    """

    if (explicit := environment.get("UV_CACHE_DIR")) is not None:
        return Path(explicit) if explicit else None
    if not manysys.file_modes_are_significant():
        local = environment.get("LOCALAPPDATA") or os.environ.get("LOCALAPPDATA")
        return Path(local, "uv", "cache") if local else None
    if not (home := environment.get("HOME")):
        return None
    if (native := Path(home, "Library", "Caches", "uv")).exists():
        return native
    xdg = environment.get("XDG_CACHE_HOME", "")
    return Path(xdg if os.path.isabs(xdg) else os.path.join(home, ".cache"), "uv")


def _has_sdk(cache: Path, version: str) -> bool:
    """Whether uv has unpacked the SDK; an unfinished one lies outside ``archive-v*``."""

    try:
        return any(
            (package / f"claude_agent_sdk-{version}.dist-info" / "RECORD").is_file()
            for bucket in cache.iterdir()
            if bucket.name.startswith("archive-v")
            for package in bucket.iterdir()
        )
    except FileNotFoundError:
        return False
