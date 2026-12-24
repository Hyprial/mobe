"""Where Claude keeps its transcripts: ``projects/<encoded-cwd>/<id>.jsonl``.

The layout is not our contract: each locator fails loudly (never guesses) so a
version that changes it surfaces as an error instead of a silent context loss.

``--resume <id>`` searches globally and tolerates a cwd change (verified live
against claude 2.1.235, Q1 experiment 2026-08-21: resume from a different cwd
found the file under the original project's encoded dir and continued it; moving
the file to the new cwd's encoded dir also works).  Target placement still uses
the standard encoding.
"""

from __future__ import annotations

from pathlib import Path

from mobe.core.runtime.ports.interface import (
    ConversationPlaces,
    SessionFileAmbiguous,
    SessionFileNotFound,
    claude_project_dir_name,
    scan_session_files,
)


def claude_session_file(config_home: Path, cwd: str, session_id: str) -> Path:
    """Locate a claude session transcript, encoded dir first, then global.

    The global fallback mirrors claude's own resume behaviour (Q1): a session
    whose cwd moved since the last turn sits under the OLD encoded dir, and
    session ids are uuids, so a cross-directory match is unambiguous.
    """

    return claude_session_file_in_session_root(
        Path(config_home) / "projects", cwd, session_id
    )


def claude_session_file_in_session_root(
    projects: Path, cwd: str, session_id: str
) -> Path:
    """Locate a Claude transcript below P22's resolved session root."""

    projects = Path(projects)
    direct = projects / claude_project_dir_name(cwd) / f"{session_id}.jsonl"
    if direct.is_file():
        return direct
    matches = scan_session_files(projects, f"{session_id}.jsonl".__eq__, depth=1)
    if not matches:
        raise SessionFileNotFound(
            f"no claude session file for {session_id} under {projects}"
        )
    if len(matches) > 1:
        raise SessionFileAmbiguous(
            f"claude session {session_id} found in multiple project dirs: "
            + ", ".join(str(match) for match in matches)
        )
    return matches[0]


def claude_session_target(config_home: Path, cwd: str, session_id: str) -> Path:
    """Where the transcript belongs on the target for one (new) cwd."""

    return claude_session_target_in_session_root(
        Path(config_home) / "projects", cwd, session_id
    )


def claude_session_target_in_session_root(
    projects: Path, cwd: str, session_id: str
) -> Path:
    """Place a Claude transcript below P22's resolved session root."""

    return Path(projects) / claude_project_dir_name(cwd) / f"{session_id}.jsonl"


def locate(cwd: str, session_ref: str, places: ConversationPlaces) -> Path:
    if places.session_root is not None:
        return claude_session_file_in_session_root(places.session_root, cwd, session_ref)
    config = places.home / ".claude" if places.member_folder is None else places.member_folder / "claude"
    return claude_session_file(config, cwd, session_ref)
