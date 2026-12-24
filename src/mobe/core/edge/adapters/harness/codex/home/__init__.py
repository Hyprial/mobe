"""The files of Codex in an agent home, and their paths after a move.

``config.toml`` can hold keys, headers and the environment of tool servers, shell
snapshots hold the environment, and ``tmp`` links to the program of one device.

The check opens a database for reading only. That alone would still write files next
to a database in write-ahead mode that nobody has open, which is one without a
``-wal`` file. Such a database cannot change, so it is opened as immutable. A link
is not opened: correcting it would write to the file it leads to.

The databases of a member without a bound model are in ``secrets/native/codex`` and its
conversations in ``state/sessions/codex``; the link between them may be missing.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from mobe.core.runtime.ports.interface import HarnessHome, MoveError, MovingCell, inner_folders, scan_session_files

from ..launch.saved_paths import correct_saved_paths
from . import conversations

_FOLDERS = ("harness/*/codex", "model-launch/*", "secrets/native/codex", "state/home/.codex")
_CARRIED = ("sessions", "archived_sessions", "history.jsonl", "session_index.jsonl", "AGENTS.md", "skills", "prompts",
            *(f"{name}_*.sqlite*" for name in ("state", "goals", "memories", "queue", "thread_history", "turn_metadata")))


def _damage(home: Path) -> Iterator[str]:
    for database in (path for folder in inner_folders(home, _FOLDERS) for path in sorted(folder.glob("state_*.sqlite"))):
        if database.is_symlink():
            yield f"{database} is not a regular file"
            continue
        try:
            with database.open("rb") as stream:
                unused = stream.read(20)[18:] == b"\2\2" and not database.with_name(f"{database.name}-wal").exists()
            place = f"{database.as_uri()}?mode=ro{'&immutable=1' if unused else ''}"
            with closing(sqlite3.connect(place, uri=True, timeout=2)) as connection:
                connection.execute("SELECT id, rollout_path FROM threads").fetchall()
        except (OSError, sqlite3.Error) as error:
            yield f"Cannot read {database}: {error}"


def _correct(cell: MovingCell) -> None:
    native, shared = (cell.home.resolve() / name for name in ("secrets/native/codex", "state/sessions/codex"))
    for folder in inner_folders(cell.home, _FOLDERS):
        apart = (shared,) if folder == native else ()
        correct_saved_paths(folder, cell.new_path, strict=True, apart=apart)
    for root in inner_folders(cell.home, ("state/sessions/codex", *(f"{folder}/sessions" for folder in _FOLDERS))):
        for path in scan_session_files(root, lambda name: name.startswith("rollout-") and name.endswith(".jsonl"), depth=None):
            if not (found := conversations.codex_rollout_file_in_session_root(root, path.stem[-36:])).is_file():
                raise MoveError(f"{found} is a link that leads nowhere")


CODEX_HOME = HarnessHome(
    roots=("secrets/native/codex", "state/sessions/codex", "state/credential-backups/codex", "state/home/.codex"),
    travels=("state/sessions/codex", *(f"{folder}/{name}" for folder in _FOLDERS for name in _CARRIED)),
    mark=("model-launch/*/config.toml",),
    damage=_damage,
    correct=_correct,
    talks=("state/sessions/codex", *(f"{folder}/{name}" for folder in _FOLDERS
                                     for name in ("sessions", "archived_sessions", "state_*.sqlite*"))),
)
