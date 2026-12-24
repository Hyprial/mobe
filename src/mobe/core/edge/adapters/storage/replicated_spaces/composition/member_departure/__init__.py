"""Local cleanup of the two replicas of an organization a member leaves."""

from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path

from mobe.kernel import atomic_json_write, fsync_directory

from ...api import OrgFsError
from ...state import is_space_directory_name
from ...storage.vocabulary import StoreError


class RuntimeMemberDeparture:
    def _member_departure_path(self, directory_id: str) -> Path:
        self._validate_space_id(directory_id)
        return self.state_dir / "orgfs" / "member-departures" / f"{directory_id}.json"

    def _validate_member_departure(self, org, directory_id, acl_id, expected_owner):
        spaces = self.facade.spaces()
        directory = self._space_info(directory_id)
        acl = self._space_info(acl_id)
        directories = self._directory_spaces(directory_id)
        if (
            directory is None or acl is None or directory_id == acl_id
            or directory.name != org or directory_id not in directories or acl_id in directories
            or sum(info.name == directory.name for info in spaces) != 1
            or directory.owner != expected_owner or acl.owner != expected_owner
            or expected_owner.removeprefix("user:") == self.author.removeprefix("user:")
            or self.facade.space_meta(directory_id).get("aclSpaceId") != acl_id
        ):
            raise OrgFsError("space-purge-refused", {"spaceId": directory_id, "reason": "org-binding"})
        for other_id in directories:
            if other_id != directory_id and self.facade.space_meta(other_id).get("aclSpaceId") == acl_id:
                raise OrgFsError("space-purge-refused", {"spaceId": acl_id, "reason": "shared-acl-space"})
        for space_id in (directory_id, acl_id):
            self._validate_space_storage_paths(space_id)

    def discard_member_replicas(
        self, org: str, directory_id: str, acl_id: str, *, expected_owner: str, operation_id: str,
    ) -> None:
        """Discard a member's local copies of an exact directory and ACL binding."""
        path = self._member_departure_path(directory_id)
        self._validate_space_id(acl_id)
        record = {
            "org": org, "directory": directory_id, "acl": acl_id,
            "owner": expected_owner, "operationId": operation_id,
        }
        with self._member_departure_lock, ExitStack() as locks:
            try:
                saved = json.loads(path.read_text("utf-8"))
            except FileNotFoundError:
                saved = None
            if saved == {**record, "complete": True}:
                return
            locks.enter_context(self._space_purge_lock)
            if saved != record:
                if saved is not None and not saved.get("complete"):
                    raise OrgFsError("space-purge-refused", {"spaceId": directory_id, "reason": "org-binding"})
                self._validate_member_departure(org, directory_id, acl_id, expected_owner)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                atomic_json_write(path, record)
                fsync_directory(path.parent)
                fsync_directory(path.parent.parent)
            self._finish_member_departure(path, record)

    def _finish_member_departure(
        self, path: Path, record: dict[str, str], *, completed_purges: frozenset[str] | None = None,
    ) -> None:
        directory_id, acl_id, owner = record["directory"], record["acl"], record["owner"]
        self._validate_space_id(acl_id)
        if (
            path != self._member_departure_path(directory_id) or directory_id == acl_id
            or owner.removeprefix("user:") == self.author.removeprefix("user:")
        ):
            raise OrgFsError("space-purge-refused", {"spaceId": directory_id, "reason": "org-binding"})
        with self._resource_lock:
            self._purging_spaces.update((directory_id, acl_id))
        directories = self._directory_spaces(directory_id)
        for space_id in (directory_id, acl_id):
            info = self._space_info(space_id)
            if info is not None and (
                info.owner != owner
                or (space_id == directory_id and info.name != record["org"])
                or (space_id == acl_id and acl_id in directories)
            ):
                raise OrgFsError("space-purge-refused", {"spaceId": space_id, "reason": "org-binding"})
            if completed_purges is not None and space_id in completed_purges:
                self._space_purge_readback(space_id)
            else:
                if (
                    completed_purges is not None and space_id == acl_id and info is None
                    and not self._intent_path(space_id).exists()
                ):
                    self._guard_ownerless_departure_acl(directory_id, acl_id, directories)
                    self._prepare_ownerless_departure_acl(space_id)
                self._discard_member_replica(space_id)
            self._forget_device_index(space_id)
        atomic_json_write(path, {**record, "complete": True})
        fsync_directory(path.parent)
        with self._resource_lock:
            self._purging_spaces.difference_update((directory_id, acl_id))

    def _guard_ownerless_departure_acl(self, directory_id: str, acl_id: str, directories: tuple[str, ...]) -> None:
        if any(self.facade.space_meta(other_id).get("aclSpaceId") == acl_id
               for other_id in directories if other_id != directory_id):
            raise OrgFsError("space-purge-refused", {"spaceId": acl_id, "reason": "shared-acl-space"})
        with self.facade._lock:
            refused = set(self.facade._refused_spaces)
        loaded = {info.space_id for info in self.facade.spaces()}
        stored = {path.name for path in self._spaces_root.iterdir() if is_space_directory_name(path.name)}
        candidates = (refused | (stored - loaded)) - {directory_id, acl_id}
        for other_id in sorted(candidates):
            try:
                meta = self._read_unloaded_space_meta(other_id)
            except (OSError, ValueError, TypeError, StoreError, OrgFsError) as error:
                raise OrgFsError("space-purge-refused", {"spaceId": acl_id, "reason": "unreadable-acl-binding"}) from error
            name = meta.get("name")
            if meta.get("spaceId") != other_id or not isinstance(name, str) or not name:
                raise OrgFsError("space-purge-refused", {"spaceId": acl_id, "reason": "unreadable-acl-binding"})
            if self._catalog_org_key(name) is not None:
                binding = meta.get("aclSpaceId")
                if not isinstance(binding, str) or not is_space_directory_name(binding):
                    raise OrgFsError("space-purge-refused", {"spaceId": acl_id, "reason": "unreadable-acl-binding"})
                if binding == acl_id:
                    raise OrgFsError("space-purge-refused", {"spaceId": acl_id, "reason": "shared-acl-space"})

    def _resume_member_departures(self, completed_purges: frozenset[str]) -> None:
        directory = self.state_dir / "orgfs" / "member-departures"
        for path in sorted(directory.glob("*.json")):
            try:
                record = json.loads(path.read_text("utf-8"))
                if not record.get("complete"):
                    self._finish_member_departure(path, record, completed_purges=completed_purges)
            except Exception as error:
                if self.logger is not None:
                    self.logger("error", "orgfs.member-departure.resume-failed", detail=str(error))
