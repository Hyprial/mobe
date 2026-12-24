"""Evidence and record for replacing a Claude session that no longer exists (#2542).

Claude writes no transcript before the first prompt, so ``resume`` of a session
that never had a turn fails. The adapter starts a new session only when Claude
itself answers that it has no such conversation and the launch's own
``projects`` directory reads cleanly without the transcript. The old id is made
durable in the Agent's state directory before anything new starts; the file
holds ids, a time and the working directory, never message content.

The saved id is updated by a later daemon pass, so a daemon that dies first
asks for the old id again. The record is durable before the new session
starts, so it is followed: the latest recorded successor that has a transcript
is resumed instead of opening another. A record that cannot be read is an
error, not evidence.

A member bound to a model has one ``projects`` directory for every model it has
used, and an older version may have left more under ``model-launch``. A
transcript found in one of those is a conversation that still exists.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from mobe.kernel import fsync_directory

NEW_SESSION_STATUS = "new-session"
RECORD_NAME = "replaced-claude-sessions.jsonl"


def claude_answered_missing(stderr: bytes | bytearray, session_id: str) -> bool:
    answer = f"No conversation found with session ID: {session_id}"
    return answer in bytes(stderr).decode("utf-8", errors="replace").splitlines()


def transcript_is_absent(environment: Mapping[str, str], session_id: str) -> bool:
    """Whether no directory that could hold the transcript has it; one that cannot be read refuses the start."""

    transcript = f"{session_id}.jsonl"
    home = environment.get("MOBE_AGENT_DIR")
    try:
        return transcript not in _transcript_names(environment) and (
            not home or _absent_from_older_folders(os.path.join(home, "model-launch"), transcript)
        )
    except OSError as error:
        raise ConnectionError(
            f"Claude has no conversation {session_id}, and no new one was opened because "
            f"it may still be in a folder that cannot be read: {error}"
        ) from error


def _absent_from_older_folders(older: str, transcript: str) -> bool:
    try:
        folders = os.listdir(older)
    except FileNotFoundError:
        return True
    for folder in folders:
        config = os.path.join(older, folder, "claude")
        try:
            os.stat(os.path.join(config, "projects"))
        except (FileNotFoundError, NotADirectoryError):
            continue
        if transcript in _transcript_names({"CLAUDE_CONFIG_DIR": config}):
            return False
    return True


def _transcript_names(environment: Mapping[str, str]) -> set[str]:
    config = environment.get("CLAUDE_CONFIG_DIR") or os.path.join(
        environment.get("HOME", ""), ".claude"
    )
    if not os.path.isabs(config):
        raise OSError(f"{config} is not an absolute path")
    names: set[str] = set()
    with os.scandir(os.path.join(config, "projects")) as projects:
        for entry in projects:
            if not entry.is_dir():
                if entry.is_symlink():
                    raise OSError(f"{entry.path} is a link that leads to no directory")
                names.add(entry.name)
                continue
            with os.scandir(entry.path) as transcripts:
                names.update(item.name for item in transcripts)
    return names


def replace_session(
    directory: Path, environment: Mapping[str, str], *, missing: str, cwd: str
) -> tuple[str, str]:
    """Return the launch option and session id that stand in for *missing*."""

    recorded = _recorded_successors(directory, missing)
    if recorded:
        names = _transcript_names(environment)
        for session_id in reversed(recorded):
            if f"{session_id}.jsonl" in names:
                return "resume", session_id
    replacement = str(uuid4())
    record_replaced_session(directory, missing=missing, replacement=replacement, cwd=cwd)
    return "sessionId", replacement


def _recorded_successors(directory: Path, missing: str) -> list[str]:
    """Every session recorded as following *missing*, oldest record first."""

    try:
        lines = (directory / RECORD_NAME).read_text(encoding="utf-8").splitlines()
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


def record_replaced_session(directory: Path, *, missing: str, replacement: str, cwd: str) -> None:
    """Append one entry atomically and durably, keeping every earlier one."""

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / RECORD_NAME
    earlier = path.read_bytes() if path.exists() else b""
    entry = {
        "missingSessionId": missing,
        "sessionId": replacement,
        "cwd": cwd,
        "replacedAt": datetime.now(UTC).isoformat(timespec="milliseconds"),
    }
    staged = directory / f".{RECORD_NAME}.tmp"
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(earlier + json.dumps(entry, ensure_ascii=False).encode("utf-8") + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(staged, path)
    fsync_directory(directory)
