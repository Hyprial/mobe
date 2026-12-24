"""Read and write the files of an agent home during a move.

Nothing follows a link. Links are written after all files, so no file can be
written through one. A link that points outside the home is kept as it is.

A file gets its name only after its content was checked. One that did not arrive
leaves nothing under that name, so it can be sent again.
"""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import replace
from functools import partial
from pathlib import Path, PurePosixPath

from mobe.kernel import fsync_directory, harden_private_path, link_directory, path_is_reparse, unlink_directory_link

from . import FileKind, MoveError, MoveFile

_BLOCK_BYTES = 1024 * 1024


def entries(home: Path) -> Iterator[tuple[str, FileKind | None]]:
    """Every entry with its kind; None for a socket or pipe. Only empty folders are named."""
    pending = [home]
    while pending:
        folder = pending.pop()
        found = sorted(folder.iterdir())
        if not found and folder != home:
            yield folder.relative_to(home).as_posix(), FileKind.FOLDER
        for path in found:
            kind = _kind(path)
            if kind is FileKind.FOLDER:
                pending.append(path)
            else:
                yield path.relative_to(home).as_posix(), kind


def _kind(path: Path) -> FileKind | None:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or path_is_reparse(metadata):
        return FileKind.LINK
    if stat.S_ISDIR(metadata.st_mode):
        return FileKind.FOLDER
    return FileKind.FILE if stat.S_ISREG(metadata.st_mode) else None


def read_entry(path: Path, name: str) -> MoveFile:
    """Describe one entry under the name it gets on the new device."""
    kind = _kind(path)
    if kind is None:
        raise MoveError(f"{path} is not a file any more")
    if kind is FileKind.LINK:
        return MoveFile(name, kind, target=os.readlink(path))
    mode = stat.S_IMODE(path.lstat().st_mode) & 0o777
    if kind is FileKind.FOLDER:
        return MoveFile(name, kind, mode)
    digest, size = hashlib.sha256(), 0
    for block in _blocks(path):
        digest.update(block)
        size += len(block)
    return MoveFile(name, kind, mode, size, digest.hexdigest(), blocks=partial(_blocks, path))


def made_entry(name: str, body: bytes) -> MoveFile:
    return MoveFile(name, FileKind.FILE, 0o600, len(body), hashlib.sha256(body).hexdigest(), blocks=lambda: iter((body,)))


def renamed(item: MoveFile, home: Path, folders: Iterable[tuple[str, str]]) -> MoveFile:
    """The entry after some folders of the home got new names; a link into one of them follows."""
    folders = tuple(folders)

    def pair(path: str) -> tuple[str, str] | None:
        return next((pair for pair in folders if PurePosixPath(path).is_relative_to(pair[0])), None)

    def new(path: str) -> str:
        return path if (names := pair(path)) is None else str(PurePosixPath(names[1], PurePosixPath(path).relative_to(names[0])))

    target = item.target
    if item.kind is FileKind.LINK:
        place = Path(os.path.normpath(home / PurePosixPath(item.path).parent / target))
        inside = place.relative_to(home).as_posix() if place.is_relative_to(home) else ""
        if os.path.isabs(target):
            target = str(home / new(inside)) if inside else target
        elif pair(inside) != pair(item.path):
            raise MoveError(f"{item.path} is a link to {target}, which does not lead there from the new folder")
    return replace(item, path=new(item.path), target=target)


def _blocks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as stream:
        while block := stream.read(_BLOCK_BYTES):
            yield block


def write_entries(home: Path, files: Iterable[MoveFile]) -> set[str]:
    """Write and verify every entry; the names that were written."""
    home = home.resolve(strict=True)
    names, links = set(), []
    for item in files:
        if item.path in names:
            raise MoveError(f"{item.path} was sent twice")
        names.add(item.path)
        if item.kind is FileKind.LINK:
            links.append(item)
            continue
        path = _free_place(home, item.path)
        if item.kind is FileKind.FOLDER:
            path.mkdir(mode=0o700)
            harden_private_path(path, mode=item.mode)
        else:
            _write_file(path, item)
    for item in links:
        link_directory(item.target, _free_place(home, item.path))
    return names


def inner_folders(home: Path, patterns: Iterable[str]) -> list[Path]:
    """The real folders that match, each once; what a link outside the home leads to is not part of it."""
    home = home.resolve()
    found = {path.resolve() for pattern in patterns for path in home.glob(pattern) if path.is_dir()}
    return sorted(path for path in found if path.is_relative_to(home))


def _free_place(home: Path, name: str) -> Path:
    parts = PurePosixPath(name).parts
    path = home.joinpath(*parts)
    if not parts or ".." in parts or not path.is_relative_to(home) or path.parent.resolve() != path.parent:
        raise MoveError(f"{name!r} does not lie in the agent home")
    if os.path.lexists(path):
        raise MoveError(f"{name} exists already")
    for folder in reversed(path.relative_to(home).parents):
        if not (home / folder).exists():
            (home / folder).mkdir(mode=0o700)
            harden_private_path(home / folder, mode=0o700)
    return path


def _write_file(path: Path, item: MoveFile) -> None:
    digest, size = hashlib.sha256(), 0
    descriptor, temporary = tempfile.mkstemp(prefix=".mobe-move-", dir=path.parent)
    try:
        with open(descriptor, "wb") as stream:
            for block in item.blocks():
                digest.update(block)
                size += len(block)
                stream.write(block)
            stream.flush()
            os.fsync(stream.fileno())
        if (size, digest.hexdigest()) != (item.size, item.sha256):
            raise MoveError(f"{item.path} did not arrive as it was sent")
        harden_private_path(Path(temporary), mode=item.mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    fsync_directory(path.parent)


def remove_entries(home: Path, names: Iterable[str]) -> None:
    """Remove the named entries and the folders this leaves empty."""
    for name in names:
        path = home.joinpath(*PurePosixPath(name).parts)
        kind = _kind(path)
        if kind is FileKind.LINK:
            unlink_directory_link(path)
        elif kind is FileKind.FOLDER:
            path.rmdir()
        else:
            path.unlink()
        for folder in path.parents:
            if folder == home or any(folder.iterdir()):
                break
            folder.rmdir()
