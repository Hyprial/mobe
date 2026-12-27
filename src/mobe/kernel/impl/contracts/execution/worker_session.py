# Decision record (kernel/impl/contracts/execution/worker_session)
# - 2026-12-24 (#2726): Windows reports made-up mode bits (0666) and uid 0, so
#   the 0600 test refused every session file there. Windows now uses
#   read_private_file: it opens the file, confirms the open handle is the
#   inspected entry, and then checks owner and access list. The open handle
#   does not share delete access, so the entry cannot be replaced between that
#   check and the read. POSIX keeps its own owner and mode test.
"""Read a worker carrier claim without establishing daemon identity."""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import stat
from typing import TypeVar

from mobe.kernel.impl.manysys.fs.account import posix_metadata_enforced
from mobe.kernel.impl.manysys.fs.private_access import PrivateAccessUnsupported, read_private_file


_Binding = TypeVar("_Binding")


def _posix_session_ref(path: Path) -> str:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    if not no_follow and path.is_symlink():
        raise ValueError("path must not be a symlink")
    descriptor = os.open(path, os.O_RDONLY | no_follow)
    with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("path is not a regular file")
        effective_uid = getattr(os, "geteuid", lambda: metadata.st_uid)()
        if metadata.st_uid != effective_uid or metadata.st_mode & 0o077:
            raise ValueError("file must be owned by this user and mode 0600")
        if metadata.st_size > 4096:
            raise ValueError("file is too large")
        return stream.read(4097).strip()


def _file_session_ref(raw_path: str, unverified: Callable[[str], Exception]) -> str:
    """Read one carrier-owned session ref without following unsafe files."""

    path = Path(raw_path)
    try:
        if not path.is_absolute():
            raise ValueError("path must be absolute")
        if posix_metadata_enforced():
            session_ref = _posix_session_ref(path)
        else:
            session_ref = read_private_file(path, max_bytes=4096)[0].decode("utf-8").strip()
        if not session_ref or any(character.isspace() for character in session_ref):
            raise ValueError("file must contain one non-empty session ref")
        return session_ref
    except (OSError, UnicodeError, ValueError, PrivateAccessUnsupported) as error:
        raise unverified(
            f"interactive agent session binding is unreadable or unsafe: {error}",
        ) from error


def read_worker_session_claim(
    bind: Callable[[str, str], _Binding],
    unverified: Callable[[str], Exception],
) -> _Binding | None:
    """Read one carrier claim and construct the caller’s binding or error."""

    actor = os.environ.get("MOBE_WORKER_ACTOR")
    session_ref = os.environ.get("MOBE_WORKER_SESSION_REF")
    session_ref_file = os.environ.get("MOBE_WORKER_SESSION_REF_FILE")
    if session_ref and session_ref_file:
        raise unverified(
            "agent session has conflicting direct and file-backed bindings",
        )
    if session_ref_file:
        session_ref = _file_session_ref(session_ref_file, unverified)
    if actor and session_ref:
        return bind(actor, session_ref)
    marker = os.environ.get("MOBE_MANAGED_WORKER") or os.environ.get(
        "MOBE_AGENT_SESSION"
    )
    if actor or session_ref or session_ref_file or marker:
        missing = [
            name
            for name, value in (
                ("MOBE_WORKER_ACTOR", actor),
                ("MOBE_WORKER_SESSION_REF or MOBE_WORKER_SESSION_REF_FILE", session_ref),
            )
            if not value
        ]
        raise unverified(
            "agent session context without its complete binding "
            f"(missing {', '.join(missing)}); refusing to write under the "
            "human identity -- the carrier must inject the full binding",
        )
    return None
