"""Where Codex keeps its rollouts: ``$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl``.

The layout is not our contract: each locator fails loudly (never guesses) so a
version that changes it surfaces as an error instead of a silent context loss.
The date path is preserved verbatim on the target so the app-server's rollout
scan finds the thread unchanged.
"""

from __future__ import annotations

from pathlib import Path

from mobe.core.runtime.ports.interface import (
    ConversationPlaces,
    SessionFileAmbiguous,
    SessionFileError,
    SessionFileNotFound,
    scan_session_files,
)


def codex_rollout_file(codex_home: Path, thread_id: str) -> Path:
    """Locate a codex rollout by thread id under ``sessions/``."""

    return codex_rollout_file_in_session_root(
        Path(codex_home) / "sessions", thread_id
    )


def codex_rollout_file_in_session_root(
    session_root: Path, thread_id: str
) -> Path:
    """Locate a Codex rollout from P22's already-resolved session root."""

    sessions = Path(session_root)
    matches = scan_session_files(sessions, lambda name: name.endswith(f"{thread_id}.jsonl"), depth=None)
    if not matches:
        raise SessionFileNotFound(
            f"no codex rollout for thread {thread_id} under {sessions}"
        )
    if len(matches) > 1:
        raise SessionFileAmbiguous(
            f"codex thread {thread_id} matches multiple rollouts: "
            + ", ".join(str(match) for match in matches)
        )
    return matches[0]


def codex_rollout_target(codex_home: Path, source: Path) -> Path:
    """The target path preserving the rollout's ``sessions/``-relative path.

    The date hierarchy (``YYYY/MM/DD``) is part of how the app-server scans
    rollouts, so the target keeps the source's relative layout verbatim.
    """

    return codex_rollout_target_in_session_root(
        Path(codex_home) / "sessions", source
    )


def codex_rollout_target_in_session_root(
    session_root: Path, source: Path
) -> Path:
    """Preserve the date hierarchy under P22's resolved session root."""

    sessions = Path(session_root)
    try:
        relative = Path(source).relative_to(sessions)
    except ValueError as error:
        raise SessionFileError(
            f"codex rollout {source} is not under {sessions}"
        ) from error
    return sessions / relative


def locate(cwd: str, session_ref: str, places: ConversationPlaces) -> Path:
    if places.session_root is not None:
        return codex_rollout_file_in_session_root(places.session_root, session_ref)
    return codex_rollout_file(places.member_folder or places.home / ".codex", session_ref)
