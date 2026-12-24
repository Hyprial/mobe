# Decision record (phase D, package D2, 2026-11-25):
# - Design §9 "dual host" / plan §3.3: the state runtime composes the new
#   mixins in front of the retained runtime mixins and owns a ``LocalOrgFs``
#   over one ``FileStateStore`` per space.
# - Package S (2026-11-25): the journal runtime is deleted and this class took
#   over the public name ``OrgFsRuntime`` (``orgfs/runtime.py`` re-exports
#   it); the content mixin of the journal runtime is gone.
# - The facade's ``mesh`` is this runtime (as in the legacy assembly), so
#   ``facade.join`` reaches the runtime's join.
# - Startup (design §2.3, §2.7, §9 R6): classify ``spaces/``; refuse a space
#   whose layout the store rejects (``ORGFS_LAYOUT_UNSUPPORTED``, recorded on
#   the facade so its requests carry the reason) and keep the others; delete
#   an unfinished creation or join through the local purge's deletion fence;
#   ``load_space`` reads meta and tree only.  A scan that raises (a directory
#   not named by a UUID) closes what the constructor already opened.
# - Close (D1 report §11, design §9 R15): fence admissions, drain the
#   lifecycle, checkouts and directory ingress as before, publish the empty
#   announce with ``"protocol": 3``, retire the node's query handlers and wait
#   for the requests in progress, drain the publication queues, close every
#   ``SpaceSync`` (after which no host call happens), then the facade's
#   effects (which close the stores), the blob authority and the actor host.
# - F1 (design, node gate ruling): the optional ``device_owner_hint`` is the
#   assembly's bootstrap source for the node gate; ``bind_device_owner_hint``
#   sets it after construction for an assembly that builds the runtime class
#   chosen by the rehearsal switch.
# - Package F6 (R3-8): a refused space records the store's explanation (with
#   the migration guide) as the error ``message``, so every later lookup
#   says why and where to look, not only the code.
# - Package F8b: ``_join_locks`` holds one ``_JoinLock`` (lock and user
#   count) per space with a join running or waiting; ``sync.py`` drops the
#   entry with its last user.
# - 2026-12-13 (off-turn abandon_join): ``_discard_space_directory`` refuses to
#   detach or remove a space directory while an abandoned join's space-state
#   owner is still running, preventing any alternate cleanup path from deleting
#   storage before the owner drains and stops.
"""``OrgFsRuntime``: the OrgFS runtime over the state store and protocol 3 sync."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
import stat
import threading
from threading import Lock, RLock
import time
from typing import TYPE_CHECKING, Any

from pycrdt import Doc

from mobe.error.codes import ORG_ALREADY_DELETED
from mobe.kernel import ActorCell, EffectRequest, ipc_errors, release_off_turn

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError, SpaceInfo
from mobe.core.edge.adapters.storage.replicated_spaces.membership.policy import read_members, read_space
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator.registry import StateTree, new_client_id
from mobe.core.runtime.ports import PathRules, SpaceAdmissionSnapshot
from mobe.core.edge.adapters.storage.replicated_spaces.membership.snapshot import decode_snapshot
from mobe.core.edge.adapters.storage.replicated_spaces.composition.checkout import RuntimeCheckout
from mobe.core.edge.adapters.storage.replicated_spaces.composition.directory import RuntimeDirectory
from mobe.core.edge.adapters.storage.replicated_spaces.composition.lifecycle import RuntimeLifecycle
from mobe.core.edge.adapters.storage.replicated_spaces.composition.member_departure import RuntimeMemberDeparture
from mobe.core.edge.adapters.storage.replicated_spaces.composition.space_purge import RuntimeSpacePurge
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.content import StateContent
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.reclaims import RuntimeBlobReclaims
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.stores import (
    DISCARD_PREFIX,
    KEPT_JOIN_PREFIX,
    ScanEntry,
    StateStoreRegistry,
    classify_spaces,
    unfinished_join_message,
)
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state.sync import StateLifecycle, _JoinLock, _join_incomplete
from mobe.core.edge.adapters.storage.replicated_spaces.composition.binding import RuntimeBinding, WindowTimer
from mobe.core.edge.adapters.storage.replicated_spaces.composition.node_queries import RuntimeNodeQueries
from mobe.core.edge.adapters.storage.replicated_spaces.composition.vocabulary import (
    OrgFsActorHostCustody,
    _CheckoutTicket,
    _DirectoryEffectBatch,
    _LifecycleAuthority,
    _MeshCreation,
)
from mobe.core.edge.adapters.storage.replicated_spaces.document.coordinator import LocalOrgFs
from mobe.core.edge.adapters.storage.replicated_spaces.instrumentation import AnnounceInstrumentation
from mobe.core.edge.adapters.storage.replicated_spaces.network.supplier_health import SupplierSyncHealth
from mobe.core.edge.adapters.storage.replicated_spaces.projection.checkout_authority import CheckoutAuthority
from mobe.core.edge.adapters.storage.replicated_spaces.state import (
    FileStateStore, StateStore, apply_stored_update, has_document_payload, is_space_directory_name, space_directory_kind,
)
from mobe.core.edge.adapters.storage.replicated_spaces.state.layout import (
    PENDING_FILE, REFUSED_PURGE_GUARD_PREFIX, REFUSED_PURGE_REASONS, document_paths, temp_path,
)
from mobe.core.edge.adapters.storage.replicated_spaces.storage.blob_authority import BlobAuthority, KnownSpaceInventory
from mobe.core.edge.adapters.storage.replicated_spaces.storage.vocabulary import StoreError
from mobe.core.edge.adapters.storage.replicated_spaces.sync.space import announce_payload
from mobe.core.runtime.ports.interface import KeySpace, Registration, TransportSession

if TYPE_CHECKING:
    from mobe.kernel import ActorHost, EffectLane

CLOSE_TIMEOUT_SECONDS = 5.0


def _purge_metadata_absent(path: Path) -> bool:
    for file in document_paths(path, "meta"):
        try:
            file.lstat()
        except FileNotFoundError:
            continue
        return False
    return True


class OrgFsRuntime(
    AnnounceInstrumentation,
    StateLifecycle,
    StateContent,
    RuntimeDirectory,
    RuntimeBinding,
    RuntimeNodeQueries,
    RuntimeLifecycle,
    RuntimeCheckout,
    RuntimeSpacePurge,
    RuntimeMemberDeparture,
    RuntimeBlobReclaims,
):
    """Own all OrgFS resources of one daemon generation on the state store."""

    def __init__(
        self,
        state_dir: Path,
        *,
        node_id: str,
        author: str,
        actor: str | None = None,
        logger: Callable[..., None] | None = None,
        owner_notifier: Callable[[str, str, dict[str, object]], None] | None = None,
        excluded_orgs: Callable[[], frozenset[str]] | None = None,
        space_binding_state: Callable[[str], Mapping[str, object] | None] | None = None,
        deleted_org_document: Callable[[Callable[[str], str]], bool] | None = None,
        announce_instrumentation_enabled: bool = False,
        actor_host: ActorHost | None = None,
        actor_host_factory: Callable[[], Any] | None = None,
        device_owner_hint: Callable[[str], str | None] | None = None,
        on_remote_document: Callable[[str], None] | None = None,
        scheduler: WindowTimer | None = None,
        path_rules: PathRules | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.node_id = node_id
        self.author = author
        self.actor = actor
        self.logger = logger
        self._announce_instrumentation_enabled = announce_instrumentation_enabled
        self.owner_notifier = owner_notifier
        self._device_owner_hint = device_owner_hint
        self._catalog_retries: dict[str, tuple[int, float]] = {}
        self._join_locks: dict[str, _JoinLock] = {}
        self._join_locks_guard = Lock()
        self._excluded_orgs = excluded_orgs or (lambda: frozenset())
        self._space_binding_state = space_binding_state or (lambda _space_id: None)
        self._deleted_org_document = deleted_org_document or (lambda _read: False)
        self._actor_hosts = OrgFsActorHostCustody(
            actor_host, host_factory=actor_host_factory
        )
        self.blobs = BlobAuthority(self.state_dir, actor_host=self._actor_hosts.host)
        self._known_spaces = KnownSpaceInventory()
        self.stores = StateStoreRegistry()
        self._spaces_root = self.state_dir / "orgfs" / "spaces"
        self.facade = LocalOrgFs(
            author=author,
            actor=actor,
            node_id=node_id,
            blobs=self.blobs,
            store_factory=self._open_store,
            store_discard=self._discard_space_directory,
            prepare_create_store=self._prepare_create_store,
            open_create_preview=self._open_create_preview,
            close_unloaded_store=self._close_unloaded_store,
            create_guard=self._guard_create_space,
            actor_host=self._actor_hosts.host,
            logger=logger,
            on_remote_document=on_remote_document,
            path_rules=path_rules,
        )
        self.facade.mesh = self
        self.facade.space_room = self
        self.facade._before_space_load = self._check_space_load
        self._resource_lock = RLock()
        self._init_binding(scheduler)
        self._init_node_queries()
        self._closing = False
        self._closed = False
        self._closed_event = threading.Event()
        self._close_lock = Lock()
        self._checkouts: dict[str, CheckoutAuthority] = {}
        self._checkout_lock = Lock()
        self._checkout_config_lock = Lock()
        self._checkout_closing = False
        self._checkout_idle = threading.Condition(self._checkout_lock)
        self._checkout_queues: dict[str, list[_CheckoutTicket]] = {}
        self._checkout_config = self.state_dir / "orgfs" / "checkouts.json"
        self._mesh_creations: dict[str, _MeshCreation] = {}
        self._space_purge_lock = Lock()
        self._purging_spaces: set[str] = set(self._pending_space_purge_ids())
        self._failed_discards: set[str] = set()
        self._lifecycle_lock = Lock()
        self._lifecycle_authority: _LifecycleAuthority | None = None
        self._lifecycle_context = threading.local()
        self._lifecycle_closing = False
        saved = self._saved_checkout_ids()
        self._known_spaces.pending.update(saved)
        known = self.blobs.known_space_ids(timeout=1.0)
        self._known_space_ids = None if known is None else set(known | saved)
        self.facade._on_space_published = self._register_spaces
        try:
            self._open_spaces()
        except BaseException:
            self._abandon_construction()
            raise
        self._restore_checkouts()
        self._session: TransportSession | None = None
        self._supplier_online: Callable[[str], bool] = lambda _supplier: True
        self._holder_candidates: Callable[[], tuple[str, ...]] = lambda: ()
        self._supplier_device_indexes: dict[str, tuple[tuple[bytes, bytes], dict[str, str]]] = {}
        self._supplier_device_lock = Lock()
        self._meshes: dict[str, Any] = {}
        self._supplier_sync_health = SupplierSyncHealth()
        self._announce_registration: Registration | None = None
        self._liveliness_registration: Registration | None = None
        self._stop_supplier_online: Callable[[], None] | None = None
        self._stop_rebuild_complete: Callable[[], None] | None = None
        self._sync_after_presence = False
        self._holders: dict[str, set[str]] = {}
        self._known_holders: dict[str, set[str]] = {}
        self._lively_peers: set[str] = set()
        self._pending_announces: dict[str, dict[str, Any]] = {}
        self._deferred_supplier_online: set[str] = set()
        self._edge_skipped_holdings: set[tuple[str, str]] = set()
        self._pending_announces_lock = Lock()
        self._announce_buffer_dropped = 0
        self._announce_buffer_log_bucket = -1
        self._directory_generation = 1
        self._directory_cell: ActorCell | None = None
        self._directory_effects: EffectLane[_DirectoryEffectBatch, None] | None = None
        self._directory_closing = False
        self._directory_dropped = 0
        self._directory_custody_lock = Lock()
        self._directory_pending: set[tuple[str, int]] = set()
        self._directory_rebuild_pending = False
        self._directory_sync_due: float | None = None
        self._directory_sync_offset = self._new_directory_sync_offset()
        self._directory_sync_last: dict[str, str] = {}
        self._directory_capacity = self._directory_mailbox_capacity()
        self._directory_deferred: list[EffectRequest[_DirectoryEffectBatch]] = []
        self._member_departure_lock = Lock()
        self._blob_reclaim_lock = Lock()
        self._blob_reclaim_cursor = ""
        self._blob_reclaim_page = None
        pending_purges = self._purging_spaces.copy()
        completed_purges = self._resume_space_purges()
        self._resume_member_departures(completed_purges)
        settled_purges = pending_purges - self._purging_spaces
        if any((self._spaces_root / space_id).exists(follow_symlinks=False) for space_id in settled_purges):
            for entry in classify_spaces(self._spaces_root, self._purging_spaces, self.author, self._known_space_ids):
                space_id = entry.path.name
                if space_id in settled_purges:
                    self._open_space_entry(entry, preserve_unfinished=True)
                    if space_id in self.stores:
                        self._clear_settled_purge_guard(space_id)
        self._complete_known_spaces()
        self._retry_blob_reclaims()
        self.facade._on_space_ready = self._retry_blob_reclaims

    def admission_description(self, space_id: str, requester: str) -> bytes:
        """Read committed data for a requester authenticated by the control transport."""
        return self.facade._admission_description(space_id, requester)

    def receive_admission_description(
        self, space_id: str, raw: bytes, *, expected_version: int | None,
    ) -> SpaceAdmissionSnapshot:
        """Commit data from the app's authenticated authority exchange."""
        try:
            snapshot = decode_snapshot(raw, space_id)
        except (TypeError, ValueError) as error:
            raise OrgFsError("invalid-argument", {"reason": "invalid-admission-description"}) from error
        return self.facade._install_replica_admission_snapshot(
            space_id, snapshot, expected_version=expected_version,
        )

    def _abandon_construction(self) -> None:
        """Release what a failed startup scan already opened."""

        self.facade.close_effects(timeout=CLOSE_TIMEOUT_SECONDS)
        for store in self.stores.snapshot():
            store.close()
        self.stores.clear()
        self.blobs.close(timeout=CLOSE_TIMEOUT_SECONDS)
        self._actor_hosts.shutdown(CLOSE_TIMEOUT_SECONDS)
        self._closed = True

    def _open_store(self, space_id: str, create: bool) -> FileStateStore:
        if create:
            self._guard_listed_space(space_id)
            self.facade._raise_space_refusal(space_id)
        store = FileStateStore.open(
            self._spaces_root / space_id, create=create, logger=self.logger
        )
        return self.stores.record(space_id, store)

    def _check_space_load(self, space_id: str) -> None:
        self._require_space_id(space_id)
        self._guard_pending_discard(space_id)
        self._check_fresh_join(space_id)
        if not self._kept_join_marker(space_id).exists(follow_symlinks=False):
            return
        path = self._spaces_root / space_id
        self._validate_space_storage_paths(space_id)
        meta, tree = self._preview_catalog(path)
        owner = read_space(meta).get("owner")
        root = tree.materialize().get("root")
        if (
            not isinstance(owner, str) or not owner or self.author not in read_members(meta)
            or root is None or root.get("kind") != "dir" or root.get("deleted")
        ):
            raise self._kept_join_refusal(space_id)

    def _check_fresh_join(self, space_id: str) -> None:
        try:
            self._join_marker(space_id).lstat()
        except FileNotFoundError:
            return
        raise _join_incomplete(
            space_id,
            "the space has an unfinished join, and its directory was kept. "
            "If no join is running, restart the daemon, then try again",
        )

    def _check_kept_join(self, space_id: str) -> None:
        with self.facade._lock:
            refused = self.facade._refused_spaces.get(space_id)
        if refused is None or refused[1].get("reason") != "kept-join-incomplete":
            self._check_fresh_join(space_id)

    def _open_kept_join_store(self, space_id: str) -> FileStateStore:
        self._check_kept_join(space_id)
        self._validate_space_storage_paths(space_id)
        store = FileStateStore.open_kept_join(self._spaces_root / space_id, logger=self.logger)
        return self.stores.record(space_id, store)

    def _close_unloaded_store(self, store: StateStore) -> None:
        self.stores.detach(store.space_id, expected=store)
        store.close()

    def _discard_space_directory(self, space_id: str) -> None:
        """Remove an unconfirmed space directory through the purge fence (§9 R6)."""

        if self.facade._has_active_abandon_owner(space_id):
            raise OrgFsError(
                "unavailable",
                {
                    "spaceId": space_id,
                    "reason": "join-incomplete",
                    "message": "an earlier join left cleanup that is still in progress; nothing was joined",
                },
            )
        self._guard_listed_space(space_id)
        store = self.stores.detach(space_id)
        if store is not None:
            store.close()
        space_fence, replica_fence = self._space_storage_fences(space_id)
        try:
            retired = space_fence.path.with_name(f"{DISCARD_PREFIX}{space_id}")
            if retired.exists(follow_symlinks=False):
                self._resume_space_discard(retired, space_id)
            retired_fence = self._retire_space_directory(space_fence, space_id)
            self._remove_fenced_tree(retired_fence, space_id)
        finally:
            replica_fence.close()
            space_fence.close()

    def _resume_space_discard(self, path: Path, space_id: str) -> None:
        fence = self._open_deletion_fence(path, space_id)
        try:
            self._fsync_directory(path.parent)
            self._remove_fenced_tree(fence, space_id)
        finally:
            fence.close()

    @staticmethod
    def _discard_refusal(space_id: str) -> OrgFsError:
        return OrgFsError("unavailable", {
            "spaceId": space_id, "reason": "space-discard-incomplete",
            "message": "retirement of an unfinished space is incomplete. Restore access to its directory and retry or restart the daemon",
        })

    def _guard_pending_discard(self, space_id: str) -> None:
        retired = self._spaces_root / f"{DISCARD_PREFIX}{space_id}"
        if space_id in self._failed_discards or retired.exists(follow_symlinks=False):
            raise self._discard_refusal(space_id)

    def _clear_leftover_refusal(self, space_id: str, code: str, reason: str) -> None:
        with self.facade._lock:
            refused = self.facade._refused_spaces.get(space_id)
        if refused is None or refused[0] != code or refused[1].get("reason") != reason:
            return
        if (self._spaces_root / f"{DISCARD_PREFIX}{space_id}").exists(follow_symlinks=False):
            return
        try:
            fences = self._space_storage_fences(space_id)
            try:
                if any(self._verified_deletion_target(fence, space_id) is not None for fence in fences):
                    return
            finally:
                for fence in reversed(fences):
                    fence.close()
        except (OSError, OrgFsError):
            return
        with self.facade._lock:
            if self.facade._refused_spaces.get(space_id) is refused:
                del self.facade._refused_spaces[space_id]

    def _has_discard_refusal(self, space_id: str) -> bool:
        with self.facade._lock:
            refused = self.facade._refused_spaces.get(space_id)
        return refused is not None and refused[0] == "unavailable" and refused[1].get("reason") == "space-discard-incomplete"

    @staticmethod
    def _has_creation_payload(path: Path) -> bool:
        files = (*document_paths(path, "meta"), *document_paths(path, "tree"), path / PENDING_FILE)
        for file in (*files, *(temp_path(file) for file in files)):
            try:
                file.lstat()
            except FileNotFoundError:
                continue
            return True
        return has_document_payload(path)

    def _can_discard_uninitialized(self, space_id: str) -> bool:
        path = self._spaces_root / space_id
        try:
            path.lstat()
        except FileNotFoundError:
            return False
        self._validate_space_storage_paths(space_id, create_parents=False)
        return (
            not self._kept_join_marker(space_id).exists(follow_symlinks=False)
            and not self._has_creation_payload(path)
            and space_directory_kind(path) in {"uninitialized", "v3"}
        )

    def _retry_space_discard(self, space_id: str, *, discard_uninitialized: bool = False) -> None:
        intent = self._read_space_purge_intent(space_id)
        if intent is not None and intent.retirement is not None:
            raise self._discard_refusal(space_id)
        path = self._spaces_root / f"{DISCARD_PREFIX}{space_id}"
        refused = self._has_discard_refusal(space_id)
        if not refused and space_id not in self._failed_discards and not path.exists(follow_symlinks=False):
            return
        try:
            self._resume_space_discard(path, space_id)
            if (discard_uninitialized and refused and self.facade._existing_space(space_id) is None
                    and self._can_discard_uninitialized(space_id)):
                self._discard_unfinished(space_id, "uninitialized")
        except (OSError, OrgFsError) as exc:
            raise self._discard_refusal(space_id) from exc
        self._failed_discards.discard(space_id)
        self._clear_leftover_refusal(space_id, "unavailable", "space-discard-incomplete")

    def _clear_orphan_kept_marker(self, space_id: str) -> bool:
        marker = self._kept_join_marker(space_id)
        try:
            try:
                marker.lstat()
            except FileNotFoundError:
                self._clear_leftover_refusal(space_id, ipc_errors.ORGFS_CONTENT_PENDING, "orphan-kept-marker")
                return True
            fence = self._open_deletion_fence(self._spaces_root / space_id, space_id)
            try:
                if self._verified_deletion_target(fence, space_id) is not None:
                    return False
                try:
                    self._remove_kept_join_marker(space_id)
                except OSError as exc:
                    raise OrgFsError(ipc_errors.ORGFS_CONTENT_PENDING, {
                        "spaceId": space_id, "reason": "orphan-kept-marker",
                    }) from exc
            finally:
                fence.close()
        except OrgFsError as exc:
            if exc.code == ipc_errors.ORGFS_CONTENT_PENDING:
                raise
            raise self._kept_join_refusal(space_id) from exc
        except OSError as exc:
            raise self._kept_join_refusal(space_id) from exc
        self._clear_leftover_refusal(space_id, ipc_errors.ORGFS_CONTENT_PENDING, "orphan-kept-marker")
        return True

    def _prepare_join_retry(self, space_id: str) -> None:
        with self.facade._space_lock(space_id):
            self._retry_space_discard(space_id, discard_uninitialized=True)
            self._clear_orphan_kept_marker(space_id)
            with self.facade._lock:
                refused = self.facade._refused_spaces.get(space_id)
            if refused is not None and refused[0] == ipc_errors.ORGFS_CONTENT_PENDING and refused[1].get("reason") in (
                "kept-join-incomplete", "owner-metadata-missing",
            ):
                try:
                    self._validate_space_storage_paths(space_id)
                    self._preview_catalog(self._spaces_root / space_id)
                except (OSError, ValueError, TypeError, StoreError, OrgFsError):
                    pass
                else:
                    return
        if self._has_discard_refusal(space_id):
            self._open_join_after_discard(space_id)
        self._guard_join_without_content(space_id)
        self.facade._raise_space_refusal(space_id)

    def _open_join_after_discard(self, space_id: str) -> None:
        if self.facade._existing_space(space_id) is not None:
            return
        try:
            self._validate_space_storage_paths(space_id)
            meta, tree = self._preview_catalog(self._spaces_root / space_id)
            owner = read_space(meta).get("owner")
            root = tree.materialize().get("root")
            if isinstance(owner, str) and owner and root and root.get("kind") == "dir" and not root.get("deleted"):
                self.facade.load_space(space_id)
        except (OSError, ValueError, TypeError, StoreError, OrgFsError):
            return

    def _remove_kept_join_marker(self, space_id: str) -> None:
        marker = self._kept_join_marker(space_id)
        if marker.parent.is_dir():
            marker.unlink(missing_ok=True)
            self._fsync_directory(marker.parent)

    def _space_purge_readback(self, space_id: str) -> None:
        super()._space_purge_readback(space_id)
        self._guard_pending_discard(space_id)
        if not self._clear_orphan_kept_marker(space_id):
            raise self._kept_join_refusal(space_id)

    def _preview_catalog(self, path: Path) -> tuple[Doc, StateTree]:
        self._check_kept_join(path.name)
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise self._kept_join_refusal(path.name)
        store = FileStateStore.open_kept_join(path)
        try:
            admission = store.load_admission()
            if admission is not None:
                decode_snapshot(admission, path.name)
            meta = Doc()
            meta_update = store.load("meta")
            if meta_update:
                apply_stored_update(meta, meta_update)
            tree = StateTree(client_id=new_client_id())
            tree_update = store.load("tree")
            if tree_update:
                apply_stored_update(tree.doc, tree_update)
            return meta, tree
        finally:
            store.close()

    def _read_unloaded_space_meta(self, space_id: str, *, for_purge: bool = False) -> Mapping[str, object]:
        self._validate_space_storage_paths(space_id, create_parents=False)
        path = self._spaces_root / space_id
        try:
            meta = self._preview_space_meta(path, require_complete=for_purge)
        except StoreError as error:
            if error.details.get("reason") != "unknown-space-json":
                raise
            meta = self._preview_space_meta(path, refusal="unknown-space-json", require_complete=for_purge)
        return read_space(meta)

    @staticmethod
    def _preview_space_meta(path: Path, *, refusal: str | None = None, require_complete: bool = False) -> Doc:
        if require_complete:
            update = FileStateStore.preview_purge_document(path, "meta", refusal=refusal)
        else:
            update = FileStateStore.preview_meta(path, refusal=refusal)
        meta = Doc()
        if update is not None:
            apply_stored_update(meta, update)
        return meta

    def _other_purge_catalog_reason(self, space_id: str) -> str:
        self._guard_pending_discard(space_id)
        with self.facade._lock:
            if space_id in self.facade._spaces or space_id in self.facade._pending_abandons:
                raise ValueError("space is active")
            refusal = self.facade._refused_spaces.get(space_id)
        try:
            self._intent_path(space_id).lstat()
        except FileNotFoundError:
            reason = refusal[1].get("reason") if refusal is not None else None
        else:
            intent = self._read_space_purge_intent(space_id)
            reason = intent.refused_reason if intent is not None else None
        if reason not in REFUSED_PURGE_REASONS:
            raise ValueError("space is not a refused purge candidate")
        return reason

    def _validate_refused_purge_orgs(self, space_id: str, name: object, locked: frozenset[str]) -> None:
        candidates = {space_id: name}
        names: set[str] = set()
        org_acls: dict[str, str] = {}
        loaded = {info.space_id for info in self.facade.spaces()}
        try:
            for path in self._spaces_root.iterdir():
                other = path.name
                if other == space_id or not is_space_directory_name(other):
                    continue
                if other in loaded:
                    if other in locked:
                        raise ValueError("space became active")
                    raw = self.facade.space_meta(other)
                else:
                    if other in locked:
                        self._validate_space_storage_paths(other, create_parents=False)
                        if _purge_metadata_absent(path):
                            reason = self._other_purge_catalog_reason(other)
                            candidates[other] = self._validate_refused_purge_catalog(other, path, reason)
                            continue
                    raw = self._read_unloaded_space_meta(other, for_purge=True)
                other_name = raw.get("name")
                if raw.get("spaceId") != other or not isinstance(other_name, str) or not other_name:
                    raise ValueError("unreadable space identity")
                names.add(other_name)
                org = self._catalog_org_key(other_name, space_id=other)
                if org is not None:
                    acl = raw.get("aclSpaceId")
                    if not isinstance(acl, str) or not is_space_directory_name(acl):
                        raise ValueError("unreadable ACL binding")
                    org_acls[org] = acl
            bindings = {candidate: self._space_binding_state(candidate) for candidate in candidates}
        except (OSError, StoreError, OrgFsError, TypeError, ValueError) as error:
            raise self._purge_refusal(space_id, "unreadable-acl-binding") from error
        unmatched = {org for name in names if (org := self._acl_org_key(name)) is not None} - org_acls.keys()
        for candidate, candidate_name in candidates.items():
            try:
                self._validate_purge_binding(candidate, bindings[candidate], record=False)
                orgs = {org for org, acl in org_acls.items() if acl == candidate or candidate_name == f"{org}-acl"}
                if isinstance(candidate_name, str) and candidate_name:
                    org = self._catalog_org_key(candidate_name, space_id=candidate) or self._acl_org_key(candidate_name)
                    if org is not None:
                        orgs.add(org)
                else:
                    orgs |= unmatched
                paired_org = self._paired_org_key(candidate)
                if f"{paired_org}-acl" in names:
                    orgs.add(paired_org)
                for org in sorted(orgs):
                    self._validate_purge_binding(candidate, {
                        "org": org, "state": "unknown",
                    }, record=False)
            except OrgFsError as error:
                if candidate == space_id:
                    raise
                raise self._purge_refusal(space_id, "unreadable-acl-binding") from error

    def _prepare_ownerless_departure_acl(self, space_id: str) -> None:
        with self.facade._lock:
            refused = self.facade._refused_spaces.get(space_id)
        if refused is None or refused[0] != ipc_errors.ORGFS_CONTENT_PENDING or refused[1].get("reason") not in (
            "owner-metadata-missing", "kept-join-incomplete",
        ):
            return
        try:
            self._check_fresh_join(space_id)
            meta, _tree = self._preview_catalog(self._spaces_root / space_id)
        except (OSError, ValueError, TypeError, StoreError, OrgFsError):
            return
        owner = read_space(meta).get("owner")
        if isinstance(owner, str) and owner:
            return
        self._guard_pending_discard(space_id)
        self._validate_space_storage_paths(space_id)
        self._write_space_purge_intent(space_id, "prepared")

    def _raise_unloaded_purge_refusal(self, space_id: str) -> None:
        self._guard_pending_discard(space_id)
        try:
            marker_clear = self._clear_orphan_kept_marker(space_id)
        except OrgFsError:
            self.facade._raise_space_refusal(space_id)
            raise
        self.facade._raise_space_refusal(space_id)
        if not marker_clear:
            raise self._kept_join_refusal(space_id)

    def _guard_create_space(
        self, space_id: str, info: SpaceInfo | None, read_preview: Callable[[str], str] | None,
    ) -> None:
        with self._resource_lock:
            purging = space_id in self._purging_spaces
        if purging or self._intent_path(space_id).exists(follow_symlinks=False):
            raise OrgFsError(
                "unavailable",
                {"spaceId": space_id, "message": "this space is pending or undergoing local purge"},
            )
        org = f"group-{space_id}"
        if self._deleted_org_state(org) == "deleted" or (
            info is not None and info.name == org and self._has_deleted_org_metadata(space_id, read_preview)
        ):
            raise OrgFsError(ORG_ALREADY_DELETED, {"message": f"org {org!r} was deleted on this home"})
        if org in self._excluded_orgs() or self._member_departure_path(space_id).exists():
            raise OrgFsError("unknown-space", {"spaceId": space_id})

    def _has_deleted_org_metadata(self, space_id: str, read_preview: Callable[[str], str] | None) -> bool:
        if read_preview is not None:
            return self._deleted_org_document(read_preview)
        return self._deleted_org_document(lambda path: self.facade.read_text(space_id, path)[0])

    def _open_create_preview(self, space_id: str) -> FileStateStore | None:
        directory = self._spaces_root / space_id
        try:
            directory.lstat()
        except FileNotFoundError:
            return None
        recovering = self._has_discard_refusal(space_id)
        kept_join = self._kept_join_marker(space_id).exists(follow_symlinks=False)
        if kept_join and not recovering:
            raise self._kept_join_refusal(space_id)
        if not recovering:
            self.facade._raise_space_refusal(space_id)
        self._validate_space_storage_paths(space_id, create_parents=False)
        if recovering and self._can_discard_uninitialized(space_id):
            return None
        self._check_fresh_join(space_id)
        if space_directory_kind(directory) == "uninitialized":
            if recovering:
                self.facade._raise_space_refusal(space_id)
            if has_document_payload(directory):
                raise OrgFsError(ipc_errors.ORGFS_CONTENT_PENDING, {"spaceId": space_id, "reason": "owner-metadata-missing"})
            return None
        return FileStateStore.open_catalog_preview(directory, require_docs=kept_join)

    def _prepare_create_store(self, space_id: str, initialize: bool) -> None:
        """Complete cleanup only after the caller has checked the creation preview."""
        self._retry_space_discard(space_id, discard_uninitialized=True)
        if self.facade._existing_space(space_id) is not None:
            return
        if not self._clear_orphan_kept_marker(space_id) and not self._has_discard_refusal(space_id):
            raise self._kept_join_refusal(space_id)
        if not initialize:
            return
        self.facade._raise_space_refusal(space_id)
        directory = self._spaces_root / space_id
        self._check_fresh_join(space_id)
        if not directory.is_dir():
            with self.facade._lock:
                self.facade._detached_spaces.discard(space_id)
        elif space_directory_kind(directory) == "uninitialized":
            if has_document_payload(directory):
                raise OrgFsError(ipc_errors.ORGFS_CONTENT_PENDING, {"spaceId": space_id, "reason": "owner-metadata-missing"})
            self._discard_unfinished(space_id, "uninitialized")

    def _open_kept_space(self, path: Path) -> None:
        space_id = path.name
        try:
            self.facade.load_space(space_id)
        except Exception as exc:
            details = self._kept_join_refusal(space_id).details
            reason = exc.details.get("reason") if isinstance(exc, OrgFsError) else None
            if reason == "kept-join-incomplete":
                details = {**details, "message": "local data was kept. Restore the catalog or join from an online holder"}
            elif reason == "join-incomplete":
                details = {**details, "message": unfinished_join_message(path, self.author)}
            self.facade.refuse_space(space_id, ipc_errors.ORGFS_CONTENT_PENDING, details)
            self._log("warn", "orgfs.space.kept-join-refused", spaceId=space_id, detail=str(exc))
            return
        try:
            self._remove_kept_join_marker(space_id)
        except OSError as exc:
            self._log("warn", "orgfs.space.kept-join-marker-retained", spaceId=space_id, detail=str(exc))

    def _open_spaces(self) -> None:
        skipped = set(self._purging_spaces)
        guarded = set()
        for marker in self._spaces_root.glob(f"{REFUSED_PURGE_GUARD_PREFIX}*"):
            space_id = marker.name.removeprefix(REFUSED_PURGE_GUARD_PREFIX)
            if is_space_directory_name(space_id):
                skipped.add(marker.name)
                guarded.add(space_id)
        for path in sorted(self._spaces_root.glob(f"{DISCARD_PREFIX}*")):
            space_id = path.name.removeprefix(DISCARD_PREFIX)
            if not is_space_directory_name(space_id):
                continue
            intent = self._read_space_purge_intent(space_id)
            if intent is not None and intent.retirement is not None:
                continue
            try:
                self._resume_space_discard(path, space_id)
                self._forget_discarded_space(space_id)
            except Exception as exc:
                skipped.update((space_id, path.name))
                self._refuse_failed_discard(space_id, exc)
        for marker in self._spaces_root.glob(f"{KEPT_JOIN_PREFIX}*"):
            space_id = marker.name.removeprefix(KEPT_JOIN_PREFIX)
            if not is_space_directory_name(space_id) or space_id in skipped:
                continue
            try:
                self._clear_orphan_kept_marker(space_id)
            except OrgFsError as error:
                skipped.add(space_id)
                self.facade.refuse_space(space_id, error.code, error.details)
        for entry in classify_spaces(self._spaces_root, skipped, self.author, self._known_space_ids):
            self._open_space_entry(entry, preserve_unfinished=entry.path.name in guarded)
        for space_id in guarded - self._purging_spaces:
            if space_id in self.stores or not (self._spaces_root / space_id).exists(follow_symlinks=False):
                self._clear_settled_purge_guard(space_id)

    def _clear_settled_purge_guard(self, space_id: str) -> None:
        try:
            self._clear_refused_purge_guard(space_id)
        except OSError as error:
            self._log("warn", "orgfs.space-purge.guard-retained", spaceId=space_id, detail=str(error))

    def _open_space_entry(self, entry: ScanEntry, *, preserve_unfinished: bool = False) -> None:
        space_id = entry.path.name
        if entry.verdict == "skip":
            return
        if entry.verdict == "keep-join":
            self._open_kept_space(entry.path)
            return
        if entry.verdict == "invalid-name":
            raise StoreError(
                ipc_errors.ORGFS_INVALID_SPACE_DIRECTORY,
                f"unexpected directory under {self._spaces_root}: {entry.path}; "
                "space directories must be UUIDs",
            )
        if entry.verdict == "unavailable":
            self._refuse_space_io(space_id, entry.reason or "space directory cannot be read")
            return
        if entry.reason == "owner-metadata-missing":
            self._refuse_ownerless_space(space_id, {"spaceId": space_id, "reason": entry.reason})
            return
        if entry.verdict == "discard":
            self._settle_unfinished_startup_space(space_id, entry.reason or "uninitialized", preserve_unfinished)
            return
        try:
            self.facade.load_space(space_id)
        except StoreError as exc:
            if exc.code != ipc_errors.ORGFS_LAYOUT_UNSUPPORTED:
                raise
            self.stores.detach(space_id)
            self.facade.refuse_space(
                space_id, exc.code, {**exc.details, "message": exc.message}
            )
            self._log(
                "warn",
                "orgfs.space.layout-unsupported",
                spaceId=space_id,
                reason=exc.details.get("reason"),
            )
        except OSError as exc:
            self._refuse_space_io(space_id, str(exc))
        except OrgFsError as exc:
            reason = exc.details.get("reason")
            if exc.code == "unavailable" and reason in (
                "undecodable-update", "invalid-admission-record", "join-incomplete",
            ):
                self._refuse_space_io(space_id, exc.message, reason=reason)
            elif exc.code == ipc_errors.ORGFS_CONTENT_PENDING:
                details = {**exc.details, "message": exc.message}
                if reason == "owner-metadata-missing":
                    self._refuse_ownerless_space(space_id, details)
                else:
                    self.facade.refuse_space(space_id, exc.code, details)
            elif exc.code == "unknown-space":
                self._settle_unfinished_startup_space(space_id, "meta-without-space-root", preserve_unfinished)
            else:
                raise

    def _settle_unfinished_startup_space(self, space_id: str, reason: str, preserve: bool) -> None:
        if preserve or self._known_space_ids is None:
            self._refuse_space_io(space_id, "an unfinished space directory was kept instead of being removed", reason=reason)
        elif space_id in self._known_space_ids:
            self._refuse_lost_space(space_id)
        else:
            self._discard_unfinished_at_startup(space_id, reason)

    def _refuse_ownerless_space(self, space_id: str, details: Mapping[str, object]) -> None:
        self.facade.refuse_space(space_id, ipc_errors.ORGFS_CONTENT_PENDING, details)
        self._log("warn", "orgfs.space.owner-metadata-missing", spaceId=space_id, reason="owner-metadata-missing")

    def _discard_unfinished_at_startup(self, space_id: str, reason: str) -> None:
        try:
            self._discard_unfinished(space_id, reason)
        except (OSError, OrgFsError) as exc:
            self._refuse_failed_discard(space_id, exc)

    def _refuse_failed_discard(self, space_id: str, exc: Exception) -> None:
        self._failed_discards.add(space_id)
        error = self._discard_refusal(space_id)
        self.facade.refuse_space(space_id, error.code, error.details)
        self._log("warn", "orgfs.space.discard-resume-failed", spaceId=space_id, detail=str(exc))

    def _refuse_space_io(self, space_id: str, detail: str, *, reason: str | None = None) -> None:
        reasons = {"reason": reason} if reason is not None else {}
        message = "space storage could not be opened during startup" if reason is None else detail
        self.facade.refuse_space(space_id, "unavailable", {"spaceId": space_id, "message": message, **reasons})
        self._log("warn", "orgfs.space.unavailable", spaceId=space_id, detail=detail, **reasons)

    def _discard_unfinished(self, space_id: str, reason: str) -> None:
        self._discard_space_directory(space_id)
        self._log("warn", "orgfs.space.unfinished-discarded", spaceId=space_id, reason=reason)

    def close(self) -> None:
        with self._close_lock:
            with self._resource_lock:
                if self._closed:
                    return
                self._closing = True
            self._closed_event.set()
            self._close_impl()

    def _close_impl(self) -> None:
        for stop_name in ("_stop_rebuild_complete", "_stop_supplier_online"):
            stop = getattr(self, stop_name)
            if stop is not None:
                stop()
                setattr(self, stop_name, None)
        with self._resource_lock:
            self._closing = True
            creations = tuple(self._mesh_creations.values())
        self._closed_event.set()
        deadline = time.monotonic() + CLOSE_TIMEOUT_SECONDS
        for creation in creations:
            if not creation.done.wait(max(0.0, deadline - time.monotonic())):
                raise TimeoutError("orgfs sync creation did not drain")
        if not self._close_lifecycle(timeout=CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs directory lifecycle did not drain")
        with self._checkout_lock:
            self._checkout_closing = True
            self._checkout_idle.notify_all()
            checkouts = tuple(self._checkouts.values())
        for checkout in checkouts:
            if isinstance(checkout, CheckoutAuthority) and not checkout.close(timeout=CLOSE_TIMEOUT_SECONDS):
                raise TimeoutError("orgfs checkout I/O did not drain")
        with self._checkout_lock:
            self._checkouts.clear()
        if not self._announce_window.close_window(CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs announce did not drain")
        self._withdraw_announcement()
        for name in ("_announce_registration", "_liveliness_registration"):
            registration = getattr(self, name)
            if registration is not None:
                registration.close()
                setattr(self, name, None)
        if not self._node_queries.close(CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs queries did not drain")
        if not self._close_directory_ingress(timeout=CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs directory effects did not drain")
        with self._resource_lock:
            syncs = tuple(self._meshes.items())
        if not self.facade.drain_broadcasts(tuple(space_id for space_id, _sync in syncs), timeout=CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs commit broadcasts did not drain")
        for space_id, sync in reversed(syncs):
            sync.close(timeout=CLOSE_TIMEOUT_SECONDS)
            self.facade.detach_sync(space_id)
        if not self.facade.close_effects(timeout=CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs post-commit effects did not drain")
        with self._supplier_device_lock:
            self._supplier_device_indexes.clear()
        with self._resource_lock:
            self._meshes.clear()
        with self._pending_announces_lock:
            self._pending_announces.clear()
            self._lively_peers.clear()
        with self._resource_lock:
            self._session = None
        if not self.blobs.close(timeout=CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs blob authority did not drain")
        if not self._actor_hosts.shutdown(CLOSE_TIMEOUT_SECONDS):
            raise TimeoutError("orgfs actor host did not drain")
        for store in self.stores.snapshot():
            store.close()
        self.stores.clear()
        with self._resource_lock:
            self._closed = True

    def _withdraw_announcement(self) -> None:
        if self._session is None:
            return
        try:
            self._session.put(
                KeySpace().orgfs_announce(self.node_id),
                announce_payload(self.node_id, ()),
            )
        except Exception:
            pass

    def __del__(self) -> None:
        try:
            release_off_turn(self.close)
        except Exception:
            pass


__all__ = ["OrgFsRuntime"]
