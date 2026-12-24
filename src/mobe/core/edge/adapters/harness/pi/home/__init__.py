"""The files of Pi in an agent home, and their paths after a move.

``models.json`` and ``settings.json`` can hold keys, and extensions are programs.
Pi refuses a transcript whose header names a working folder that does not exist, and
looks for it only in the folder named after the present one.
"""

from __future__ import annotations

import stat
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

from mobe.core.runtime.ports.interface import (
    ConversationPlaces, HarnessHome, MoveError, MovingCell, SessionFileError, inner_folders, new_file, scan_session_files,
)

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
    for root, path in ((root, path) for root, transcripts in _transcripts(home) for path in transcripts):
        try:
            _find(home, root, path, conversations.session_header(path))
        except SessionFileError as error:
            yield f"Cannot continue {path}: {error}"


def _needs(home: Path) -> Iterator[tuple[Path, str]]:
    for path in (path for _, transcripts in _transcripts(home) for path in transcripts):
        with suppress(SessionFileError):
            if cwd := conversations.session_header(path).get("cwd"):
                yield path, str(cwd)


def _find(home: Path, root: Path, path: Path, header: dict) -> None:
    encoded = root.name == "sessions" and path.parent.name.startswith("--")
    places = ConversationPlaces(home, agent_dir=root.parent) if encoded else ConversationPlaces(home, session_root=path.parent)
    conversations.locate(str(header.get("cwd") or ""), str(header.get("id")), places)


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
                if target.parent.resolve() != target.parent:
                    raise MoveError(f"{target.parent} is a link")
                with new_file(target, stat.S_IMODE(path.stat().st_mode), replaces=target == path) as copy:
                    conversations.rewrite_pi_session_cwd(path, new, copy)
                if target != path:
                    path.unlink()
                    with suppress(OSError):
                        path.parent.rmdir()
                header, path = {**header, "cwd": new}, target
            _find(cell.home, root, path, header)


PI_HOME = HarnessHome(
    roots=("secrets/native/pi", "state/pi", "state/home/.pi"),
    travels=(*_SESSIONS, *(f"{folder}/{name}" for folder in _FOLDERS for name in _CARRIED)),
    mark=(_MARK,),
    damage=_damage,
    correct=_correct,
    talks=(*_SESSIONS, *(f"{folder}/sessions" for folder in _FOLDERS)),
    needs=_needs,
)
