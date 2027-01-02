"""Current member layout and bounded, read-only observation of its harness directory."""

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from typing import Literal


DirectoryState = Literal["missing", "empty", "populated", "unsafe", "unknown"]
_RESERVED_DEVICE_NAMES = frozenset({"AUX", "CON", "CONIN$", "CONOUT$", "NUL", "PRN"}) | frozenset(
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"
)


@dataclass(frozen=True, slots=True)
class HarnessLayout:
    home: Path
    current: Path


def layout_for(home: Path, name: str, member: str | None, harness: str) -> HarnessLayout:
    """Calculate the current path from member identity and harness without filesystem access."""

    home = Path(home)
    _validate_home(home)
    if not _safe_segment(harness):
        raise ValueError("invalid harness path segment")

    member = member or name
    key = ["own"] if member == name else ["member", member]
    digest = sha256(json.dumps(key).encode()).hexdigest()
    return HarnessLayout(home, home / "harness" / digest / harness)


def inspect_layout(layout: HarnessLayout) -> DirectoryState:
    """Observe one directory. The result does not authorize subsequent writes."""

    parts = _candidate_parts(layout)
    flags = _directory_flags()
    if flags is None:
        return "unknown"

    try:
        with ExitStack() as stack:
            chain: list[_Directory] = []
            home_parts = layout.home.parts
            for index, name in enumerate(home_parts + parts):
                parent = chain[-1].descriptor if chain else None
                try:
                    metadata = _entry_metadata(name, parent)
                except FileNotFoundError:
                    if index < len(home_parts):
                        return "unknown"
                    try:
                        _entry_metadata(name, parent)
                    except FileNotFoundError:
                        return "missing" if _verify_chain(chain) else "unknown"
                    return "unknown"
                if metadata is None:
                    return "unknown"
                node = _open_directory(name, parent, metadata, flags, stack)
                if node is None:
                    return "unknown"
                chain.append(node)

            descriptor = chain[-1].descriptor
            before = os.fstat(descriptor)
            has_entries = _has_entries(descriptor)
            after = os.fstat(descriptor)
            if not _verify_chain(chain):
                return "unknown"
            if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
                return "unknown"
            return "populated" if has_entries else "empty"
    except _UnsafeDirectory:
        return "unsafe"
    except (OSError, NotImplementedError, _UnknownDirectory):
        return "unknown"


def _validate_home(home: Path) -> None:
    if not home.is_absolute() or ".." in home.parts or "\0" in os.fspath(home):
        raise ValueError("an absolute agent home without parent traversal is required")


def _safe_segment(segment: str) -> bool:
    return bool(
        segment
        and not segment.endswith((".", " "))
        and not any(character in '<>:"/\\|?*' or ord(character) < 32 for character in segment)
        and segment.partition(".")[0].rstrip(" ").upper() not in _RESERVED_DEVICE_NAMES
    )


def _candidate_parts(layout: HarnessLayout) -> tuple[str, ...]:
    _validate_home(layout.home)
    if not layout.current.is_relative_to(layout.home):
        raise ValueError("layout candidate must be within the agent home")
    parts = layout.current.relative_to(layout.home).parts
    if not (
        len(parts) == 3 and parts[0] == "harness" and len(parts[1]) == 64
        and all(character in "0123456789abcdef" for character in parts[1]) and _safe_segment(parts[2])
    ):
        raise ValueError("invalid harness layout candidate")
    return parts


class _UnsafeDirectory(Exception):
    pass


class _UnknownDirectory(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Directory:
    name: str
    parent: int | None
    descriptor: int
    identity: tuple[int, int]


def _directory_flags() -> int | None:
    directory = getattr(os, "O_DIRECTORY", 0)
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    if (
        directory and no_follow
        and os.open in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks
        and os.scandir in os.supports_fd
    ):
        return os.O_RDONLY | directory | no_follow
    return None


def _entry_metadata(name: str, parent: int | None) -> os.stat_result | None:
    if os.stat not in os.supports_dir_fd:
        return None
    return os.stat(name, dir_fd=parent, follow_symlinks=False)


def _is_directory(metadata: os.stat_result) -> bool:
    return stat.S_ISDIR(metadata.st_mode) and not (
        getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _matches_directory(metadata: os.stat_result, identity: tuple[int, int]) -> bool:
    return _is_directory(metadata) and (metadata.st_dev, metadata.st_ino) == identity


def _open_directory(
    name: str, parent: int | None, metadata: os.stat_result, flags: int, stack: ExitStack,
) -> _Directory | None:
    if not _is_directory(metadata):
        raise _UnsafeDirectory
    if not metadata.st_ino or os.open not in os.supports_dir_fd:
        return None
    identity = (metadata.st_dev, metadata.st_ino)
    descriptor = os.open(name, flags, dir_fd=parent)
    stack.callback(os.close, descriptor)
    if not _matches_directory(os.fstat(descriptor), identity):
        raise _UnknownDirectory
    return _Directory(name, parent, descriptor, identity)


def _verify_chain(chain: list[_Directory]) -> bool:
    for node in chain:
        metadata = _entry_metadata(node.name, node.parent)
        if metadata is None or not _matches_directory(metadata, node.identity):
            return False
    return True


def _has_entries(descriptor: int) -> bool:
    with os.scandir(descriptor) as entries:
        return next(entries, None) is not None
