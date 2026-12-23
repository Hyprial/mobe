"""Local cleanup of the two replicas of an organization a member leaves."""

from __future__ import annotations

import json
from pathlib import Path

from mobe.kernel import atomic_json_write, fsync_directory

from ...api import OrgFsError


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
        with self._member_departure_lock:
            try:
                saved = json.loads(path.read_text("utf-8"))
            except FileNotFoundError:
                saved = None
            if saved == {**record, "complete": True}:
                return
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
        self, path: Path, record: dict[str, str], *, completed_purges: frozenset[str] = frozenset(),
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
            if space_id in completed_purges:
                self._space_purge_readback(space_id)
            else:
                self._discard_member_replica(space_id)
            self._forget_device_index(space_id)
        atomic_json_write(path, {**record, "complete": True})
        fsync_directory(path.parent)
        with self._resource_lock:
            self._purging_spaces.difference_update((directory_id, acl_id))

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
