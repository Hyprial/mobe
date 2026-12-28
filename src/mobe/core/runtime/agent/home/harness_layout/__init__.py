"""Private path rules and bounded, read-only observation for a bound member."""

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
    legacy: Path


@dataclass(frozen=True, slots=True)
class LayoutObservation:
    current: DirectoryState
    legacy: DirectoryState


def layout_for(
    home: Path, name: str, member: str | None, harness: str, model: str, binding_ref: str | None,
) -> HarnessLayout:
    """Calculate candidates for an already validated home and current binding."""

    home = Path(home)
    _validate_home(home)
    if not binding_ref:
        raise ValueError("a current model binding is required")
    if not _safe_segment(harness):
        raise ValueError("invalid harness path segment")

    member = member or name
    key = ["own"] if member == name else ["member", member]
    current = home / "harness" / _digest(key) / harness
    legacy = home / "model-launch" / _digest([member, harness, model, binding_ref])
    return HarnessLayout(home, current, legacy)


def inspect_layout(layout: HarnessLayout) -> LayoutObservation:
    """Observe both candidates without obtaining authority for subsequent writes."""

    current_parts, legacy_parts = _candidate_parts(layout)
    flags = _directory_flags()
    if flags is None:
        return LayoutObservation("unknown", "unknown")

    try:
        with ExitStack() as stack:
            chain = []
            parent = None
            for name in layout.home.parts:
                metadata = _entry_metadata(name, parent)
                if metadata is None:
                    return LayoutObservation("unknown", "unknown")
                node = _open_directory(name, parent, metadata, flags, stack)
                if node is None:
                    return LayoutObservation("unknown", "unknown")
                chain.append(node)
                parent = node.descriptor

            current = _observe_candidate(chain, current_parts, flags)
            legacy = _observe_candidate(chain, legacy_parts, flags)
            if not _verify_chain(chain):
                return LayoutObservation("unknown", "unknown")
            return LayoutObservation(current, legacy)
    except _UnsafeDirectory:
        return LayoutObservation("unsafe", "unsafe")
    except (OSError, NotImplementedError, _UnknownDirectory):
        return LayoutObservation("unknown", "unknown")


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


def _digest(values: list[str]) -> str:
    return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _is_digest(segment: str) -> bool:
    return len(segment) == 64 and all(character in "0123456789abcdef" for character in segment)


def _candidate_parts(layout: HarnessLayout) -> tuple[tuple[str, ...], tuple[str, ...]]:
    home = layout.home
    _validate_home(home)
    if not (layout.current.is_relative_to(home) and layout.legacy.is_relative_to(home)):
        raise ValueError("layout candidates must be within the agent home")
    current = layout.current.relative_to(home).parts
    legacy = layout.legacy.relative_to(home).parts
    if not (
        len(current) == 3 and current[0] == "harness" and _is_digest(current[1]) and _safe_segment(current[2])
        and len(legacy) == 2 and legacy[0] == "model-launch" and _is_digest(legacy[1])
    ):
        raise ValueError("invalid harness layout candidate")
    return current, legacy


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


def _observe_candidate(home_chain: list[_Directory], parts: tuple[str, ...], flags: int) -> DirectoryState:
    try:
        with ExitStack() as stack:
            chain = list(home_chain)
            for name in parts:
                parent = chain[-1].descriptor
                try:
                    metadata = _entry_metadata(name, parent)
                except FileNotFoundError:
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
