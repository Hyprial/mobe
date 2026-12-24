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

A link that leads out of the home is not carried. If conversations are behind it, or
could be, the move is refused. Both ends look for the conversation a member uses where
its next start will look, so the old device refuses what the new one could not accept.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import replace
from pathlib import Path, PurePosixPath

from mobe.core.runtime.ports.interface import (
    AgentRuntimeContext, ConversationPlaces, Fate, FileKind, HarnessHome, MoveError, MoveFile, MovingCell, Owned, Problem,
    SessionFileError, SessionFileNotFound, binding_directory, entries, leads_outside, made_entry, member_folder_name,
    older_directory, read_inner, remove_entries, renamed, takeover, write_entries,
)
from mobe.kernel import HarnessLaunchSpec

_OLD_FOLDERS = "model-launch"
_NOBODY = HarnessHome(roots=(_OLD_FOLDERS, "state/migrations"))
_MAY_BE_KEY = re.compile(r"\.env.*|id_(rsa|dsa|ecdsa|ed25519)(_sk)?|.+\.(pem|key|p12|pfx|ppk)", re.IGNORECASE)


class HarnessMovePart:
    def __init__(self, harnesses: Mapping[str, HarnessHome],
                 locators: Mapping[str, Callable[[str, str, ConversationPlaces], Path]]) -> None:
        self._harnesses, self._locators = harnesses, locators

    def check(self, cell: MovingCell) -> tuple[Problem, ...]:
        cell = replace(cell, home=cell.home.resolve())
        problems = []
        for spec in cell.members:
            data = self._harnesses.get(spec.harness)
            refusal = "this harness cannot be moved" if data is None else data.refusal
            for problem in self._member_problems(cell, spec) if refusal is None else (Problem(refusal),):
                problems.append(replace(problem, message=f"Member {spec.member or spec.name} ({spec.harness}): {problem.message}"))
        stays = set()
        try:
            for item, kind, body in self._files(cell):
                if item.fate is not Fate.CARRIED:
                    stays.add(item.name if kind is FileKind.LINK else "/".join(item.name.split("/")[:5]))
                elif kind is FileKind.FILE and not os.access(cell.home / item.name, os.R_OK):
                    problems.append(Problem(f"Cannot read {cell.home / item.name}"))
                elif kind is FileKind.FILE and body is None and _MAY_BE_KEY.fullmatch(PurePosixPath(item.name).name):
                    problems.append(Problem(f"Carried, and may hold a key: {item.name}", blocks=False))
            problems.extend(self._lost_links(cell.home))
            problems.extend(self._older_needs(cell))
            problems.extend(Problem(message) for data in self._harnesses.values() for message in data.damage(cell.home))
        except (OSError, MoveError, SessionFileError) as error:
            problems.append(Problem(f"Cannot read the harness data: {error}"))
        return (*problems, *(Problem(f"Not carried: {name}", blocks=False) for name in sorted(stays)))

    def _member_problems(self, cell: MovingCell, spec: HarnessLaunchSpec) -> Iterator[Problem]:
        """The new device does not look in a folder of an older version; it matters if only that one holds the talk in use."""
        try:
            older = older_directory(spec, cell.home) if spec.model_binding is not None else None
            only_older, folder = False, None
            if spec.session_ref:
                try:
                    folder = self._needed_folder(cell.home, spec, self._conversation(cell.home, spec))
                except SessionFileNotFound as error:
                    if older is not None:
                        with suppress(SessionFileNotFound):
                            self._locators[spec.harness](
                                spec.cwd or "", spec.session_ref, ConversationPlaces(cell.home, member_folder=older))
                            only_older = True
                    if not only_older:
                        yield Problem(f"its conversation is not in the agent home: {error}")
            if older is not None:
                yield Problem(f"the conversations an older version left in {older} cannot be continued after the move", only_older)
            if folder is not None and not _is_in(folder, (cell.home,)):
                yield Problem(f"its conversation needs the folder {folder} on the new device", blocks=False, folder=folder)
            elif folder is not None and not Path(folder).is_dir():
                yield Problem(f"its conversation needs the folder {folder}, which does not exist")
        except (OSError, MoveError, SessionFileError) as error:
            yield Problem(f"its conversation cannot be checked: {error}")

    def _conversation(self, home: Path, spec: HarnessLaunchSpec) -> Path:
        """The file of the conversation the member uses, found where a resumed start looks for it."""
        locate = self._locators.get(spec.harness)
        if locate is None:
            raise MoveError(f"No way to find a conversation of {spec.harness}")
        places = (ConversationPlaces(home, member_folder=binding_directory(spec, home)) if spec.model_binding is not None
                  else ConversationPlaces(home, session_root=AgentRuntimeContext.session_root_for(home, spec.harness)))
        path = locate(spec.cwd or "", spec.session_ref or "", places)
        if not path.is_file() or leads_outside(home, path.relative_to(home).as_posix()):
            raise MoveError(f"{path} is not a file of the agent home")
        return path

    def _needed_folder(self, home: Path, spec: HarnessLaunchSpec, path: Path) -> str | None:
        return {talk.resolve(): folder for talk, folder in self._harnesses[spec.harness].needs(home)}.get(path.resolve())

    def _older_needs(self, cell: MovingCell) -> Iterator[Problem]:
        """The folders conversations need that no member uses; those of the home and of the members travel or are asked for."""
        present = (cell.home, *(Path(spec.cwd) for spec in cell.members if spec.cwd))
        asked = set()
        for spec in cell.members:
            if spec.session_ref and spec.harness in self._harnesses:
                with suppress(OSError, MoveError, SessionFileError):
                    asked.add(self._needed_folder(cell.home, spec, self._conversation(cell.home, spec)))
        needed = {folder for data in self._harnesses.values() for _, folder in data.needs(cell.home)}
        for folder in sorted(needed - asked):
            if not _is_in(folder, present):
                yield Problem(f"An older conversation can be continued only if {folder} exists on the new device", blocks=False)

    def _lost_links(self, home: Path) -> Iterator[Problem]:
        talks = [pattern for data in self._harnesses.values() for pattern in data.talks]
        for name, kind in entries(home):
            if kind is FileKind.LINK and _touches(PurePosixPath(name), talks):
                if leads_outside(home, name):
                    yield Problem(f"{name} is a link out of the agent home, so its conversations cannot be moved")
                elif not (home / name).exists():
                    yield Problem(f"{name} is a link that leads nowhere, so its conversations cannot be moved")

    def owns(self, cell: MovingCell) -> tuple[Owned, ...]:
        secrets = (Owned(name, Fate.STAYS, secret=True) for data in self._harnesses.values() for name in data.secrets)
        return (*(item for item, _, _ in self._files(cell)), *secrets)

    def export(self, cell: MovingCell) -> Iterator[MoveFile]:
        home = cell.home.resolve()
        folders = [tuple(folder.relative_to(home).as_posix() for folder in pair)
                   for spec in cell.members if spec.model_binding is not None and (pair := takeover(spec, home))]
        for item, _, body in self._files(cell):
            if item.fate is Fate.CARRIED:
                entry = read_inner(home, item.name) if body is None else made_entry(item.name, body)
                entry = renamed(entry, home, folders)
                if body != b"" or entry.path == item.name:
                    yield entry

    def land(self, cell: MovingCell, files: Iterable[MoveFile]) -> None:
        if not cell.arriving:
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
            for spec in cell.members:
                if spec.session_ref:
                    folder = self._needed_folder(home, spec, self._conversation(home, spec))
                    if folder is not None and not Path(folder).is_dir():
                        raise MoveError(f"The conversation of {spec.member or spec.name} needs the folder {folder}, which does not exist")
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
        if not cell.arriving:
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
                fate = Fate.STAYS if kind is FileKind.LINK and leads_outside(cell.home, name) else Fate.CARRIED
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


def _touches(path: PurePosixPath, patterns: Iterable[str]) -> bool:
    """Whether the path is one of the places, lies in one, or is a folder on the way to one."""
    return _inside(path, patterns) or any(
        PurePosixPath("/", path).match("/" + "/".join(pattern.split("/")[:len(path.parts)])) for pattern in patterns)


def _is_in(folder: str, places: Iterable[Path]) -> bool:
    return any(Path(folder).is_relative_to(place) for place in places)
