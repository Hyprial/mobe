"""The files of Pi in an agent home, and their paths after a move.

``models.json`` and ``settings.json`` can hold keys, and extensions are programs.
Pi refuses a transcript whose header names a working folder that does not exist, and
looks for it only in the folder named after the present one.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

from mobe.core.runtime.ports.interface import (
    ConversationPlaces, HarnessHome, MoveError, MovingCell, SessionFileError, inner_folders, scan_session_files,
)
from mobe.kernel import harden_private_path

from . import conversations

_FOLDERS = ("harness/*/pi/agent", "model-launch/*/agent", "secrets/native/pi", "state/home/.pi/agent")
_SESSIONS = ("harness/*/pi/sessions", "model-launch/*/sessions", "state/pi")
_MARK = "model-launch/*/agent/models.json"
_CARRIED = ("sessions", "AGENTS.md", "SYSTEM.md", "APPEND_SYSTEM.md", "skills", "prompts", "themes")


def _transcripts(home: Path) -> Iterator[tuple[Path, list[Path]]]:
    old = [f"model-launch/{mark.parent.parent.name}/sessions" for mark in home.glob(_MARK)]
    for root in inner_folders(home, ("harness/*/pi/sessions", "state/pi", *old, *(f"{folder}/sessions" for folder in _FOLDERS))):
        yield root, scan_session_files(root, lambda name: name.endswith(".jsonl"), depth=None)


def _damage(home: Path) -> Iterator[str]:
    for path in (path for _, transcripts in _transcripts(home) for path in transcripts):
        try:
            conversations.session_header(path)
        except SessionFileError as error:
            yield str(error)


def _correct(cell: MovingCell) -> None:
    for root, transcripts in _transcripts(cell.home):
        for path in transcripts:
            header = conversations.session_header(path)
            cwd = str(header.get("cwd") or "")
            if cwd and (new := cell.new_path(cwd)) not in (None, cwd):
                named = path.parent == root / conversations.encoded_dir_name(cwd)
                target = (root / conversations.pi_session_dir_name(new) if named else path.parent) / path.name
                if target != path and target.exists():
                    raise MoveError(f"{target} exists already")
                target.parent.mkdir(mode=0o700, exist_ok=True)
                copy = target.with_name(f".{path.name}.tmp")
                conversations.rewrite_pi_session_cwd(path, new, copy)
                harden_private_path(copy, mode=stat.S_IMODE(path.stat().st_mode))
                os.replace(copy, target)
                if target != path:
                    path.unlink()
                    with suppress(OSError):
                        path.parent.rmdir()
                cwd, path = new, target
            encoded = root.name == "sessions" and path.parent.name.startswith("--")
            places = ConversationPlaces(cell.home, agent_dir=root.parent) if encoded else ConversationPlaces(cell.home, session_root=path.parent)
            conversations.locate(cwd, str(header.get("id")), places)


PI_HOME = HarnessHome(
    roots=("secrets/native/pi", "state/pi", "state/home/.pi"),
    travels=(*_SESSIONS, *(f"{folder}/{name}" for folder in _FOLDERS for name in _CARRIED)),
    mark=(_MARK,),
    damage=_damage,
    correct=_correct,
)
