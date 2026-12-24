# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - SessionFileError hierarchy and claude_project_dir_name moved from
#   core/engine/transfer/archive/session_files into core/runtime/ports/harness
#   so harness adapters consume them via the runtime.ports public face without
#   importing core/engine.
"""Session-file error hierarchy and Claude project directory encoding."""

from __future__ import annotations

import re
from pathlib import Path

__all__ = [
    "SessionFileAmbiguous",
    "SessionFileError",
    "SessionFileNotFound",
    "SessionFileOutsideCwd",
    "claude_project_dir_name",
    "is_user_named_session",
    "mark_user_named_session",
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


def claude_project_dir_name(cwd: str) -> str:
    """The ``projects/`` subdirectory claude uses for one working directory."""

    real_cwd = str(Path(cwd).expanduser().resolve())
    return _CLAUDE_NON_ALNUM.sub("-", real_cwd)
