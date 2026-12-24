# Decision record (W1E-2, 2026-11-21):
# - Preserves crash-resumable purge intent files and ancestor/top-level
#   (st_dev, st_ino) identity fences, while replacing the 14 hand-rolled dir_fd
#   + os.scandir calls with lstat & manysys.path_is_reparse verification plus
#   stdlib shutil.rmtree (safe fd-based deletion on POSIX, non-traversing link
#   and junction removal on Windows) and manysys.fsync_directory.
# - Package S (2026-11-25): resident replicas are gone with ``storage/replica*``,
#   so no replica authority is detached any more.  The ``state/orgfs/replica/
#   <space>`` directory is still fenced and removed: older versions may have
#   left it on disk (A5 report §5).
# - Package F5 (2026-11-25, D4b report §2 item 6, owner ruling (a)): a space
#   the startup scan refused for its layout answers ``ORGFS_LAYOUT_UNSUPPORTED``
#   with its data, like every other space lookup (design §2.7), instead of the
#   silent ``purged: false`` of an unknown space; its directory is left as is.
#   An unknown space keeps the no-op answer.
"""Crash-resumable, local-only removal of one OrgFS space replica."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
from typing import Iterable, Iterator, Mapping

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError, SpaceInfo
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import StateTree, new_client_id
from mobe.core.edge.adapters.storage.replicated_spaces.membership.authorship import row_author
from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_members, read_space
from mobe.core.edge.adapters.storage.replicated_spaces.membership.staged import parse_tree_row
from mobe.core.edge.adapters.storage.replicated_spaces.projection.checkout import make_checkout_writable
from mobe.core.edge.adapters.storage.replicated_spaces.state import FileStateStore, apply_stored_update
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import (
    DISCARD_PREFIX, DOCS_DIR, JOIN_MARKER, LAYOUT_VERSION, PENDING_FILE, REFUSED_PURGE_GUARD_PREFIX,
    REFUSED_PURGE_REASONS, SPACE_FILE, has_document_payload, read_space_json, temp_path,
)
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blobs import BlobError
from mobe.core.edge.adapters.storage.replicated_spaces.storage.vocabulary import StoreError
from mobe.kernel import fsync_directory, ipc_errors, parse_user_uri, path_is_reparse


_SAFE_SPACE_ID = re.compile(r"^[A-Za-z0-9._:-]+$")
_SAFE_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_REFUSED_CATALOG_DIRS = frozenset({DOCS_DIR, "checkout"})
_REFUSED_CATALOG_FILES = frozenset({
    SPACE_FILE, "space.json.tmp", "admission.json", "admission.json.tmp",
    "meta.state", "meta.state.tmp", "meta.delta", "tree.state", "tree.state.tmp", "tree.delta",
})
_JOIN_TEMP_NAME = re.compile(rf"\.{re.escape(JOIN_MARKER)}\.[a-z0-9_]{{8}}\.tmp")
_PURGE_REFUSAL_MESSAGES = {
    "local-tree-author": "This device holds changes you made in this space, so it cannot be purged.",
    "unknown-tree-author": "This device cannot tell who made some of the changes in this space, so it cannot be purged.",
    "unreadable-purge-tree": "The file list of this space cannot be read on this device, so it cannot be purged.",
    "unreadable-purge-metadata": "The details of this space cannot be read on this device, so it cannot be purged.",
    "local-content": "This device holds content for this space, so it cannot be purged.",
    "pending-write": "This device has unfinished changes in this space, so it cannot be purged.",
    "conflicting-purge-metadata": "The owner of this space cannot be confirmed on this device, so it cannot be purged.",
    "unreadable-purge-content": "This device cannot check whether it holds content for this space, so it cannot be purged.",
    "unreadable-acl-binding": "This device cannot check whether an organization still uses this space, so it cannot be purged.",
    "refusal-no-longer-matches": (
        "This space changed after the daemon started, so it cannot be purged. Restart the daemon and check it again."
    ),
}


@dataclass(frozen=True, slots=True)
class _DirectoryIdentity:
    device: int
    inode: int


@dataclass(slots=True)
class _DeletionFence:
    path: Path
    ancestors: tuple[tuple[Path, _DirectoryIdentity], ...]
    target_identity: _DirectoryIdentity | None

    def close(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class _PurgeTarget:
    identity: _DirectoryIdentity
    changed_at_ns: int


@dataclass(frozen=True, slots=True)
class _SpacePurgeIntent:
    state: str
    cleanup_digests: tuple[str, ...] = ()
    refused_reason: str | None = None
    retirement: tuple[_PurgeTarget | None, _PurgeTarget | None] | None = None


def _decode_retirement(value: object) -> tuple[_PurgeTarget | None, _PurgeTarget | None]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("invalid purge retirement")
    identities = []
    for item in value:
        if item is None:
            identities.append(None)
        elif isinstance(item, list) and len(item) == 3 and all(type(part) is int for part in item):
            device, inode, changed_at_ns = item
            identities.append(_PurgeTarget(_DirectoryIdentity(device, inode), changed_at_ns))
        else:
            raise ValueError("invalid purge directory identity")
    return identities[0], identities[1]


class RuntimeSpacePurge:
    """Detach every live owner before deleting one fenced local space tree."""

    def _intent_directory(self) -> Path:
        return self.state_dir / "orgfs" / "purge-intents"

    def _intent_path(self, space_id: str) -> Path:
        self._validate_space_id(space_id)
        return self._intent_directory() / f"{space_id}.json"

    @staticmethod
    def _validate_space_id(space_id: str) -> None:
        if (
            not isinstance(space_id, str)
            or not space_id
            or space_id in {".", ".."}
            or _SAFE_SPACE_ID.fullmatch(space_id) is None
        ):
            raise OrgFsError(
                "unsafe-space-path",
                {"spaceId": str(space_id), "reason": "invalid-space-id"},
            )

    def _fenced_space_path(self, root: Path, space_id: str) -> Path:
        self._validate_space_id(space_id)
        return root / space_id

    def _space_storage_paths(self, space_id: str) -> tuple[Path, Path]:
        return (
            self._fenced_space_path(
                self.state_dir / "orgfs" / "spaces", space_id
            ),
            self._fenced_space_path(
                self.state_dir / "orgfs" / "replica", space_id
            ),
        )

    @staticmethod
    def _fsync_directory(path: Path) -> None:
        fsync_directory(path)

    def _write_space_purge_intent(self, space_id: str, state: str, refused_reason: str | None = None) -> None:
        self._save_space_purge_intent(space_id, _SpacePurgeIntent(state, refused_reason=refused_reason))

    def _refused_purge_guard_path(self, space_id: str) -> Path:
        return self._space_storage_paths(space_id)[0].with_name(f"{REFUSED_PURGE_GUARD_PREFIX}{space_id}")

    def _install_refused_purge_guard(self, space_id: str) -> None:
        """Fence older startup, which can independently discard an ownerless catalog."""
        guard = self._refused_purge_guard_path(space_id)
        guard.mkdir(mode=0o700, exist_ok=True)
        observed = guard.lstat()
        if not stat.S_ISDIR(observed.st_mode) or path_is_reparse(observed):
            raise OrgFsError("unsafe-space-path", {"spaceId": space_id, "reason": "unsafe-ancestry"})
        self._fsync_directory(guard.parent)

    def _clear_refused_purge_guard(self, space_id: str) -> None:
        guard = self._refused_purge_guard_path(space_id)
        try:
            guard.rmdir()
        except FileNotFoundError:
            return
        self._fsync_directory(guard.parent)

    def _save_space_purge_intent(self, space_id: str, intent: _SpacePurgeIntent) -> None:
        if intent.refused_reason is not None and intent.state == "prepared":
            self._install_refused_purge_guard(space_id)
        directory = self._intent_directory()
        directory.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{space_id}.", dir=directory
        )
        temporary = Path(temporary_name)
        fields = {
            "schemaVersion": 3 if intent.refused_reason is not None else 2,
            "spaceId": space_id,
            "state": intent.state,
            "cleanupDigests": intent.cleanup_digests,
        }
        if intent.refused_reason is not None:
            fields["refusedReason"] = intent.refused_reason
        if intent.retirement is not None:
            fields["retirement"] = [
                [target.identity.device, target.identity.inode, target.changed_at_ns] if target is not None else None
                for target in intent.retirement
            ]
        payload = json.dumps(
            fields,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self._intent_path(space_id))
            self._fsync_directory(directory)
        finally:
            temporary.unlink(missing_ok=True)

    def _read_space_purge_intent(
        self, space_id: str
    ) -> _SpacePurgeIntent | None:
        try:
            value = json.loads(self._intent_path(space_id).read_text("utf-8"))
        except (OSError, ValueError, json.JSONDecodeError, OrgFsError):
            return None
        if (
            not isinstance(value, dict)
            or value.get("spaceId") != space_id
        ):
            return None
        schema_version = value.get("schemaVersion")
        state = value.get("state")
        if state not in ("prepared", "detached") and not (schema_version == 3 and state == "retired"):
            return None
        if schema_version == 1:
            return _SpacePurgeIntent(state)
        cleanup_digests = value.get("cleanupDigests")
        refused_reason = value.get("refusedReason")
        if refused_reason is not None and (
            not isinstance(refused_reason, str) or refused_reason not in REFUSED_PURGE_REASONS
        ):
            return None
        if (
            schema_version not in (2, 3)
            or not isinstance(cleanup_digests, list)
            or any(
                not isinstance(digest, str)
                or _SAFE_DIGEST.fullmatch(digest) is None
                for digest in cleanup_digests
            )
        ):
            return None
        retirement = None
        if schema_version == 3:
            if refused_reason is None or (state == "prepared" and "retirement" in value):
                return None
            if state != "prepared":
                try:
                    retirement = _decode_retirement(value.get("retirement"))
                except ValueError:
                    return None
        return _SpacePurgeIntent(
            state, tuple(sorted(set(cleanup_digests))), refused_reason, retirement,
        )

    def _pending_space_purge_ids(self) -> tuple[str, ...]:
        directory = self._intent_directory()
        if not directory.is_dir() or directory.is_symlink():
            return ()
        pending: list[str] = []
        for path in sorted(directory.glob("*.json")):
            space_id = path.stem
            if self._read_space_purge_intent(space_id) is not None:
                pending.append(space_id)
        return tuple(pending)

    def _space_info(self, space_id: str) -> SpaceInfo | None:
        return next(
            (item for item in self.facade.spaces() if item.space_id == space_id),
            None,
        )

    def _record_deleted_org(self, org: str) -> None:
        self._validate_space_id(org)
        directory = self.state_dir / "orgfs" / "deleted-orgs"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{org}.json"
        if target.is_symlink():
            raise OrgFsError(
                "unsafe-space-path", {"spaceId": org, "reason": "symlink"}
            )
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{org}.", dir=directory)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(
                    json.dumps(
                        {"schemaVersion": 1, "org": org, "state": "deleted"},
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                )
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            self._fsync_directory(directory)
        finally:
            temporary.unlink(missing_ok=True)

    def _deleted_org_state(self, org: str) -> str | None:
        try:
            self._validate_space_id(org)
            target = self.state_dir / "orgfs" / "deleted-orgs" / f"{org}.json"
            if target.is_symlink():
                return None
            value = json.loads(target.read_text("utf-8"))
        except (OSError, ValueError, json.JSONDecodeError, OrgFsError):
            return None
        if (
            isinstance(value, dict)
            and value.get("schemaVersion") == 1
            and value.get("org") == org
            and value.get("state") == "deleted"
        ):
            return "deleted"
        return None

    def _validate_space_purge_policy(self, space_id: str, info: SpaceInfo) -> None:
        self._require_local_purge_owner(space_id, info.owner)
        self._validate_purge_members(space_id, (member.user for member in self.facade.members(space_id)))
        self._validate_purge_binding(space_id, self._space_binding_state(space_id))

    def _require_local_purge_owner(self, space_id: str, owner: object) -> None:
        if owner != self.author:
            raise OrgFsError(
                "space-purge-refused",
                {"spaceId": space_id, "reason": "not-local-owner"},
            )

    def _validate_purge_members(self, space_id: str, members: Iterable[str]) -> None:
        other_members = sorted(user for user in members if user != self.author)
        if other_members:
            raise OrgFsError(
                "space-purge-refused",
                {
                    "spaceId": space_id,
                    "reason": "other-members",
                    "members": other_members,
                },
            )

    def _validate_purge_binding(self, space_id: str, binding: object, *, record: bool = True) -> None:
        if binding is None:
            return
        if not isinstance(binding, Mapping):
            binding = {"org": "unknown", "state": "unknown"}
        org = str(binding.get("org", "unknown"))
        state = str(binding.get("state", "unknown"))
        if state != "deleted":
            raise OrgFsError(
                "space-purge-refused",
                {
                    "spaceId": space_id,
                    "org": org,
                    "state": state,
                    "reason": "org-not-deleted",
                },
            )
        if record:
            self._record_deleted_org(org)

    def _wait_for_space_lifecycle(self, space_id: str, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lifecycle_lock:
                authority = self._lifecycle_authority
                active = (
                    ()
                    if authority is None
                    else tuple(authority.commands.values())
                )
            if not any(
                getattr(command.operation, "space_id", None) == space_id
                for command in active
            ):
                return
            time.sleep(0.005)
        raise TimeoutError("orgfs space lifecycle did not detach")

    def _detach_space(self, space_id: str) -> None:
        self._wait_for_space_lifecycle(space_id)
        with self._checkout_lock:
            checkout = self._checkouts.pop(space_id, None)
        if checkout is not None and not checkout.close(timeout=5.0, remove_tree=True):
            raise TimeoutError("orgfs checkout did not detach")
        self._write_checkout_config()

        with self._resource_lock:
            creation = self._mesh_creations.get(space_id)
        if creation is not None and not creation.done.wait(5.0):
            raise TimeoutError("orgfs mesh creation did not detach")

        def save_node_digests() -> None:
            with self.facade._lock:
                if space_id not in self.facade._spaces:
                    return
                registry = self.facade._registries.get(space_id)
                unreadable = (
                    space_id in self.facade._refused_spaces
                    or registry is None or registry.broken or registry.suspect
                )
            if unreadable:
                self._log_unreadable_purge_projection(space_id, "unreadable-projection")
                return
            digests = self.facade.retained_blob_digests(space_id)
            if digests:
                self.blobs.queue_reclaims(None, digests)

        if not self.facade.detach_space(space_id, timeout=5.0, before_drop=save_node_digests):
            raise TimeoutError("orgfs facade did not detach")
        with self._resource_lock:
            mesh = self._meshes.pop(space_id, None)
        if mesh is not None:
            mesh.close(timeout=5.0)

        self._forget_device_index(space_id)
        with self._pending_announces_lock:
            self._holders.pop(space_id, None)
            self._known_holders.pop(space_id, None)
            self._edge_skipped_holdings = {
                item for item in self._edge_skipped_holdings if item[0] != space_id
            }

        store = self.stores.detach(space_id)
        if store is not None:
            store.close()
        self._forget_binding(space_id)
        self._request_announce()

    @staticmethod
    def _directory_identity(value: os.stat_result) -> _DirectoryIdentity:
        return _DirectoryIdentity(value.st_dev, value.st_ino)

    def _open_deletion_fence(self, path: Path, space_id: str, *, create_parent: bool = True) -> _DeletionFence:
        resolved_path = Path(os.path.abspath(path))
        parent = resolved_path.parent
        ancestor_paths = tuple(reversed((parent, *parent.parents)))
        ancestors: list[tuple[Path, _DirectoryIdentity]] = []
        try:
            for index, ancestor in enumerate(ancestor_paths):
                try:
                    observed = os.lstat(ancestor)
                except FileNotFoundError:
                    if not create_parent:
                        return _DeletionFence(resolved_path, tuple(ancestors), None)
                    if index != len(ancestor_paths) - 1:
                        raise
                    ancestor.mkdir(mode=0o700)
                    self._fsync_directory(ancestor.parent)
                    observed = os.lstat(ancestor)
                if (
                    stat.S_ISLNK(observed.st_mode)
                    or path_is_reparse(observed)
                    or not stat.S_ISDIR(observed.st_mode)
                ):
                    raise OSError("purge ancestor is not a real directory")
                ancestors.append((ancestor, self._directory_identity(observed)))
            try:
                target = os.lstat(resolved_path)
            except FileNotFoundError:
                target_identity = None
            else:
                if (
                    stat.S_ISLNK(target.st_mode)
                    or path_is_reparse(target)
                    or not stat.S_ISDIR(target.st_mode)
                ):
                    raise OSError("purge target is not a directory")
                target_identity = self._directory_identity(target)
        except OSError as error:
            raise OrgFsError(
                "unsafe-space-path",
                {"spaceId": space_id, "reason": "unsafe-ancestry"},
            ) from error
        return _DeletionFence(
            resolved_path,
            tuple(ancestors),
            target_identity,
        )

    def _space_storage_fences(
        self, space_id: str, *, create_parent: bool = True,
    ) -> tuple[_DeletionFence, _DeletionFence]:
        fences: list[_DeletionFence] = []
        try:
            for path in self._space_storage_paths(space_id):
                fences.append(self._open_deletion_fence(path, space_id, create_parent=create_parent))
        except Exception:
            for fence in reversed(fences):
                fence.close()
            raise
        return fences[0], fences[1]

    def _validate_space_storage_paths(self, space_id: str, *, create_parents: bool = True) -> None:
        fences = self._space_storage_fences(space_id, create_parent=create_parents)
        for fence in reversed(fences):
            fence.close()

    def _verified_deletion_target(
        self, fence: _DeletionFence, space_id: str
    ) -> Path | None:
        try:
            for ancestor, expected in fence.ancestors:
                observed = os.lstat(ancestor)
                if (
                    stat.S_ISLNK(observed.st_mode)
                    or path_is_reparse(observed)
                    or not stat.S_ISDIR(observed.st_mode)
                    or self._directory_identity(observed) != expected
                ):
                    raise OSError("directory identity changed")
            try:
                target = os.lstat(fence.path)
            except FileNotFoundError:
                if fence.target_identity is None:
                    return None
                raise OSError("purge target disappeared") from None
            if (
                fence.target_identity is None
                or stat.S_ISLNK(target.st_mode)
                or path_is_reparse(target)
                or not stat.S_ISDIR(target.st_mode)
                or self._directory_identity(target) != fence.target_identity
            ):
                raise OSError("purge target identity changed")
            return fence.path
        except OSError as error:
            raise OrgFsError(
                "unsafe-space-path",
                {"spaceId": space_id, "reason": "path-identity-changed"},
            ) from error

    @staticmethod
    def _retired_space_path(path: Path) -> Path:
        return path.with_name(f"{DISCARD_PREFIX}{path.name}")

    def _retire_space_directory(self, fence: _DeletionFence, space_id: str) -> _DeletionFence:
        retired = self._retired_space_path(fence.path)
        self._verified_deletion_target(replace(fence, path=retired, target_identity=None), space_id)
        source = self._verified_deletion_target(fence, space_id)
        if source is not None:
            os.replace(source, retired)
            self._fsync_directory(retired.parent)
        return replace(fence, path=retired)

    def _purge_target(self, path: Path) -> _PurgeTarget | None:
        try:
            observed = path.lstat()
        except FileNotFoundError:
            return None
        return _PurgeTarget(self._directory_identity(observed), observed.st_ctime_ns)

    def _capture_purge_target(self, fence: _DeletionFence, space_id: str) -> _PurgeTarget | None:
        path = self._verified_deletion_target(fence, space_id)
        if path is None:
            return None
        target = self._purge_target(path)
        if target is None or target.identity != fence.target_identity:
            raise OrgFsError("unsafe-space-path", {"spaceId": space_id, "reason": "path-identity-changed"})
        return target

    def _remove_fenced_tree(
        self, fence: _DeletionFence, space_id: str, *, has_checkout: bool = False, empty_only: bool = False,
    ) -> None:
        verified = self._verified_deletion_target(fence, space_id)
        if verified is None:
            return
        try:
            if empty_only:
                verified.rmdir()
            else:
                if has_checkout:
                    make_checkout_writable(verified / "checkout")
                shutil.rmtree(verified)
            self._fsync_directory(verified.parent)
        except OSError as error:
            raise OrgFsError(
                "unsafe-space-path",
                {"spaceId": space_id, "reason": "deletion-race"},
            ) from error

    def _delete_space_storage(
        self,
        space_id: str,
        fences: tuple[_DeletionFence, _DeletionFence],
        digests: tuple[str, ...],
    ) -> None:
        for fence in fences:
            self._remove_fenced_tree(fence, space_id)
        self.blobs.queue_reclaims(space_id, digests)

    def _space_purge_readback(self, space_id: str) -> None:
        space_path, replica_path = self._space_storage_paths(space_id)
        with self._resource_lock:
            registered = (
                space_id in self._meshes
                or space_id in self._mesh_creations
            )
        with self._checkout_lock:
            registered = registered or space_id in self._checkouts
        if (
            self._space_info(space_id) is not None
            or space_id in self.stores
            or registered
            or space_path.exists()
            or replica_path.exists()
        ):
            raise RuntimeError("orgfs space purge readback found local residue")

    def _log_unreadable_purge_projection(self, space_id: str, reason: str) -> None:
        self._log("warn", "orgfs.space-purge.projection-unreadable", spaceId=space_id, reason=reason)

    def _load_purge_projection(self, space_id: str) -> None:
        """Recover node candidates on prepared replay when the target is readable."""
        try:
            self.facade._load_space(space_id)
        except OrgFsError as error:
            with self.facade._lock:
                refused = space_id in self.facade._refused_spaces
            unusable = error.details.get("reason") in (
                "undecodable-update", "invalid-admission-record", "join-incomplete",
            )
            if error.code not in {"unknown-space", ipc_errors.ORGFS_LAYOUT_UNSUPPORTED, ipc_errors.ORGFS_CONTENT_PENDING} and not (
                error.code == "unavailable" and (refused or unusable)
            ):
                raise
            self._log_unreadable_purge_projection(space_id, error.code)
        except (OSError, RuntimeError, ValueError) as error:
            self._log_unreadable_purge_projection(space_id, getattr(error, "code", type(error).__name__))

    @staticmethod
    def _purge_refusal(space_id: str, reason: str) -> OrgFsError:
        return OrgFsError("space-purge-refused", {
            "spaceId": space_id, "reason": reason, "message": _PURGE_REFUSAL_MESSAGES[reason],
        })

    def _validate_refused_tree(self, space_id: str, path: Path, reason: str) -> bool:
        """Validate every row and return whether the tree has any rows."""
        try:
            update = FileStateStore.preview_purge_document(path, "tree", refusal=reason)
            tree = StateTree(client_id=new_client_id())
            if update is not None:
                apply_stored_update(tree.doc, update)
            rows = [parse_tree_row(value) for value in tree.nodes.values()]
            if any(row is None for row in rows) or any(parse_tree_row(move) is None for move in tree.moves):
                raise ValueError("unreadable tree entry")
        except (OSError, StoreError, TypeError, ValueError) as error:
            raise self._purge_refusal(space_id, "unreadable-purge-tree") from error
        authors = {parse_user_uri(row_author(row) or "") for row in rows if row is not None}
        local = parse_user_uri(self.author) if isinstance(self.author, str) else None
        if local is None or None in authors:
            raise self._purge_refusal(space_id, "unknown-tree-author")
        if local in authors:
            raise self._purge_refusal(space_id, "local-tree-author")
        digests = {digest for row in rows if row is not None and isinstance(digest := row.get("blob_hash"), str) and digest}
        try:
            has_blobs = self.blobs.references(space_id) or any(self.blobs.contains(digest) for digest in sorted(digests))
        except (BlobError, OSError, ValueError) as error:
            raise self._purge_refusal(space_id, "unreadable-purge-content") from error
        if has_blobs:
            raise self._purge_refusal(space_id, "local-content")
        return bool(rows)

    def _validate_refused_storage_entries(self, space_id: str, path: Path) -> None:
        try:
            for entry in path.iterdir():
                if entry.name in {PENDING_FILE, temp_path(path / PENDING_FILE).name}:
                    raise self._purge_refusal(space_id, "pending-write")
                observed = entry.lstat()
                if entry.name in _REFUSED_CATALOG_DIRS:
                    if not stat.S_ISDIR(observed.st_mode) or path_is_reparse(observed):
                        reason = "local-content" if entry.name == DOCS_DIR else "unreadable-purge-content"
                        raise self._purge_refusal(space_id, reason)
                elif (
                    not stat.S_ISREG(observed.st_mode) or path_is_reparse(observed)
                    or (entry.name not in _REFUSED_CATALOG_FILES and not _JOIN_TEMP_NAME.fullmatch(entry.name))
                ):
                    raise self._purge_refusal(space_id, "unreadable-purge-content")
            if has_document_payload(path):
                raise self._purge_refusal(space_id, "local-content")
            layout = read_space_json(path)
            if isinstance(layout, dict) and "layoutVersion" in layout:
                version = layout["layoutVersion"]
                if type(version) is not int or version != LAYOUT_VERSION:
                    raise self._purge_refusal(space_id, "unreadable-purge-content")
            replica = self._space_storage_paths(space_id)[1]
            try:
                observed = replica.lstat()
            except FileNotFoundError:
                return
            if not stat.S_ISDIR(observed.st_mode) or path_is_reparse(observed) or next(replica.iterdir(), None) is not None:
                raise self._purge_refusal(space_id, "unreadable-purge-content")
        except OSError as error:
            raise self._purge_refusal(space_id, "unreadable-purge-content") from error

    def _validate_refused_purge_catalog(self, space_id: str, path: Path, reason: str) -> object:
        self._check_fresh_join(space_id)
        if self._kept_join_marker(space_id).exists(follow_symlinks=False):
            raise self._kept_join_refusal(space_id)
        self._validate_refused_storage_entries(space_id, path)
        try:
            meta = self._preview_space_meta(path, refusal=reason, require_complete=True)
            raw = read_space(meta)
            members = read_members(meta)
        except (OSError, StoreError, TypeError, ValueError) as error:
            raise self._purge_refusal(space_id, "unreadable-purge-metadata") from error
        owner = raw.get("owner")
        if raw.get("spaceId", space_id) != space_id or (reason == "owner-metadata-missing" and owner not in (None, "")):
            raise self._purge_refusal(space_id, "refusal-no-longer-matches")
        if not self._validate_refused_tree(space_id, path, reason):
            self._require_local_purge_owner(space_id, owner)
            self._validate_purge_members(space_id, members)
        elif owner not in (None, ""):
            owner_user = parse_user_uri(owner) if isinstance(owner, str) else None
            if owner_user is None or owner_user == parse_user_uri(self.author):
                raise self._purge_refusal(space_id, "conflicting-purge-metadata")
        return raw.get("name")

    @contextmanager
    def _withdraw_on_refusal(self, space_id: str) -> Iterator[None]:
        try:
            yield
        except OrgFsError:
            intent = self._read_space_purge_intent(space_id)
            if intent is not None and intent.cleanup_digests:
                self.blobs.queue_reclaims(None, intent.cleanup_digests)
            path = self._intent_path(space_id)
            path.unlink(missing_ok=True)
            with self._resource_lock:
                self._purging_spaces.discard(space_id)
            with self.facade._lock:
                self.facade._detached_spaces.discard(space_id)
            self._fsync_directory(path.parent)
            raise

    @contextmanager
    def _lock_refused_purge_catalogs(self, space_id: str, *, withdraw: bool = False) -> Iterator[frozenset[str]]:
        """Under the purge lock, try space locks in UUID order without waiting on a join."""
        with self._resource_lock:
            purging = tuple(self._purging_spaces)
        candidates = {
            sid for sid in purging
            if (intent := self._read_space_purge_intent(sid)) is not None and intent.refused_reason is not None
        }
        with self.facade._lock:
            candidates.update(
                sid for sid, (_, details) in self.facade._refused_spaces.items()
                if details.get("reason") in REFUSED_PURGE_REASONS
            )
            candidates.difference_update(self.facade._spaces)
        candidates.add(space_id)
        locks = {sid: self.facade._space_lock(sid) for sid in sorted(candidates)}
        with ExitStack() as stack:
            with self._withdraw_on_refusal(space_id) if withdraw else nullcontext():
                for lock in locks.values():
                    if not lock.acquire(blocking=False):
                        raise self._purge_refusal(space_id, "unreadable-acl-binding")
                    stack.callback(lock.release)
                with self.facade._lock:
                    if any(self.facade._space_locks.get(sid) is not lock for sid, lock in locks.items()):
                        raise self._purge_refusal(space_id, "unreadable-acl-binding")
            yield frozenset(candidates)

    def _check_fenced_refused_purge(
        self, space_id: str, fence: _DeletionFence, reason: str, locked: frozenset[str],
    ) -> bool:
        path = self._verified_deletion_target(fence, space_id)
        if path is None:
            return False
        name = self._validate_refused_purge_catalog(space_id, path, reason)
        self._validate_refused_purge_orgs(space_id, name, locked)
        return True

    def _resume_refused_removal(
        self, space_id: str, intent: _SpacePurgeIntent, locked: frozenset[str],
        fences: tuple[_DeletionFence, _DeletionFence] | None,
    ) -> bool:
        """The fenced catalog's rename authorizes replay without its contents."""
        assert intent.retirement is not None and intent.refused_reason is not None
        paths = self._space_storage_paths(space_id)
        retired = [self._open_deletion_fence(self._retired_space_path(path), space_id) for path in paths]
        for fence, expected in zip(retired, intent.retirement, strict=True):
            if fence.target_identity is not None and (expected is None or fence.target_identity != expected.identity):
                raise OrgFsError("unsafe-space-path", {"spaceId": space_id, "reason": "path-identity-changed"})
        self._fsync_directory(self._intent_directory())
        if intent.state != "retired":
            self._retire_refused_storage(space_id, intent, locked, paths, fences, retired)
            for fence in retired:
                self._fsync_directory(fence.path.parent)
            self._save_space_purge_intent(space_id, replace(intent, state="retired"))
        for fence in retired:
            self._fsync_directory(fence.path.parent)
        self._remove_fenced_tree(retired[1], space_id, empty_only=True)
        self._remove_fenced_tree(retired[0], space_id, has_checkout=True)
        replacement = any(path.exists(follow_symlinks=False) for path in paths)
        self.blobs.queue_reclaims(None if replacement else space_id, intent.cleanup_digests)
        return replacement

    def _retire_refused_storage(
        self, space_id: str, intent: _SpacePurgeIntent, locked: frozenset[str], paths: tuple[Path, Path],
        fences: tuple[_DeletionFence, _DeletionFence] | None, retired: list[_DeletionFence],
    ) -> None:
        assert intent.retirement is not None and intent.refused_reason is not None
        space_target, replica_target = intent.retirement
        if retired[0].target_identity is None and space_target is not None:
            observed = self._purge_target(paths[0])
            if observed is not None and observed.identity == space_target.identity:
                with self._withdraw_on_refusal(space_id):
                    live = fences[0] if fences is not None else self._open_deletion_fence(paths[0], space_id)
                    live = replace(live, target_identity=space_target.identity)
                    self._check_fenced_refused_purge(space_id, live, intent.refused_reason, locked)
                    if observed != space_target or self._purge_target(paths[0]) != space_target:
                        raise self._purge_refusal(space_id, "refusal-no-longer-matches")
                retired[0] = self._retire_space_directory(live, space_id)
        if (
            retired[0].target_identity is not None
            and retired[1].target_identity is None and replica_target is not None
            and self._purge_target(paths[1]) == replica_target
        ):
            live = fences[1] if fences is not None else self._open_deletion_fence(paths[1], space_id)
            retired[1] = self._retire_space_directory(replace(live, target_identity=replica_target.identity), space_id)

    def _prepare_space_purge_removal(
        self, space_id: str, intent: _SpacePurgeIntent, fences: tuple[_DeletionFence, _DeletionFence],
        *, replay: bool,
    ) -> _SpacePurgeIntent:
        reason = intent.refused_reason
        if intent.state != "detached":
            if reason is None:
                path = self._verified_deletion_target(fences[0], space_id)
                with self.facade._lock:
                    needs_load = space_id not in self.facade._spaces and space_id not in self.facade._detached_spaces
                if needs_load and path is not None:
                    self._load_purge_projection(space_id)
            else:
                with self._withdraw_on_refusal(space_id):
                    if replay:
                        with self._lock_refused_purge_catalogs(space_id) as locked:
                            self._check_fenced_refused_purge(space_id, fences[0], reason, locked)
                    else:
                        self._verified_deletion_target(fences[0], space_id)
            self._detach_space(space_id)
        if intent.cleanup_digests:
            self.blobs.queue_reclaims(None, intent.cleanup_digests)
        digests = tuple(sorted({digest for _space, digest, _reason in self.blobs.references(space_id)}))
        if reason is None:
            self._write_space_purge_intent(space_id, "detached")
            return _SpacePurgeIntent("detached", digests)
        with self._withdraw_on_refusal(space_id):
            space_target, replica_target = (self._capture_purge_target(fence, space_id) for fence in fences)
        return _SpacePurgeIntent("detached", digests, reason, (space_target, replica_target))

    def _finish_space_purge(
        self, space_id: str, intent_state: _SpacePurgeIntent,
        fences: tuple[_DeletionFence, _DeletionFence] | None = None,
    ) -> None:
        replay = fences is None
        staging = intent_state.retirement is None
        if staging:
            self._guard_pending_discard(space_id)
            fences = fences or self._space_storage_fences(space_id)
        with self._resource_lock:
            self._purging_spaces.add(space_id)
        replacement = False
        try:
            if staging:
                assert fences is not None
                if replay and intent_state.refused_reason is not None:
                    intent_state = replace(intent_state, state="prepared")
                    self._save_space_purge_intent(space_id, intent_state)
                intent_state = self._prepare_space_purge_removal(space_id, intent_state, fences, replay=replay)
            if intent_state.refused_reason is None:
                assert fences is not None
                self._delete_space_storage(space_id, fences, intent_state.cleanup_digests)
            else:
                with self._lock_refused_purge_catalogs(space_id, withdraw=staging) as locked:
                    if staging:
                        self._save_space_purge_intent(space_id, intent_state)
                    replacement = self._resume_refused_removal(space_id, intent_state, locked, fences)
        finally:
            if replay and fences is not None:
                for fence in reversed(fences):
                    fence.close()
        if not replacement:
            self._space_purge_readback(space_id)
            if intent_state.refused_reason is not None:
                self._clear_refused_purge_guard(space_id)
        intent_path = self._intent_path(space_id)
        intent_path.unlink(missing_ok=True)
        if intent_path.parent.is_dir():
            self._fsync_directory(intent_path.parent)
        if intent_state.refused_reason is not None:
            if not replacement:
                with self.facade._lock:
                    refusal = self.facade._refused_spaces.get(space_id)
                    if refusal is not None and refusal[1].get("reason") == intent_state.refused_reason:
                        del self.facade._refused_spaces[space_id]
            with self._resource_lock:
                self._purging_spaces.discard(space_id)
        self._retry_blob_reclaims()

    def _resume_space_purges(self) -> frozenset[str]:
        completed = set()
        for space_id in self._pending_space_purge_ids():
            try:
                intent_state = self._read_space_purge_intent(space_id)
                intent_state = self._defer_departure_acl(space_id, intent_state)
                if intent_state is not None:
                    with self._space_purge_lock:
                        self._finish_space_purge(space_id, intent_state)
                    completed.add(space_id)
            except Exception as error:
                if self.logger is not None:
                    fields = {"reason": error.details["reason"]} if isinstance(error, OrgFsError) and "reason" in error.details else {}
                    self.logger(
                        "error",
                        "orgfs.space-purge.resume-failed",
                        spaceId=space_id,
                        detail=str(error),
                        **fields,
                    )
        return frozenset(completed)

    def _discard_member_replica(self, space_id: str) -> None:
        """Use the deletion fence after member departure has validated the binding."""
        intent = self._read_space_purge_intent(space_id)
        if intent is None:
            if self._space_info(space_id) is None:
                self._raise_unloaded_purge_refusal(space_id)
                self._space_purge_readback(space_id)
                return
            self._validate_space_storage_paths(space_id)
            self._write_space_purge_intent(space_id, "prepared")
            intent = _SpacePurgeIntent("prepared")
        self._finish_space_purge(space_id, intent)

    def purge_space(self, space_id: str) -> dict[str, object]:
        """Remove one local replica without emitting a replicated delete."""
        try:
            with self._space_purge_lock:
                return self._purge_space(space_id)
        except OrgFsError as error:
            if error.code == "space-purge-refused":
                self._log("warn", "orgfs.space-purge.refused", spaceId=space_id, reason=error.details.get("reason"))
            raise

    def _purge_space(self, space_id: str) -> dict[str, object]:
        self._validate_space_id(space_id)
        intent_state = self._read_space_purge_intent(space_id)
        if intent_state is not None:
            return self._run_space_purge(space_id, intent_state)
        info = self._space_info(space_id)
        if info is not None:
            self._validate_space_storage_paths(space_id)
            self._validate_space_purge_policy(space_id, info)
            self._write_space_purge_intent(space_id, "prepared")
            return self._run_space_purge(space_id, _SpacePurgeIntent("prepared"))

        with self.facade._lock:
            refusal = self.facade._refused_spaces.get(space_id)
        reason = refusal[1].get("reason") if refusal is not None else None
        if not isinstance(reason, str) or reason not in REFUSED_PURGE_REASONS:
            self._raise_unloaded_purge_refusal(space_id)
            return {"spaceId": space_id, "purged": False, "localOnly": True}
        self._guard_pending_discard(space_id)
        fences = self._space_storage_fences(space_id)
        try:
            with self._lock_refused_purge_catalogs(space_id) as locked:
                if not self._check_fenced_refused_purge(space_id, fences[0], reason, locked):
                    self._raise_unloaded_purge_refusal(space_id)
                    return {"spaceId": space_id, "purged": False, "localOnly": True}
                self._write_space_purge_intent(space_id, "prepared", reason)
            return self._run_space_purge(space_id, _SpacePurgeIntent("prepared", refused_reason=reason), fences)
        finally:
            for fence in reversed(fences):
                fence.close()

    def _run_space_purge(
        self, space_id: str, intent: _SpacePurgeIntent,
        fences: tuple[_DeletionFence, _DeletionFence] | None = None,
    ) -> dict[str, object]:
        try:
            self._finish_space_purge(space_id, intent, fences)
        except OrgFsError:
            raise
        except Exception as error:
            raise OrgFsError(
                "space-purge-incomplete",
                {"spaceId": space_id, "resumable": True, "message": str(error)},
            ) from error
        return {"spaceId": space_id, "purged": True, "localOnly": True}
