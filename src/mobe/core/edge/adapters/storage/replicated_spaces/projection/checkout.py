"""Read-only materialized checkout for an orgfs space.

The checkout is a projection only: filesystem changes are never observed or
written back to orgfs.  Callers drive it from the public watch stream by
passing :class:`ChangeEvent` objects to :meth:`CheckoutManager.apply`.

Windows refuses to replace or delete a file that another program has open.  Such
a path is deferred: the pass goes on, the status file lists the path, and
:meth:`CheckoutManager.retry_deferred` tries only the deferred paths again.
Windows reports a file in use and a missing permission with the same error, so
the status says that the update is deferred and does not name the cause.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
import errno
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import threading
from typing import TYPE_CHECKING, Any, Final

from mobe.kernel import path_is_reparse

if TYPE_CHECKING:
    from mobe.core.edge.adapters.storage.replicated_spaces.api  import ChangeEvent, NodeInfo


ORGFS_CHECKOUT_STATUS_FILE: Final[str] = ".orgfs-checkout.json"

_WINDOWS_INVALID = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def make_checkout_writable(root: Path) -> None:
    """Restore removal permissions within a generated checkout without following links."""
    try:
        observed = root.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(observed.st_mode) or path_is_reparse(observed):
        return

    def fail(error: OSError) -> None:
        raise error

    for current, directories, files in root.walk(on_error=fail):
        current.chmod(stat.S_IMODE(current.lstat().st_mode) | stat.S_IRWXU)
        directories[:] = [name for name in directories if not path_is_reparse((current / name).lstat())]
        for name in files:
            path = current / name
            observed = path.lstat()
            if stat.S_ISREG(observed.st_mode) and observed.st_nlink == 1 and not path_is_reparse(observed):
                path.chmod(stat.S_IMODE(observed.st_mode) | stat.S_IRUSR | stat.S_IWUSR)


def _is_plain_file(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not path_is_reparse(info)


_DEFERRABLE_WINDOWS_ERRORS: Final = frozenset({5, 32, 33})


def _is_deferrable(error: BaseException) -> bool:
    """Whether Windows refused the operation; other systems set no ``winerror``."""

    return getattr(error, "winerror", None) in _DEFERRABLE_WINDOWS_ERRORS


@contextmanager
def _read_only_attribute_cleared(path: Path) -> Iterator[None]:
    """Allow one replacement or deletion of a read-only checkout file on Windows.

    Windows refuses both while the target file carries the read-only attribute,
    which ``chmod(0o444)`` sets.  Other systems report no file attributes and
    allow both, so there the file is left as it is.  A refused operation puts
    the mode back when the path still is the same file, and always raises its
    own error.  A file with another hard link is left alone, because the
    attribute belongs to every name of the file; so is a reparse point.
    """

    try:
        info = path.lstat()
    except FileNotFoundError:
        cleared = None
    else:
        attributes = getattr(info, "st_file_attributes", 0)
        cleared = info if _is_plain_file(info) and attributes & stat.FILE_ATTRIBUTE_READONLY else None
    if cleared is not None:
        path.chmod(stat.S_IMODE(cleared.st_mode) | stat.S_IWUSR)
    try:
        yield
    except OSError:
        if cleared is not None:
            with suppress(OSError):
                current = path.lstat()
                if os.path.samestat(cleared, current) and _is_plain_file(current):
                    path.chmod(stat.S_IMODE(cleared.st_mode))
        raise


@dataclass(frozen=True, slots=True)
class _ProjectedNode:
    info: NodeInfo
    path: Path
    uses_unsafe_name_placeholder: bool


class CheckoutManager:
    """Maintain one read-only checkout using injected orgfs dependencies."""

    def __init__(
        self,
        facade: Any,
        blobs: Any,
        space_id: str,
        root: Path | str,
        *,
        on_deferred: Callable[[str, OSError], None] | None = None,
    ) -> None:
        self.facade = facade
        self.blobs = blobs
        self.space_id = space_id
        requested_root = Path(os.path.abspath(os.fspath(root)))
        if requested_root.is_symlink():
            raise ValueError("checkout root must not be a symbolic link")
        self.root = Path(os.path.realpath(requested_root))
        self._root_real = self.root
        self._lock = threading.RLock()
        self._paths_by_node: dict[str, Path] = {}
        self._unmaterialized: dict[str, dict[str, str]] = {}
        self._deferred: set[Path] = set()
        self._on_deferred = on_deferred

    def materialize(self) -> None:
        """Rebuild the complete projection and remove stale checkout entries."""

        with self._lock:
            self._prepare_root()
            projected = self._scan_tree()
            expected = {item.path for item in projected.values()}
            expected.add(self.root / ORGFS_CHECKOUT_STATUS_FILE)
            self._remove_stale(expected)
            self._unmaterialized.clear()
            for item in sorted(
                projected.values(),
                key=lambda value: (len(value.path.parts), value.path),
            ):
                self._materialize_node(item)
            self._paths_by_node = {
                node_id: item.path for node_id, item in projected.items()
            }
            self._deferred = {
                path for path in self._deferred if path in expected or os.path.lexists(path)
            }
            self._finish(projected)

    @property
    def has_deferred(self) -> bool:
        """Whether some path still waits for :meth:`retry_deferred`."""

        return bool(self._deferred)

    def retry_deferred(self) -> None:
        """Try only the deferred paths again; every other file stays untouched."""

        with self._lock:
            if not self._deferred:
                return
            self._prepare_root()
            projected = self._scan_tree()
            by_path = {item.path: item for item in projected.values()}
            waiting = sorted(self._deferred, key=lambda path: len(path.parts))
            for path in reversed(waiting):
                if path not in by_path and path != self.root / ORGFS_CHECKOUT_STATUS_FILE:
                    if self._remove_path(path):
                        self._remove_empty_parents(path.parent, set(by_path))
            for path in waiting:
                if path in by_path:
                    self._unmaterialized.pop(by_path[path].info.node_id, None)
                    self._materialize_node(by_path[path])
            self._finish(projected)

    def reconcile(self) -> None:
        """Fully reconcile the projection, including unavailable blob retries."""

        self.materialize()

    def apply(self, event: ChangeEvent) -> None:
        """Apply one watch event, re-reading authoritative node state."""

        self.apply_change(event.kind, event.node.node_id)

    def apply_change(self, kind: str, changed_node_id: str) -> None:
        """Apply a frozen watch projection delivered by CheckoutAuthority."""

        with self._lock:
            self._prepare_root()
            projected = self._scan_tree()
            projected_paths = {item.path for item in projected.values()}
            changed_paths = {
                node_id
                for node_id in self._paths_by_node.keys() | projected.keys()
                if self._paths_by_node.get(node_id)
                != (projected[node_id].path if node_id in projected else None)
            }
            if kind in {"removed", "moved"}:
                changed_paths.add(changed_node_id)
            for node_id in changed_paths:
                previous = self._paths_by_node.get(node_id)
                if previous is not None:
                    self._remove_path(previous)
                    self._remove_empty_parents(previous.parent, projected_paths)

            affected = (
                changed_paths
                | (self._unmaterialized.keys() & projected.keys())
                | {
                    node_id
                    for node_id, item in projected.items()
                    if node_id == changed_node_id
                    or self._is_below(item.path, projected.get(changed_node_id))
                }
            )
            for node_id in affected:
                self._unmaterialized.pop(node_id, None)
            for node_id in sorted(
                (value for value in affected if value in projected),
                key=lambda value: (
                    len(projected[value].path.parts),
                    projected[value].path,
                ),
            ):
                self._materialize_node(projected[node_id])

            self._paths_by_node = {
                node_id: item.path for node_id, item in projected.items()
            }
            self._finish(projected)

    def disable(self) -> None:
        """Remove the checkout tree without following checkout symlinks."""

        with self._lock:
            if not self.root.exists() and not self.root.is_symlink():
                return
            if self.root.is_symlink():
                self.root.unlink()
            else:
                make_checkout_writable(self.root)
                shutil.rmtree(self.root)
            self._paths_by_node.clear()
            self._unmaterialized.clear()
            self._deferred.clear()

    def _prepare_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        if (
            self.root.is_symlink()
            or Path(os.path.realpath(self.root)) != self._root_real
        ):
            raise ValueError("checkout root changed identity")
        self.root.chmod(0o755)

    def _scan_tree(self) -> dict[str, _ProjectedNode]:
        projected: dict[str, _ProjectedNode] = {}

        def visit(parent_ref: str, parent_path: Path) -> None:
            for info in self.facade.listdir(self.space_id, parent_ref):
                name, uses_unsafe_name_placeholder = self._projected_name(info)
                path = parent_path / name
                projected[info.node_id] = _ProjectedNode(
                    info, path, uses_unsafe_name_placeholder
                )
                if info.kind == "dir":
                    visit(f"id:{info.node_id}", path)

        visit("id:root", self.root)
        return projected

    def _projected_name(self, info: NodeInfo) -> tuple[str, bool]:
        if not self._valid_name(info.name) or info.name == ORGFS_CHECKOUT_STATUS_FILE:
            return f"orgfs-quarantine-{self._node_suffix(info.node_id)}", True
        if info.name_conflict:
            return f"{info.name}.conflict-{self._node_suffix(info.node_id)}", False
        return info.name, False

    @staticmethod
    def _node_suffix(node_id: str) -> str:
        suffix = "".join(character for character in node_id[:8] if character.isalnum())
        return suffix or "unknown"

    @staticmethod
    def _valid_name(name: str) -> bool:
        if not name or name in {".", ".."}:
            return False
        if any(
            ord(character) < 32 or character in _WINDOWS_INVALID for character in name
        ):
            return False
        if name[-1:] in {" ", "."}:
            return False
        stem = name.split(".", 1)[0].upper()
        return stem not in _WINDOWS_RESERVED

    def _safe_target(self, path: Path) -> Path | None:
        candidate = Path(os.path.abspath(path))
        resolved = Path(os.path.realpath(candidate))
        try:
            candidate.relative_to(self.root)
            resolved.relative_to(self._root_real)
        except ValueError:
            return None
        # A different real path means some existing component is a symlink.
        # Do not follow it even when its target happens to remain under root.
        if candidate != resolved:
            return None
        return candidate

    def _materialize_node(self, item: _ProjectedNode) -> None:
        target = self._safe_target(item.path)
        if target is None:
            self._deferred.discard(item.path)
            self._record(item.info, item.path, "unsafe-path")
            return
        if item.uses_unsafe_name_placeholder:
            self._record(item.info, target, "unsafe-name-placeholder")
        if item.info.kind == "dir":
            if target.exists() and not target.is_dir() and not self._remove_path(target):
                return
            if self._blocked_by_deferred_parent(target):
                return
            target.mkdir(parents=True, exist_ok=True)
            target.chmod(0o755)
            self._deferred.discard(target)
            return
        if self._blocked_by_deferred_parent(target):
            return
        if target.is_dir() and not self._remove_path(target):
            return
        if item.info.kind == "blob":
            try:
                if self.blobs is None or not item.info.blob_hash:
                    raise FileNotFoundError(item.info.blob_hash or "missing digest")
                content = self.blobs.get(self.space_id, item.info.blob_hash)
            except Exception:
                self._remove_path(target)
                self._record(item.info, target, "blob-unavailable")
                return
        else:
            content = self.facade.read_bytes(self.space_id, f"id:{item.info.node_id}")
        self._write_or_defer(target, bytes(content))

    def _blocked_by_deferred_parent(self, target: Path) -> bool:
        """Defer a node whose parent directory still is a file that could not be removed."""

        if target.parent == self.root or target.parent.is_dir() or target.parent not in self._deferred:
            return False
        self._deferred.add(target)
        return True

    def _write_or_defer(self, target: Path, content: bytes) -> None:
        try:
            self._atomic_write(target, content)
        except OSError as error:
            if not _is_deferrable(error):
                raise
            if not self._holds(target, content):
                self._defer(target, error)
                return
            if not self._set_file_read_only(target):
                return
        self._deferred.discard(target)

    @staticmethod
    def _holds(target: Path, content: bytes) -> bool:
        try:
            return target.read_bytes() == content
        except OSError:
            return False

    def _defer(self, path: Path, error: OSError) -> None:
        if path in self._deferred:
            return
        self._deferred.add(path)
        if self._on_deferred is not None:
            self._on_deferred(path.relative_to(self.root).as_posix(), error)

    def _atomic_write(self, target: Path, content: bytes) -> None:
        safe = self._safe_target(target)
        if safe is None:
            raise ValueError("unsafe checkout target")
        parent = safe.parent
        if self._safe_target(parent) is None:
            raise ValueError("unsafe checkout parent")
        parent.mkdir(parents=True, exist_ok=True)
        parent.chmod(0o755)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{safe.name}.", dir=parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            temporary.chmod(0o444)
            with _read_only_attribute_cleared(safe):
                os.replace(temporary, safe)
        except BaseException:
            self._discard_temporary(temporary)
            raise

    def _discard_temporary(self, temporary: Path) -> None:
        """Clean up after a failed write without hiding its error."""

        try:
            with _read_only_attribute_cleared(temporary):
                temporary.unlink(missing_ok=True)
        except OSError as error:
            if _is_deferrable(error):
                self._defer(temporary, error)

    def _record(self, info: NodeInfo, path: Path, reason: str) -> None:
        try:
            shown_path = path.relative_to(self.root).as_posix()
        except ValueError:
            shown_path = path.name
        self._unmaterialized[info.node_id] = {
            "nodeId": info.node_id,
            "path": shown_path,
            "reason": reason,
        }

    def _finish(self, projected: dict[str, _ProjectedNode]) -> None:
        """Restore the read-only modes, then report what this pass left behind."""

        self._make_read_only()
        self._write_status(projected)
        self.root.chmod(0o555)

    def _write_status(self, projected: dict[str, _ProjectedNode]) -> None:
        status_path = self.root / ORGFS_CHECKOUT_STATUS_FILE
        nodes = {item.path: node_id for node_id, item in projected.items()}
        deferred = [
            {
                "nodeId": nodes.get(path, ""),
                "path": path.relative_to(self.root).as_posix(),
                "reason": "update-deferred" if path in nodes else "removal-deferred",
            }
            for path in self._deferred
            if path != status_path
        ]
        value = {
            "unmaterialized": sorted(
                [*self._unmaterialized.values(), *deferred],
                key=lambda item: (item["nodeId"], item["path"], item["reason"]),
            ),
            "updatedAt": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        payload = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode()
        try:
            if status_path.is_symlink():
                status_path.unlink()
            self._write_or_defer(status_path, payload)
        except Exception:
            self._deferred.add(status_path)
            raise

    def _remove_stale(self, expected: set[Path]) -> None:
        def prune(directory: Path) -> None:
            for entry in tuple(directory.iterdir()):
                if entry == self.root / ORGFS_CHECKOUT_STATUS_FILE:
                    continue
                descendants = any(path.is_relative_to(entry) for path in expected)
                if entry not in expected and not descendants:
                    self._remove_path(entry)
                elif entry.is_dir() and not entry.is_symlink():
                    entry.chmod(0o755)
                    prune(entry)

        prune(self.root)

    def _remove_path(self, path: Path) -> bool:
        """Remove ``path``; answer whether it is gone, deferring what Windows refused."""

        safe = self._safe_target(path)
        if safe is None:
            self._deferred.discard(path)
            return True
        try:
            mode = safe.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            self._deferred.discard(safe)
            return True
        parent = safe.parent
        if parent.exists() and not parent.is_symlink():
            parent.chmod(0o755)
        if stat.S_ISDIR(mode):
            try:
                make_checkout_writable(safe)
            except OSError as error:
                if not _is_deferrable(error):
                    raise
                self._defer(safe, error)
                return False
            shutil.rmtree(safe, onexc=self._on_rmtree_error)
        else:
            try:
                with _read_only_attribute_cleared(safe):
                    safe.unlink()
            except OSError as error:
                self._on_rmtree_error(os.unlink, str(safe), error)
        if os.path.lexists(safe):
            self._deferred.add(safe)
            return False
        self._deferred = {item for item in self._deferred if not item.is_relative_to(safe)}
        return True

    def _on_rmtree_error(self, _operation: object, name: str, error: BaseException) -> None:
        """Defer what Windows refused; a directory that keeps such a file stays as well."""

        path = Path(name)
        if isinstance(error, OSError) and _is_deferrable(error):
            self._defer(path, error)
            return
        still_filled = isinstance(error, OSError) and error.errno in {errno.ENOTEMPTY, errno.EEXIST}
        if not still_filled or not any(
            item != path and item.is_relative_to(path) for item in self._deferred
        ):
            raise error

    def _remove_empty_parents(self, path: Path, projected_paths: set[Path]) -> None:
        while path != self.root:
            safe = self._safe_target(path)
            if safe is None or not safe.is_dir():
                return
            if safe in projected_paths:
                return
            safe.chmod(0o755)
            try:
                safe.rmdir()
            except OSError:
                return
            path = safe.parent

    @staticmethod
    def _is_below(path: Path, parent: _ProjectedNode | None) -> bool:
        return (
            parent is not None
            and path != parent.path
            and path.is_relative_to(parent.path)
        )

    def _make_read_only(self) -> None:
        if not self.root.exists():
            return
        for current, directories, files in os.walk(self.root, followlinks=False):
            current_path = Path(current)
            for name in files:
                path = current_path / name
                if not path.is_symlink():
                    self._set_file_read_only(path)
            for name in directories:
                path = current_path / name
                if not path.is_symlink():
                    path.chmod(0o555)

    def _set_file_read_only(self, path: Path) -> bool:
        """Make ``path`` read-only; answer False when Windows refused and it was deferred."""

        info = path.lstat()
        if not _is_plain_file(info) or stat.S_IMODE(info.st_mode) == 0o444:
            return True
        try:
            path.chmod(0o444)
        except OSError as error:
            if not _is_deferrable(error):
                raise
            self._defer(path, error)
            return False
        return True
