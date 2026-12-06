"""Local, per-space storage admission contracts; not a wire or freshness proof."""

from dataclasses import dataclass
from hashlib import sha256
import json
from typing import Literal, Protocol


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


@dataclass(frozen=True, slots=True)
class SpaceAdmissionSnapshot:
    """One complete replacement of the local space's member access modes.

    Omitted principals are not admitted by this description. An installed
    description can narrow but not widen committed membership. Protection
    rules independent of these modes still apply.
    """

    space_id: str
    owner: str
    version: int
    member_revision: str
    members: tuple[tuple[str, AccessMode], ...]

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value for value in (
            self.space_id, self.owner, self.member_revision,
        )) or type(self.version) is not int or self.version <= 0:
            raise ValueError("invalid admission snapshot identity or revision")
        modes: dict[str, AccessMode] = {}
        for principal, mode in self.members:
            if not isinstance(principal, str) or not principal or principal in modes:
                raise ValueError("invalid or duplicate admission principal")
            if mode not in ("ro", "rw"):
                raise ValueError("invalid admission mode")
            modes[principal] = mode
        object.__setattr__(self, "members", tuple(sorted(modes.items())))

    @property
    def digest(self) -> str:
        """Identify the locally installed description after a lost reply."""
        encoded = json.dumps(
            (self.space_id, self.owner, self.version, self.member_revision, self.members),
            separators=(",", ":"),
        ).encode("ascii")
        return sha256(encoded).hexdigest()


class StorageAdmissionPort(Protocol):
    """Local storage face bound to the serving writer, not a request writer."""

    def read_space_members(self, space_id: str) -> SpaceMembersSnapshot: ...

    def read_admission_snapshot(self, space_id: str) -> SpaceAdmissionSnapshot | None: ...

    def install_admission_snapshot(
        self, space_id: str, snapshot: SpaceAdmissionSnapshot, *, expected_version: int | None
    ) -> SpaceAdmissionSnapshot:
        """Replace exactly one expected version; None expects no installed snapshot."""
        ...
