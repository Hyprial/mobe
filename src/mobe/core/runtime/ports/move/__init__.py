"""What each layer answers when a Cell moves to another device of its owner.

Design: docs/design/agent-teleport-rebuild-2026-12-24.md, section 6. The caller
goes through the parts in order and knows neither a layer nor a harness.

- ``MovingCell.arriving`` tells the new device from the old one. There ``moved`` pairs
  every absolute path that changed: the agent home and the working folder of each
  member. Both sides are real paths, because the programs store real paths. It is
  empty if both devices use the same paths. ``addresses`` pairs the member addresses
  that changed with the machine. ``members`` are always described as on the device in
  hand: the caller gives the new device their new addresses and folders.
  ``agent_id`` and ``cell_id`` are the same on both devices.
- ``owns`` names every entry of the agent home that belongs to the part. Two
  parts never name the same entry.
- ``export`` reads one file at a time. The blocks of a file must be consumed
  before the next one is asked for. No link that leads out of the home is exported.
- ``land`` and ``undo`` may only be used on a home that the move itself created.
  ``land`` refuses a name that cannot belong to the part before it writes the entry.
  So ``undo``, which removes what the part owns there, leaves nothing of a landing
  that failed.
- The transfer guarantees that ``land`` gets every file ``export`` gave, or an error.
  A part does not know that list. It checks what arrived, and the harness part finds
  the conversation each member uses. Working folders have to be there before that
  part lands, so the parts that bring them come first.
- ``state/arrived`` of the new home holds what a part could only leave there: a file
  nothing in the daemon reads. The step that registers the agent reads them.
  ``conversations.json`` stays after that. It pairs each member with whether it has a
  conversation, so the caller can name the members that arrived without one.
- A file system without hard links cannot be landed on, see ``files``. The caller has the
  new device try a hard link in the target folder before the agent stops.
- ``check`` runs while the agent still works and changes nothing in its home.
  A problem with a ``folder`` asks something of the new device: this absolute path, or
  the one ``moved`` pairs it with, has to exist there.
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
    arriving: bool = False
    agent_id: str = ""
    cell_id: str = ""

    def new_path(self, saved: str) -> str | None:
        """Where a path saved on the old device is now; None if it did not move."""
        for old, new in sorted(self.moved, key=lambda pair: -len(pair[0])):
            if Path(saved).is_relative_to(old):
                return str(Path(new, Path(saved).relative_to(old)))
        return None

    def new_argument(self, saved: str) -> str:
        """A launch argument or a plain path as it reads now; ``--name=path`` is one argument."""
        flag, equals, path = saved.partition("=") if saved.startswith("-") else ("", "", saved)
        return f"{flag}{equals}{self.new_path(path) or path}"


@dataclass(frozen=True, slots=True)
class Problem:
    message: str
    blocks: bool = True
    folder: str | None = None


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
    a move and raises if a conversation that was carried cannot be found. ``talks`` are
    the folders, files and databases of conversations. ``needs`` pairs a conversation
    with the working folder it cannot be continued without. ``successors`` names the
    conversations that replaced one that was gone, as the harness recorded them.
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
    talks: tuple[str, ...] = ()
    needs: Callable[[Path], Iterable[tuple[Path, str]]] = lambda home: ()
    successors: Callable[[Path, str], Iterable[str]] = lambda home, session_ref: ()
