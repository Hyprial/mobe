"""Read-only OrgFS catalog inspection for offline tailnet membership commands."""

from collections.abc import Callable
from pathlib import Path
import stat
from time import monotonic, sleep
from typing import TypeVar

from mobe.kernel import ORGFS_CONTENT_PENDING

from ..api import OrgFsError, SpaceInfo
from ..document.coordinator import LocalOrgFs
from ..document.coordinator.registry import DocRegistry
from ..membership import read_space_info
from ..state import FileStateStore
from ..state.layout import (
    DISCARD_PREFIX, DOCS_DIR, JOIN_MARKER, LEGACY_JOURNAL, LEGACY_TREE, PENDING_FILE,
    REFUSED_PURGE_GUARD_PREFIX, SPACE_FILE, document_paths, has_document_payload, is_space_directory_name,
)
from ..storage.vocabulary import StoreError

_Result = TypeVar("_Result")
_Revision = tuple[int, ...] | None
_RETRY_BUDGET = 1.0
_RETRY_DELAY = 0.01


def _revision(path: Path) -> _Revision:
    try:
        entry = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    identity = entry.st_dev, entry.st_ino, entry.st_mode
    if stat.S_ISDIR(entry.st_mode):
        return identity
    return (*identity, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns)


def _changed(path: Path, revision: _Revision) -> bool:
    try:
        return _revision(path) != revision
    except OSError:
        return True


def _failure_reason(error: Exception, default: str) -> str:
    if isinstance(error, (StoreError, OrgFsError)):
        return str(error.details.get("reason") or error.code)
    if isinstance(error, PermissionError):
        return "permission-denied"
    return default


class _MembershipSpace:
    def __init__(self, store: FileStateStore, path: Path, failed_files: dict[Path, _Revision]) -> None:
        self._store = store
        self._path = path
        self._failed_files = failed_files
        self._projector = LocalOrgFs()
        registry = DocRegistry(path.name, store)
        registry.load_directory(repair_tail=False)
        info = read_space_info(path.name, registry.meta)
        if info is None:
            raise OrgFsError(ORGFS_CONTENT_PENDING, {"reason": "owner-metadata-missing"})
        root = registry.tree.row("root")
        if root is None or root.get("deleted") or root.get("kind") != "dir":
            raise OrgFsError(ORGFS_CONTENT_PENDING, {"reason": "space-incomplete"})
        self._space = self._projector._new_space(info, registry)
        self._projector._registries[path.name] = registry
        self._projector._sync_nodes(self._space, registry)
        self._projector._refresh_members(self._space)

    def spaces(self) -> tuple[SpaceInfo, ...]:
        return (self._space.info,)

    def members(self, space_id: str) -> tuple:
        self._require_space(space_id)
        return tuple(self._space.members.values())

    def listdir(self, space_id: str, path: str) -> tuple:
        self._require_space(space_id)
        node = self._projector._one_in_projection(self._space, path)
        return self._projector._list_projected_children(self._space, node)

    def read_text(self, space_id: str, path: str) -> tuple[str, str]:
        self._require_space(space_id)
        item = self._projector._one_in_projection(self._space, path)
        if item.kind != "doc" or not item.doc_id:
            raise OrgFsError("invalid-argument", {"message": "not a text document"})
        watched: dict[Path, _Revision] = {}
        try:
            for file in document_paths(self._path, item.doc_id):
                watched[file] = _revision(file)
            update = self._store.preview_content(item.doc_id)
            text = self._projector._read_preview_content(space_id, path, item, update)
            if any(_changed(file, revision) for file, revision in watched.items()):
                raise OrgFsError("unavailable", {"reason": "content-changing"})
            return text, item.version
        except (OSError, TypeError, ValueError, StoreError, OrgFsError) as error:
            self._failed_files.update(watched)
            if isinstance(error, OrgFsError):
                raise
            fallback = "unreadable-file" if isinstance(error, OSError) else "corrupt-file"
            raise OrgFsError("unavailable", {"reason": _failure_reason(error, fallback)}) from error

    def _require_space(self, space_id: str) -> None:
        if space_id != self._space.info.space_id:
            raise OrgFsError("unknown-space", {"spaceId": space_id})


class _MembershipCatalogs:
    def __init__(self, state_dir: Path) -> None:
        self._root = state_dir / "orgfs"
        self._spaces_root = self._root / "spaces"
        self._retry_left = _RETRY_BUDGET

    def space_ids(self) -> tuple[str, ...]:
        ids = set()
        try:
            paths = tuple(self._spaces_root.iterdir())
        except FileNotFoundError:
            return ()
        for path in paths:
            name = path.name
            if name.startswith(DISCARD_PREFIX):
                name = name.removeprefix(DISCARD_PREFIX)
            else:
                name = name.removeprefix(REFUSED_PURGE_GUARD_PREFIX)
            if is_space_directory_name(name):
                ids.add(name)
                continue
            entry = _revision(path)
            if entry is not None and stat.S_ISDIR(entry[2]):
                ids.add(path.name)
        return tuple(sorted(ids))

    def inspect(self, space_id: str, read: Callable[[_MembershipSpace, SpaceInfo], _Result]) -> tuple[_Result | None, str | None]:
        """Inspect once, then spend the shared budget on observed changes only."""
        if not is_space_directory_name(space_id):
            return None, "invalid-name"
        result, reason, changed = self._inspect_once(space_id, read)
        while changed and self._retry_left > _RETRY_DELAY:
            start = monotonic()
            sleep(_RETRY_DELAY)
            if monotonic() - start >= self._retry_left:
                self._retry_left = 0.0
                break
            result, reason, changed = self._inspect_once(space_id, read)
            self._retry_left -= monotonic() - start
        return result, reason

    def _inspect_once(
        self, space_id: str, read: Callable[[_MembershipSpace, SpaceInfo], _Result],
    ) -> tuple[_Result | None, str | None, bool]:
        path = self._spaces_root / space_id
        watched: dict[Path, _Revision] = {}
        failed_files: dict[Path, _Revision] = {}

        def watch(file: Path) -> _Revision:
            revision = _revision(file)
            watched[file] = revision
            return revision

        try:
            result, reason = self._inspect_path(path, read, watch, failed_files)
        except (StoreError, OrgFsError, OSError) as error:
            result, reason = None, _failure_reason(error, "unreadable-catalog")
        catalog_changed = any(_changed(file, revision) for file, revision in watched.items())
        content_changed = any(_changed(file, revision) for file, revision in failed_files.items())
        if catalog_changed or (reason is not None and content_changed):
            return None, "catalog-changing", True
        return result, reason, content_changed

    def _inspect_path(
        self, path: Path, read: Callable[[_MembershipSpace, SpaceInfo], _Result],
        watch: Callable[[Path], _Revision], failed_files: dict[Path, _Revision],
    ) -> tuple[_Result | None, str | None]:
        directory = watch(path)
        markers = (
            self._root / "purge-intents" / f"{path.name}.json",
            path.with_name(f"{DISCARD_PREFIX}{path.name}"),
            path.with_name(f"{REFUSED_PURGE_GUARD_PREFIX}{path.name}"),
        )
        if any(watch(marker) is not None for marker in markers):
            return None, "purge-pending"
        if directory is None:
            return None, "space-incomplete"
        if not stat.S_ISDIR(directory[2]):
            return None, "invalid-directory"
        if watch(path / JOIN_MARKER) is not None:
            return None, "join-pending"
        for file in (
            path / SPACE_FILE, path / LEGACY_JOURNAL, path / LEGACY_TREE, path / PENDING_FILE,
            path / "admission.json", path / DOCS_DIR, *document_paths(path, "meta"), *document_paths(path, "tree"),
        ):
            watch(file)
        try:
            store = FileStateStore.open_catalog_preview(path, require_docs=True, require_complete=True)
        except FileNotFoundError:
            return None, "owner-metadata-missing" if has_document_payload(path) else "space-incomplete"
        except (AttributeError, TypeError, ValueError):
            return None, "unreadable-catalog"
        try:
            try:
                space = _MembershipSpace(store, path, failed_files)
            except (AttributeError, TypeError, ValueError):
                return None, "unreadable-catalog"
            return read(space, space.spaces()[0]), None
        finally:
            store.close()


def offline_membership_catalogs(state_dir: Path) -> _MembershipCatalogs:
    """Open the catalog readers needed by migration status and authority pinning."""
    return _MembershipCatalogs(state_dir)
