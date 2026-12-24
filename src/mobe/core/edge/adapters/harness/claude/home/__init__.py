"""The files of Claude in an agent home, and their paths after a move.

``.claude.json`` holds the account, tool servers with their keys and the trusted
folders of one device; only the finished onboarding is carried, or a terminal would
stop at the first questions. ``settings.json`` can hold keys, agent definitions can
hold tool servers with keys, and ``backups`` are copies of ``.claude.json``.

A start refuses files copied from the agent config when they differ from the list in
``.mobe-projection.json``. Without that list it copies them again, so both stay.

A project folder is named after the working folder, with other characters than ASCII
letters and digits replaced by ``-``. Two working folders can get the same name, so
only the ``cwd`` in a transcript says which one it is. Without it the folder keeps its
name: Claude finds a conversation by its id in any project folder.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from mobe.core.runtime.ports.interface import (
    HarnessHome, MoveError, MovingCell, claude_project_dir_name, inner_folders, replaced_session_successors,
)

from . import conversations

_FOLDERS = ("harness/*/claude/claude", "model-launch/*/claude", "secrets/native/claude", "state/home/.claude")
_REPLACED = "state/replaced-claude-sessions.jsonl"
_CARRIED = ("projects", "file-history", "todos", "tasks", "plans", "paste-cache", "image-cache", "uploads", "history.jsonl",
            "agent-memory", "CLAUDE.md", "skills", "commands", "rules", "output-styles", ".mobe-launch-provisioned")


def _remade(home: Path) -> frozenset[str]:
    record = home / "secrets/native/claude/.mobe-projection.json"
    try:
        return frozenset(f"secrets/native/claude/{path}" for path in json.loads(record.read_bytes())["paths"])
    except FileNotFoundError:
        return frozenset()
    except (ValueError, KeyError, TypeError) as error:
        raise MoveError(f"Cannot read {record}: {error}") from error


def _reduced(path: Path) -> bytes | None:
    try:
        state = json.loads(path.read_bytes())
    except ValueError:
        return None
    done = isinstance(state, dict) and state.get("hasCompletedOnboarding") is True
    return b'{"hasCompletedOnboarding": true}\n' if done else None


def _working_folder(folder: Path) -> str | None:
    for path in sorted(folder.glob("*.jsonl")):
        with path.open("rb") as lines:
            for line in lines:
                try:
                    cwd = json.loads(line).get("cwd") if b'"cwd"' in line else None
                except (ValueError, AttributeError):
                    continue
                if isinstance(cwd, str) and re.sub(r"[^A-Za-z0-9]", "-", cwd) == folder.name:
                    return cwd
    return None


def _correct(cell: MovingCell) -> None:
    for root in inner_folders(cell.home, ("state/sessions/claude", *(f"{folder}/projects" for folder in _FOLDERS))):
        for folder in inner_folders(root, ("*",)):
            cwd = _working_folder(folder)
            if cwd is not None and (new := cell.new_path(cwd)) is not None:
                cwd, target = new, root / claude_project_dir_name(new)
                if target != folder:
                    if os.path.lexists(target):
                        raise MoveError(f"{target} exists already")
                    folder = folder.rename(target)
            for path in folder.glob("*.jsonl"):
                if not (found := conversations.claude_session_file_in_session_root(root, cwd or "/", path.stem)).is_file():
                    raise MoveError(f"{found} is a link that leads nowhere")


def _successors(home: Path, session_ref: str) -> list[str]:
    record = home / _REPLACED
    try:
        return replaced_session_successors(record, session_ref)
    except (OSError, ValueError) as error:
        raise MoveError(f"Cannot read {record}: {error}") from error


CLAUDE_HOME = HarnessHome(
    roots=("secrets/native/claude", "secrets/native/.claude-launch-*", "state/sessions/claude",
           _REPLACED, "state/.replaced-claude-sessions.jsonl.tmp",
           "state/home/.claude", "state/home/.claude.json*"),
    travels=("state/sessions/claude", _REPLACED,
             *(f"{folder}/{name}" for folder in _FOLDERS for name in _CARRIED)),
    remade=_remade,
    partly=tuple(f"{folder}/.claude.json" for folder in (*_FOLDERS, "harness/*/claude", "model-launch/*", "state/home")),
    reduced=_reduced,
    mark=("model-launch/*/claude/settings.json",),
    secrets=("claude/CLAUDE_CODE_OAUTH_TOKEN",),
    correct=_correct,
    talks=("state/sessions/claude", *(f"{folder}/projects" for folder in _FOLDERS)),
    successors=_successors,
)
