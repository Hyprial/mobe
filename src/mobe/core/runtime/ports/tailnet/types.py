# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Declares ONLY immutable cross-layer value types and TailnetError for the
#   unified daemon tailnet module (docs/design/tailnet-module-unification-2026-12-12.md
#   section 2).  All bind/validation/lifecycle logic lives in
#   core/edge/services/tailnet/.
# - Lives under runtime/ports/tailnet/ because runtime/ports/ already sits at
#   the 7-direct-file structural limit.
# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Adds immutable invite and join value types (InviteGrant, InviteReceipt,
#   RedeemInvite, ResumeReceipt, JoinEntry, JoinStage, JoinReceipt).
# - InviteGrant enforces the structural all-three-or-none invariant for device-
#   bound issuance (bound_owner, bound_subject, bound_client_public) so a
#   partially bound grant cannot downgrade to an unbound bearer link; wire-level
#   validation lives in core/edge/services/tailnet/.
# Decision record (tailnet-no-divergence A2, 2026-12-14):
# - Retired BindingKind, Binding.kind, UserCell, RootSpace, and SubSpace in
#   favor of a single neutral topological Scope(local_scope_id, tailnet_id,
#   owns_network, parent_scope_id) and neutral Binding without a kind field.
# - Binding enforces owning-scope ID equality in __post_init__ so an owning
#   binding cannot reference a distinct or empty network.
"""Cross-layer immutable value types for tailnet bind, status, create, invite, and join."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

SnapshotSource = Literal["sidecar", "unavailable"]
JoinStage = Literal["any", "pending", "complete"]


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return value


def _mutable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _mutable(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_mutable(item) for item in value]
    return value


class TailnetError(RuntimeError):
    """Typed tailnet port failure carrying a wire/domain code and details."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "TAILNET_ERROR",
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.details = details or {}
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Scope:
    """Neutral topological scope input for binding to a tailnet."""

    local_scope_id: str
    tailnet_id: str | None = None
    owns_network: bool = True
    parent_scope_id: str | None = None


@dataclass(frozen=True, slots=True)
class Binding:
    """Immutable scope-to-tailnet binding derived from committed topology."""

    local_scope_id: str
    network_owner_id: str
    tailnet_id: str
    owns_network: bool

    def __post_init__(self) -> None:
        if not isinstance(self.owns_network, bool):
            raise TypeError("owns_network must be a bool")
        if self.owns_network:
            for label, value in (
                ("local_scope_id", self.local_scope_id),
                ("network_owner_id", self.network_owner_id),
                ("tailnet_id", self.tailnet_id),
            ):
                if not isinstance(value, str) or not value or value.strip() != value:
                    raise ValueError(f"{label} must be a non-empty trimmed string")
            if self.local_scope_id != self.tailnet_id or self.network_owner_id != self.tailnet_id:
                raise ValueError("owning binding must match local_scope_id, network_owner_id, and tailnet_id")

    def to_dict(self) -> dict[str, Any]:
        return {
            "localScopeId": self.local_scope_id,
            "networkOwnerId": self.network_owner_id,
            "tailnetId": self.tailnet_id,
            "ownsNetwork": self.owns_network,
        }


@dataclass(frozen=True, slots=True)
class Op:
    """Caller operation id and optional wait deadline bound in seconds."""

    operation_id: str
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class AuthoritySeed:
    """Immutable upper-layer seed data for initializing an owned tailnet."""

    roster: Mapping[str, Any] | None = None
    control_port: int | None = None
    migration_source: str = "new"
    source_digest: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "roster", _freeze(self.roster))


@dataclass(frozen=True, slots=True)
class CreateReceipt:
    """Outcome of ensuring an owned tailnet exists on this home."""

    target: Binding
    operation_id: str
    created: bool
    already_initialized: bool = False
    announced: bool = False
    authority_device_id: str | None = None


@dataclass(frozen=True, slots=True)
class AllLocal:
    """Selection requesting status for every tailnet held by this home."""


StatusSelection = AllLocal | Binding


@dataclass(frozen=True, slots=True)
class DeviceKeyMaterial:
    """Read-only snapshot of this device's existing Tailcat identity keys."""

    owner: str
    device_id: str
    client_public: str
    server_public: str
    device_uid: str | None = None
    key_generation: int = 1


@dataclass(frozen=True, slots=True)
class Readiness:
    """Sidecar/control/member readiness bits reported in one status observation."""

    sidecar: bool = False
    control: bool = False
    member: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {
            "sidecar": self.sidecar,
            "control": self.control,
            "member": self.member,
        }


@dataclass(frozen=True, slots=True)
class MemberRecord:
    """Immutable view of one device row inside a tailnet roster snapshot."""

    owner: str
    device_id: str
    master_public: str
    server_public: str
    address: str
    state: str
    revision: int | None = None
    client_public_by_server: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "client_public_by_server",
            MappingProxyType(dict(self.client_public_by_server)),
        )

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "owner": self.owner,
            "deviceId": self.device_id,
            "masterPublic": self.master_public,
            "serverPublic": self.server_public,
            "address": self.address,
            "state": self.state,
            "clientPublicByServer": dict(self.client_public_by_server),
        }
        if self.revision is not None:
            row["revision"] = self.revision
        return row


@dataclass(frozen=True, slots=True)
class TailnetRow:
    """Immutable per-tailnet status row from one membership-status read.

    ``member_ready`` means a current lease or being the managing device. The devices in
    ``listed_device_ids`` are admitted by the signed device list without one, and those in
    ``removed_device_ids`` are refused although the member table still has them.
    """

    tailnet_id: str
    role: str | None
    revision: int | None
    authority_device_id: str | None
    member_ready: bool
    closed: bool | None = None
    lease_remaining_seconds: float | None = None
    active_count: int | None = None
    tombstone_count: int | None = None
    code: str | None = None
    members: tuple[MemberRecord, ...] = ()
    authority_device_ids: tuple[str, ...] = ()
    replica_peer: MemberRecord | None = None
    members_available: bool = True
    listed_device_ids: tuple[str, ...] = ()
    removed_device_ids: tuple[str, ...] = ()

    def admits(self, device_id: str) -> bool:
        """Whether this device communicates now with an active member of the table."""
        if self.member_ready is True:
            return device_id not in self.removed_device_ids
        return device_id in self.listed_device_ids

    def to_dict(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "tailnetId": self.tailnet_id,
            "role": self.role,
            "revision": self.revision,
            "authorityDeviceId": self.authority_device_id,
            "memberReady": self.member_ready,
            "leaseRemainingSeconds": self.lease_remaining_seconds,
            "activeCount": self.active_count,
            "tombstoneCount": self.tombstone_count,
            "code": self.code,
            "members": [member.to_dict() for member in self.members],
        }
        if self.closed is not None:
            row["closed"] = self.closed
        if self.listed_device_ids:
            row["listedDeviceIds"] = list(self.listed_device_ids)
        if self.removed_device_ids:
            row["removedDeviceIds"] = list(self.removed_device_ids)
        return row


@dataclass(frozen=True, slots=True)
class SignedRosterView:
    """The signed device list of one network as the local sidecar keeps it.

    ``source`` is the managing device that ``signer`` belongs to and ``changes`` are the
    declarations about signing keys; both are filled only with several managing devices.
    ``waiting`` is true while a device that may be reachable was not asked yet. ``voided``
    are devices whose row this device signed and that did not count. ``held`` are devices
    that others refuse after a removal this first device lacks, each with its signer.
    """

    signer: str | None
    rows: tuple[bytes, ...]
    source: str = ""
    changes: tuple[tuple[bytes, bytes], ...] = ()
    waiting: bool = False
    voided: tuple[str, ...] = ()
    held: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class MembershipSnapshot:
    """One read-only observation of local tailnet membership state."""

    source: SnapshotSource
    selection: StatusSelection
    readiness: Readiness
    tailnets: tuple[TailnetRow, ...] = ()

    def tailnet(self, tailnet_id: str) -> TailnetRow | None:
        for row in self.tailnets:
            if row.tailnet_id == tailnet_id:
                return row
        return None

    def active_members(
        self, *, exclude_tailnet_id: str | None = None
    ) -> tuple[MemberRecord, ...]:
        result: list[MemberRecord] = []
        for row in self.tailnets:
            if exclude_tailnet_id is not None and row.tailnet_id == exclude_tailnet_id:
                continue
            for member in row.members:
                if member.state == "active" and row.admits(member.device_id):
                    result.append(member)
        return tuple(result)

    def to_dict(self) -> dict[str, Any]:
        return {
            "readiness": self.readiness.to_dict(),
            "tailnets": [row.to_dict() for row in self.tailnets],
        }


@dataclass(frozen=True, slots=True)
class PreparedSpaceImport:
    """Immutable app-prepared OrgFS space snapshot for offline startup import."""

    space_id: str
    org: str
    owner: str
    skip_reason: str | None = None
    members: tuple[Mapping[str, Any], ...] = ()
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "members", _freeze(self.members))
        object.__setattr__(self, "diagnostics", _freeze(self.diagnostics))

    def import_rows(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Produce independent JSON values for the existing initialization receipt."""
        return _mutable(self.members), _mutable(self.diagnostics)


@dataclass(frozen=True, slots=True)
class InviteGrant:
    """Immutable authority-side invitation grant for one target scope."""

    space_id: str
    expires_at_ms: int
    bound_owner: str | None = None
    bound_subject: str | None = None
    bound_client_public: str | None = None
    existing_member: bool = False

    def __post_init__(self) -> None:
        bound = (
            self.bound_owner,
            self.bound_subject,
            self.bound_client_public,
        )
        present = sum(value is not None for value in bound)
        if type(self.existing_member) is not bool or present not in (0, 3) or (self.existing_member and present != 3):
            raise ValueError(
                "InviteGrant bound fields must all be set together or all None"
            )

    @property
    def is_bound(self) -> bool:
        return self.bound_owner is not None


@dataclass(frozen=True, slots=True)
class InviteReceipt:
    """Immutable outcome of issuing one tailnet v3 invitation."""

    target: Binding
    operation_id: str
    space_id: str
    invite_id: str
    expires_at_ms: int
    invite: Mapping[str, Any]
    bound: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "invite", _freeze(self.invite))

    def to_dict(self) -> dict[str, Any]:
        return {"invite": _mutable(self.invite)}


@dataclass(frozen=True, slots=True)
class RedeemInvite:
    """Immutable join entry redeeming one tailnet v3 invitation envelope."""

    invite: Mapping[str, Any]
    announce: bool = False
    address: str | None = None
    announce_deadline: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "invite", _freeze(self.invite))


@dataclass(frozen=True, slots=True)
class ResumeReceipt:
    """Immutable join entry resuming a persisted redemption or post-redeem stage."""

    invite_id: str | None = None
    operation_id: str | None = None
    expected_stage: JoinStage = "any"
    announce: bool = False
    address: str | None = None
    announce_deadline: float | None = None


JoinEntry = RedeemInvite | ResumeReceipt


@dataclass(frozen=True, slots=True)
class JoinReceipt:
    """Immutable outcome of executing the Tailcat stage of a tailnet join."""

    target: Binding
    operation_id: str
    invite_id: str
    redeemed: bool
    already_redeemed: bool = False
    announced: bool = False
    device_id: str | None = None
    revision: int | None = None


__all__ = [
    "AllLocal",
    "AuthoritySeed",
    "Binding",
    "CreateReceipt",
    "DeviceKeyMaterial",
    "InviteGrant",
    "InviteReceipt",
    "JoinEntry",
    "JoinReceipt",
    "JoinStage",
    "MemberRecord",
    "MembershipSnapshot",
    "Op",
    "PreparedSpaceImport",
    "Readiness",
    "RedeemInvite",
    "ResumeReceipt",
    "Scope",
    "SnapshotSource",
    "StatusSelection",
    "TailnetError",
    "TailnetRow",
]
