# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - SessionFileError hierarchy and claude_project_dir_name moved from
#   core/engine/transfer/archive/session_files into core/runtime/ports/harness
#   so harness adapters consume them via the runtime.ports public face without
#   importing core/engine.
# - ``glob`` skips a directory it cannot read, so an empty result would prove nothing.
#   ``scan_session_files`` is one pass that returns the files and raises on the first
#   directory it cannot read; a second look could succeed where the first one failed.
# - The Claude adapters and the move of an agent both follow the list of replaced
#   Claude sessions, so its reader is here (#2719).
"""Session-file error hierarchy, search places and Claude project directory encoding."""

from __future__ import annotations

import errno
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "ConversationPlaces",
    "SessionFileAmbiguous",
    "SessionFileError",
    "SessionFileNotFound",
    "SessionFileOutsideCwd",
    "claude_project_dir_name",
    "is_user_named_session",
    "mark_user_named_session",
    "replaced_session_successors",
    "scan_session_files",
]

_USER_NAMED: set[str] = set()


def mark_user_named_session(session_ref: str | None) -> None:
    """An id the user named is never replaced for the rest of this daemon process.

    The mark is never taken back: a start can return before its launch has had
    Claude's answer, and two starts can name the same id.
    """

    if session_ref is not None:
        _USER_NAMED.add(session_ref)


def is_user_named_session(session_ref: str) -> bool:
    return session_ref in _USER_NAMED

_CLAUDE_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")


class SessionFileError(RuntimeError):
    """Base class for session-file location failures (always fail-loud)."""

    reason = "unusable"


class SessionFileNotFound(SessionFileError):
    """No session file for the ref — a transfer would cold-start silently."""

    reason = "not-found"


class SessionFileAmbiguous(SessionFileError):
    """More than one candidate — never guess which file holds the context."""

    reason = "ambiguous"


class SessionFileOutsideCwd(SessionFileError):
    """The exact native session exists, but not for the requested project."""

    reason = "outside-cwd"


@dataclass(frozen=True, slots=True)
class ConversationPlaces:
    """Where one launch may keep its conversations; the first that is set wins."""

    home: Path
    session_root: Path | None = None
    agent_dir: Path | None = None
    member_folder: Path | None = None


class SessionFileBehindLink(SessionFileError):
    """Nothing was found, and a link that may lead to it could not be followed."""

    reason = "closed-link"


def scan_session_files(searched: Path, matches: Callable[[str], bool], *, depth: int | None) -> list[Path]:
    """List the matching files *depth* folders below *searched* (None: at any depth) in one pass.

    A link that leads nowhere holds nothing. One that cannot be followed for another
    reason matters only if nothing was found.
    """

    found: list[Path] = []
    closed: OSError | None = None
    pending = [(Path(searched), 0)]
    while pending:
        folder, level = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        inside = (depth is None or level < depth) and entry.is_dir(follow_symlinks=depth is not None)
                    except OSError as error:
                        if not entry.is_symlink():
                            raise
                        if error.errno not in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR):
                            closed = error
                        continue
                    if inside:
                        pending.append((Path(entry.path), level + 1))
                    elif depth in (None, level) and matches(entry.name):
                        found.append(Path(entry.path))
        except FileNotFoundError:
            continue
        except OSError as error:
            raise SessionFileError(
                f"cannot read {error.filename or folder}: {error.strerror or error}"
            ) from error
    if closed is not None and not found:
        raise SessionFileBehindLink(f"cannot read {closed.filename}: {closed.strerror or closed}") from closed
    return sorted(found)


def replaced_session_successors(record: Path, missing: str) -> list[str]:
    """Every Claude session recorded as following *missing*, oldest record first."""

    try:
        lines = record.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    pairs: list[tuple[str, str]] = []
    for line in lines:
        entry = json.loads(line)
        pair = (entry.get("missingSessionId"), entry.get("sessionId")) if isinstance(entry, dict) else ()
        if len(pair) != 2 or not all(isinstance(value, str) and value for value in pair):
            raise ValueError("damaged replaced-session record")
        pairs.append(pair)
    reached, frontier = {missing}, [missing]
    while frontier:
        current = frontier.pop()
        for before, after in pairs:
            if before == current and after not in reached:
                reached.add(after)
                frontier.append(after)
    return [after for _, after in pairs if after in reached and after != missing]


def claude_project_dir_name(cwd: str) -> str:
    """The ``projects/`` subdirectory claude uses for one working directory."""

    real_cwd = str(Path(cwd).expanduser().resolve())
    return _CLAUDE_NON_ALNUM.sub("-", real_cwd)
