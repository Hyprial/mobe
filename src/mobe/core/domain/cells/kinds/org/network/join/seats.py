"""Redeem an authoritative invitation into its two committed OrgFS seats."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, Protocol

from mobe.core.runtime.ports import SpaceMember, SpaceMembersSnapshot
from mobe.kernel import canonical_user_uri, is_user_id_segment

from ..create import serialized_create


class OrgInviteSeatRejected(ValueError):
    def __init__(self) -> None:
        super().__init__("Org invitation cannot commit these seats")


@dataclass(frozen=True, slots=True)
class OrgInviteSeatBinding:
    """The current binding resolved by the fixed authority."""

    org: str
    directory_space: str
    acl_space: str
    parent_org: str | None
    authority: str
    owner: str
    issuer: str

    @property
    def space_ids(self) -> frozenset[str]:
        return frozenset((self.directory_space, self.acl_space))


@dataclass(frozen=True, slots=True)
class InviteSeatRedemption:
    uid: str
    added_at: str
    previous_acl: SpaceMember | None
    previous_directory: SpaceMember | None


@dataclass(frozen=True, slots=True)
class OrgInviteSeats:
    invite_id: str
    binding: OrgInviteSeatBinding
    expires_at: float
    target_uid: str | None = None
    redemption: InviteSeatRedemption | None = None


class OrgInviteSeatRecords(Protocol):
    def list_invitations(self) -> tuple[OrgInviteSeats, ...]:
        """Read all committed invitations that can address either bound space."""
        ...

    def bind(self, invite: OrgInviteSeats, redemption: InviteSeatRedemption) -> None:
        """Persist the redemption on the existing invitation before any membership write."""
        ...


class OrgInviteSeatStorage(Protocol):
    def read_space_members(self, space_id: str) -> SpaceMembersSnapshot: ...

    def invite_if_member_row(
        self, space_id: str, user: str, mode: Literal["ro", "rw"], *,
        expected: SpaceMember | None, added_at: str,
    ) -> SpaceMember: ...


@dataclass(frozen=True, slots=True)
class CommittedInviteSeat:
    space_id: str
    row: SpaceMember


def _committed_row(
    seats: OrgInviteSeatStorage, space_id: str, owner: str, principal: str,
) -> SpaceMember | None:
    snapshot = seats.read_space_members(space_id)
    if snapshot.space_id != space_id or snapshot.owner != owner or snapshot.owner == principal:
        raise OrgInviteSeatRejected()
    matching = tuple(row for row in snapshot.rows if row.principal == principal)
    if len(matching) > 1:
        raise OrgInviteSeatRejected()
    return matching[0] if matching else None


def _next_added_at(now: float, occupied: tuple[str, ...]) -> str:
    try:
        instant = datetime.fromtimestamp(now, tz=timezone.utc)
        for value in occupied:
            previous = datetime.fromisoformat(value)
            if previous.tzinfo is None:
                raise ValueError
            instant = max(instant, previous + timedelta(microseconds=1))
        return instant.isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        raise OrgInviteSeatRejected() from None


def _commit(
    seats: OrgInviteSeatStorage, space_id: str, row: SpaceMember,
    previous: SpaceMember | None, *, current: SpaceMember | None,
) -> None:
    if current == row:
        return
    committed = seats.invite_if_member_row(
        space_id, row.principal, row.mode, expected=previous, added_at=row.added_at,
    )
    if committed != row:
        raise OrgInviteSeatRejected()


@serialized_create
def commit_invited_seats(
    records: OrgInviteSeatRecords, seats: OrgInviteSeatStorage, *, invite_id: str,
    binding: OrgInviteSeatBinding, issuer: str, uid: str, now: float,
) -> CommittedInviteSeat:
    """Commit ACL first and report success only after the directory seat commits."""
    invitations = records.list_invitations()
    matching = tuple(candidate for candidate in invitations if candidate.invite_id == invite_id)
    if len(matching) != 1:
        raise OrgInviteSeatRejected()
    invite = matching[0]
    if (
        invite.binding != binding or not binding.authority or issuer != binding.issuer
        or not binding.acl_space or not binding.directory_space or len(binding.space_ids) != 2
        or not is_user_id_segment(uid) or not now < invite.expires_at
        or invite.target_uid not in (None, uid)
    ):
        raise OrgInviteSeatRejected()
    principal = canonical_user_uri(uid)
    acl = _committed_row(seats, binding.acl_space, binding.owner, principal)
    directory = _committed_row(seats, binding.directory_space, binding.owner, principal)
    allocated = tuple(
        other.redemption.added_at for other in invitations
        if other.invite_id != invite_id and other.redemption is not None
        and other.redemption.uid == uid and other.binding.space_ids & binding.space_ids
    )
    redemption = invite.redemption
    if redemption is None:
        prior_rows = tuple(row for row in (acl, directory) if row is not None)
        if any(row.removed_at is None for row in prior_rows):
            raise OrgInviteSeatRejected()
        occupied = (*allocated, *(row.added_at for row in prior_rows))
        redemption = InviteSeatRedemption(uid, _next_added_at(now, occupied), acl, directory)
        records.bind(invite, redemption)
    elif redemption.uid != uid or redemption.added_at in allocated:
        raise OrgInviteSeatRejected()

    acl_target = SpaceMember(principal, "ro", binding.owner, redemption.added_at, None)
    dir_target = SpaceMember(principal, "rw", binding.owner, redemption.added_at, None)
    if (
        acl not in (redemption.previous_acl, acl_target)
        or directory not in (redemption.previous_directory, dir_target)
        or (directory == dir_target and acl != acl_target)
    ):
        raise OrgInviteSeatRejected()
    _commit(seats, binding.acl_space, acl_target, redemption.previous_acl, current=acl)
    if _committed_row(seats, binding.acl_space, binding.owner, principal) != acl_target:
        raise OrgInviteSeatRejected()
    _commit(seats, binding.directory_space, dir_target, redemption.previous_directory, current=directory)
    return CommittedInviteSeat(binding.directory_space, dir_target)
