"""Organization membership changes for previously admitted invitation holders."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from mobe.core.runtime.ports import SpaceMember, SpaceMembersSnapshot


class _MemberStore(Protocol):
    def read_space_members(self, space_id: str) -> SpaceMembersSnapshot: ...

    def remove_member(
        self, space_id: str, user: str, *, expected: SpaceMember
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class AdmissionSeats:
    """Directory and ACL seats recorded for a single organization admission."""

    principal: str
    directory_id: str
    directory_added_at: str
    acl_id: str
    acl_added_at: str

    def withdraw(self, fs: _MemberStore) -> None:
        """Remove only the observed admission rows, ACL first."""
        for target, mode, timestamp in (
            (self.acl_id, "ro", self.acl_added_at),
            (self.directory_id, "rw", self.directory_added_at),
        ):
            snapshot = fs.read_space_members(target)
            for current in snapshot.rows:
                if (
                    current.principal == self.principal
                    and current.removed_at is None
                    and current.mode == mode
                    and current.added_at == timestamp
                    and current.added_by == snapshot.owner
                ):
                    fs.remove_member(target, self.principal, expected=current)

    def was_removed(self, fs: _MemberStore, *, completed: bool) -> bool:
        """Recognize a removal or a replacement of a completed admission."""
        for target, timestamp in (
            (self.directory_id, self.directory_added_at),
            (self.acl_id, self.acl_added_at),
        ):
            snapshot = fs.read_space_members(target)
            for current in snapshot.rows:
                if current.principal != self.principal:
                    continue
                if current.added_at == timestamp and current.added_by == snapshot.owner:
                    if current.removed_at is not None:
                        return True
                elif completed:
                    return True
        return False


__all__ = ["AdmissionSeats"]
