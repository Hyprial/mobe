"""Committed local member rows and their space revision."""

from dataclasses import dataclass
from typing import Literal


AccessMode = Literal["ro", "rw"]


@dataclass(frozen=True, slots=True)
class SpaceMember:
    principal: str
    mode: AccessMode
    added_by: str
    added_at: str
    removed_at: str | None


@dataclass(frozen=True, slots=True)
class SpaceMembersSnapshot:
    """Rows and revision of one committed local view, including removed rows.

    Revision covers membership, modes, and join/removal evidence. It can also
    change on other space metadata commits. It is opaque, not ordered, and
    says nothing about freshness at another replica.
    """

    space_id: str
    owner: str
    revision: str
    rows: tuple[SpaceMember, ...]
