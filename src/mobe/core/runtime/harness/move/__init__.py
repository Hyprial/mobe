"""Move the harness data of every member; each harness only declares its files.

The table of harnesses comes from the composition root. A folder below
``harness`` carries the name of its harness. A folder an older version left below
``model-launch`` does not; the harness whose mark is in it owns it. That mark is
sent empty, because it can hold a key and no start reads it again. An old folder
without a known mark stays, and so do the copies of earlier homes below
``state/migrations``.

The folder of a member that has not started since that version is sent under its
present name: the old name is a digest of the binding, which the new device
replaces. A member listed by address has its folder named after that address, so
landing renames it.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import replace
from pathlib import Path, PurePosixPath

from mobe.core.runtime.ports.interface import (
    ConversationPlaces, Fate, FileKind, HarnessHome, MoveError, MoveFile, MovingCell, Owned, Problem,
    SessionFileError, SessionFileNotFound, binding_directory, entries, made_entry, member_folder_name, older_directory,
    read_entry, remove_entries, renamed, takeover, write_entries,
)
from mobe.kernel import HarnessLaunchSpec

_OLD_FOLDERS = "model-launch"
_NOBODY = HarnessHome(roots=(_OLD_FOLDERS, "state/migrations"))


class HarnessMovePart:
    def __init__(self, harnesses: Mapping[str, HarnessHome],
                 locators: Mapping[str, Callable[[str, str, ConversationPlaces], Path]]) -> None:
        self._harnesses, self._locators = harnesses, locators

    def check(self, cell: MovingCell) -> tuple[Problem, ...]:
        problems = []
        for spec in cell.members:
            data = self._harnesses.get(spec.harness)
            refusal = "this harness cannot be moved" if data is None else data.refusal
            problem = self._left_behind(cell, spec) if refusal is None else Problem(refusal)
            if problem is not None:
                problems.append(replace(problem, message=f"Member {spec.member or spec.name} ({spec.harness}): {problem.message}"))
        stays = set()
        try:
            for item, kind, _ in self._files(cell):
                if item.fate is not Fate.CARRIED:
                    stays.add("/".join(item.name.split("/")[:5]))
                elif kind is FileKind.FILE and not os.access(cell.home / item.name, os.R_OK):
                    problems.append(Problem(f"Cannot read {cell.home / item.name}"))
            problems.extend(Problem(message) for data in self._harnesses.values() for message in data.damage(cell.home))
        except (OSError, MoveError, SessionFileError) as error:
            problems.append(Problem(f"Cannot read the harness data: {error}"))
        return (*problems, *(Problem(f"Not carried: {name}", blocks=False) for name in sorted(stays)))

    def _left_behind(self, cell: MovingCell, spec: HarnessLaunchSpec) -> Problem | None:
        """The new device does not look in a folder of an older version; it matters if only that one holds the talk in use."""
        try:
            older = older_directory(spec, cell.home) if spec.model_binding is not None else None
            if older is None:
                return None
            blocks = False
            for folder in (binding_directory(spec, cell.home), older) if spec.session_ref else ():
                with suppress(SessionFileNotFound):
                    self._locators[spec.harness](spec.cwd or "", spec.session_ref, ConversationPlaces(cell.home, member_folder=folder))
                    blocks = folder == older
                    break
            return Problem(f"the conversations an older version left in {older} cannot be continued after the move", blocks)
        except (OSError, SessionFileError) as error:
            return Problem(f"its conversations cannot be checked: {error}")

    def owns(self, cell: MovingCell) -> tuple[Owned, ...]:
        secrets = (Owned(name, Fate.STAYS, secret=True) for data in self._harnesses.values() for name in data.secrets)
        return (*(item for item, _, _ in self._files(cell)), *secrets)

    def export(self, cell: MovingCell) -> Iterator[MoveFile]:
        home = cell.home.resolve()
        folders = [tuple(folder.relative_to(home).as_posix() for folder in pair)
                   for spec in cell.members if spec.model_binding is not None and (pair := takeover(spec, home))]
        for item, _, body in self._files(cell):
            if item.fate is Fate.CARRIED:
                entry = read_entry(home / item.name, item.name) if body is None else made_entry(item.name, body)
                entry = renamed(entry, home, folders)
                if body != b"" or entry.path == item.name:
                    yield entry

    def land(self, cell: MovingCell, files: Iterable[MoveFile]) -> None:
        if not cell.moved:
            raise MoveError("A home lands only on the device it moves to")
        folders = [tuple(f"harness/{member_folder_name(name)}" for name in pair) for pair in cell.addresses]
        home = cell.home.resolve()
        written = write_entries(home, (
            renamed(replace(item, target=cell.new_path(item.target) or item.target), home, folders) for item in self._expected(files)))
        unknown = written - {item.name for item, _, _ in self._files(cell) if item.fate is Fate.CARRIED}
        if unknown:
            raise MoveError(f"Not harness data: {', '.join(sorted(unknown))}")
        try:
            for data in self._harnesses.values():
                data.correct(cell)
        except (OSError, SessionFileError) as error:
            raise MoveError(f"A conversation cannot be continued here: {error}") from error

    def _expected(self, files: Iterable[MoveFile]) -> Iterator[MoveFile]:
        """Refuse a name no harness declares before it is written; if a mark is missing, only the disk tells."""
        patterns = [pattern for data in self._harnesses.values() for pattern in (*data.travels, *data.partly, *data.mark)]
        for item in files:
            if not _inside(PurePosixPath(item.path), patterns):
                raise MoveError(f"Not harness data: {item.path}")
            yield item

    def undo(self, cell: MovingCell) -> None:
        if not cell.moved:
            raise MoveError("Only a landed home can be undone")
        remove_entries(cell.home, [item.name for item, _, _ in self._files(cell)])

    def _files(self, cell: MovingCell) -> Iterator[tuple[Owned, FileKind | None, bytes | None]]:
        """Each entry with its kind and, if only a part of it is carried, that part."""
        old = {path.relative_to(cell.home).parts[1]: data for data in reversed(self._harnesses.values())
               for pattern in data.mark for path in cell.home.glob(pattern)}
        remade = frozenset().union(*(data.remade(cell.home) for data in self._harnesses.values()))
        for name, kind in entries(cell.home):
            path, body = PurePosixPath(name), None
            data = self._owner(path, old)
            if data is None:
                continue
            fate = Fate.SKIPPED if kind is None else Fate.STAYS
            if kind is FileKind.FILE and _inside(path, data.mark):
                fate, body = Fate.CARRIED, b""
            elif kind is not None and name not in remade and _inside(path, data.travels):
                fate = Fate.CARRIED
            elif kind is FileKind.FILE and name not in remade and _inside(path, data.partly):
                body = data.reduced(cell.home / name)
                fate = Fate.STAYS if body is None else Fate.CARRIED
            yield Owned(name, fate), kind, body

    def _owner(self, path: PurePosixPath, old: Mapping[str, HarnessHome]) -> HarnessHome | None:
        parts = path.parts
        if parts[0] == "harness" and len(parts) > 2:
            return self._harnesses.get(parts[2])
        if parts[0] == _OLD_FOLDERS and len(parts) > 1:
            return old.get(parts[1], _NOBODY)
        return next((data for data in (*self._harnesses.values(), _NOBODY) if _inside(path, data.roots)), None)


def _inside(path: PurePosixPath, patterns: Iterable[str]) -> bool:
    return any(PurePosixPath("/", place).match("/" + pattern) for place in (path, *path.parents) for pattern in patterns)
