"""What each layer answers when a Cell moves to another device of its owner.

Design: docs/design/agent-teleport-rebuild-2026-12-24.md, section 6. The caller
goes through the parts in order and knows neither a layer nor a harness.

- ``MovingCell.moved`` is empty on the old device. On the new one it pairs every
  absolute path that changed: the agent home and the working folder of each
  member. Both sides are real paths, because the programs store real paths.
  ``addresses`` pairs the member addresses that changed with the machine.
- ``owns`` names every entry of the agent home that belongs to the part. Two
  parts never name the same entry.
- ``export`` reads one file at a time. The blocks of a file must be consumed
  before the next one is asked for.
- ``land`` and ``undo`` may only be used on a home that the move itself created.
  ``land`` refuses a name that cannot belong to the part before it writes the entry.
  So ``undo``, which removes what the part owns there, leaves nothing of a landing
  that failed.
- ``check`` runs while the agent still works and changes nothing in its home.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from mobe.kernel import HarnessLaunchSpec


class MoveError(RuntimeError):
    """The data cannot be read, or did not arrive complete and usable."""


class Fate(StrEnum):
    CARRIED = "carried"
    STAYS = "stays"
    SKIPPED = "skipped"


class FileKind(StrEnum):
    FILE = "file"
    LINK = "link"
    FOLDER = "folder"


@dataclass(frozen=True, slots=True)
class MovingCell:
    home: Path
    members: tuple[HarnessLaunchSpec, ...]
    moved: tuple[tuple[str, str], ...] = ()
    addresses: tuple[tuple[str, str], ...] = ()

    def new_path(self, saved: str) -> str | None:
        """Where a path saved on the old device is now; None if it did not move."""
        for old, new in sorted(self.moved, key=lambda pair: -len(pair[0])):
            if Path(saved).is_relative_to(old):
                return str(Path(new, Path(saved).relative_to(old)))
        return None


@dataclass(frozen=True, slots=True)
class Problem:
    message: str
    blocks: bool = True


@dataclass(frozen=True, slots=True)
class Owned:
    """A file of the agent home, or with ``secret`` an entry of its key store."""

    name: str
    fate: Fate
    secret: bool = False


@dataclass(frozen=True, slots=True)
class MoveFile:
    path: str
    kind: FileKind
    mode: int = 0o700
    size: int = 0
    sha256: str = ""
    target: str = ""
    blocks: Callable[[], Iterator[bytes]] = field(default=lambda: iter(()), repr=False)


class MovePart(Protocol):
    def check(self, cell: MovingCell) -> tuple[Problem, ...]: ...

    def owns(self, cell: MovingCell) -> tuple[Owned, ...]: ...

    def export(self, cell: MovingCell) -> Iterator[MoveFile]: ...

    def land(self, cell: MovingCell, files: Iterable[MoveFile]) -> None: ...

    def undo(self, cell: MovingCell) -> None: ...


@dataclass(frozen=True, slots=True)
class HarnessHome:
    """What one harness declares about its files in an agent home.

    Patterns are relative to the agent home and match one name per ``*``. ``roots``
    are all its places outside the folder of a bound member. Of them and of that
    folder only ``travels`` is carried: a login can be in any other file, so a file
    nobody listed stays. ``remade`` names listed files that the next start writes
    again. Of a file in ``partly`` only what ``reduced`` answers is carried. ``mark``
    is a file every start writes; it tells an old ``model-launch`` folder of this
    harness from the others. ``secrets`` are its logins in the key store. ``damage``
    names conversation data that cannot be read. ``correct`` corrects the paths after
    a move and raises if a conversation that was carried cannot be found.
    """

    roots: tuple[str, ...]
    travels: tuple[str, ...] = ()
    remade: Callable[[Path], frozenset[str]] = lambda home: frozenset()
    partly: tuple[str, ...] = ()
    reduced: Callable[[Path], bytes | None] = lambda path: None
    mark: tuple[str, ...] = ()
    secrets: tuple[str, ...] = ()
    refusal: str | None = None
    damage: Callable[[Path], Iterable[str]] = lambda home: ()
    correct: Callable[[MovingCell], None] = lambda cell: None
