"""Where Pi keeps its transcripts: ``sessions/--<encoded-cwd>--/<time>_<id>.jsonl``.

The layout is not our contract: each locator fails loudly (never guesses) so a
version that changes it surfaces as an error instead of a silent context loss.

- ``--session-id <id>`` only searches the CURRENT cwd's encoded session dir
  (``findLocalSessionByExactId`` → ``SessionManager.list(cwd, sessionDir)`` in
  pi's ``dist/main.js``; a miss warns and creates a fresh session with that id).
  The file MUST land under the target cwd's encoded dir or the resume silently
  cold-starts.
- A cwd is encoded as ``--`` + path with the leading separator stripped and
  every remaining `/`, `\\\\`, `:` mapped to '-' + ``--`` (pi's
  getDefaultSessionDirPath; matches the observed ``--private-tmp-…--``
  directories).
- The rewritten header cwd is written VERBATIM: the path lives on the target,
  resolving it here would bake the source's symlink mappings (macOS /tmp) in.
- The rewrite reads the whole transcript before it opens the target, which may
  be the same file, and a failed read leaves the target as it was.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from mobe.core.runtime.ports.interface import (
    ConversationPlaces,
    SessionFileAmbiguous,
    SessionFileError,
    SessionFileNotFound,
    scan_session_files,
)

from ..session import pi_session_id

_PI_UNSAFE = re.compile(r"[/\\:]")

_HEADER_SCAN_BYTES = 1024 * 1024


def _real_cwd(cwd: str) -> str:
    """Resolve the way the harnesses do before encoding a project dir.

    Both pi (``resolvePath``) and claude encode the REAL path: macOS maps
    ``/tmp`` to ``/private/tmp``, and a logical path encodes to a directory
    neither harness ever looks in (caught by the docker verification: the
    locator searched ``--tmp-…--`` while pi wrote ``--private-tmp-…--``).
    """

    return str(Path(cwd).expanduser().resolve())


def pi_session_dir_name(cwd: str) -> str:
    """pi's per-project session directory name (``--<encoded-cwd>--``)."""

    return encoded_dir_name(_real_cwd(cwd))


def encoded_dir_name(real_cwd: str) -> str:
    return f"--{_PI_UNSAFE.sub('-', real_cwd.lstrip('/\\'))}--"


def _header(line: bytes, path: Path) -> dict:
    try:
        header = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SessionFileError(
            f"pi session file {path} has no readable header: {error}"
        ) from error
    if not isinstance(header, dict) or header.get("type") != "session":
        raise SessionFileError(f"pi session file {path} lacks a session header")
    return header


def session_header(path: Path) -> dict:
    """A pi transcript's header line (bounded read)."""

    try:
        with Path(path).open("rb") as stream:
            line = stream.readline(_HEADER_SCAN_BYTES)
    except OSError as error:
        raise SessionFileError(f"cannot read pi session file {path}: {error}") from error
    return _header(line, path)


def pi_session_file(agent_dir: Path, cwd: str, session_ref: str) -> Path:
    """Locate a pi session transcript under the cwd's encoded session dir.

    The stored ref is OUR key; pi only ever sees the sanitized form
    (:func:`pi_session_id`), and the file name embeds that sanitized id.
    The header id is verified — a file whose name matches but whose header
    disagrees is corrupt, and resuming it would cold-start anyway.
    """

    session_dir = Path(agent_dir) / "sessions" / pi_session_dir_name(cwd)
    return pi_session_file_in_dir(session_dir, session_ref)


def pi_session_file_in_dir(session_dir: Path, session_ref: str) -> Path:
    sanitized = pi_session_id(session_ref)
    matches = scan_session_files(session_dir, lambda name: name.endswith(f"_{sanitized}.jsonl"), depth=0)
    if not matches:
        raise SessionFileNotFound(
            f"no pi session file for {session_ref!r} (pi id {sanitized!r}) "
            f"under {session_dir}"
        )
    if len(matches) > 1:
        raise SessionFileAmbiguous(
            f"pi session {sanitized!r} matches multiple files: "
            + ", ".join(str(match) for match in matches)
        )
    path = matches[0]
    header_id = session_header(path).get("id")
    header_id = header_id if isinstance(header_id, str) and header_id else None
    if header_id != sanitized:
        raise SessionFileError(
            f"pi session file {path} header id {header_id!r} does not match "
            f"the expected id {sanitized!r}"
        )
    return path


def pi_session_target(agent_dir: Path, cwd: str, filename: str) -> Path:
    """Where the transcript belongs on the target for one (new) cwd."""

    return Path(agent_dir) / "sessions" / pi_session_dir_name(cwd) / filename


def rewrite_pi_session_cwd(source: Path, target_cwd: str, dest: Path) -> Path:
    """Copy a pi transcript to ``dest`` with the header cwd repointed.

    pi's ``assertSessionCwdExists`` refuses to resume a session whose HEADER
    cwd does not exist on the machine — on a transfer target the source path
    is by definition absent (caught by the docker pseudo-machine
    verification: pi 0.84.2 exits "Stored session working directory does not
    exist").  The cwd lives only in the header line, so the rewrite is one
    JSON field on line one; every other byte is copied verbatim.  The SOURCE
    file is never touched — a rollback resumes it as-is.
    """

    with Path(source).open("rb") as stream:
        header_line = stream.readline(_HEADER_SCAN_BYTES)
        rest = stream.read()
    header = _header(header_line, source)
    if isinstance(header.get("cwd"), str) and header["cwd"]:
        header["cwd"] = target_cwd
    with Path(dest).open("wb") as stream:
        stream.write(
            json.dumps(header, separators=(",", ":")).encode("utf-8") + b"\n"
        )
        stream.write(rest)
    return Path(dest)


def locate(cwd: str, session_ref: str, places: ConversationPlaces) -> Path:
    if places.session_root is not None:
        return pi_session_file_in_dir(places.session_root, session_ref)
    if places.agent_dir is None and places.member_folder is not None:
        return pi_session_file_in_dir(places.member_folder / "sessions", session_ref)
    return pi_session_file(places.agent_dir or places.home / ".pi" / "agent", cwd, session_ref)
