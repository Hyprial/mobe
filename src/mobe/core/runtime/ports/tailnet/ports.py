# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Declares narrow runtime Protocols for bind, read-only status/projection,
#   create, and typed device-key reading so the composition layer can inject
#   one per-home edge instance with least-privilege capability views.
# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Adds narrow TailnetInvitePort and TailnetJoinPort Protocols and composes
#   them into TailnetPort with immutable typed inputs and receipts.
# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Composes TailnetLeavePort and TailnetRevokePort into TailnetPort.
# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Composes TailnetDestroyPort and TailnetAdmissionPort into TailnetPort.
"""Runtime Protocols for the unified daemon tailnet lifecycle module."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from .departure import TailnetDestroyPort, TailnetLeavePort, TailnetRevokePort

from .types import (
    AuthoritySeed,
    Binding,
    CreateReceipt,
    DeviceKeyMaterial,
    InviteGrant,
    InviteReceipt,
    JoinEntry,
    JoinReceipt,
    MembershipSnapshot,
    SignedRosterView,
    Op,
    Scope,
    StatusSelection,
)


class TailnetDeviceKeyPort(Protocol):
    """Read local public identity and perform device operations through the current sidecar."""

    def read_device_identity(self) -> DeviceKeyMaterial | None: ...

    def set_signing_key(self, device_uid: str, public_key: str, *, deadline: float) -> None: ...

    def dm_seal(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...

    def dm_open(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]: ...


class TailnetBindPort(Protocol):
    """Pure scope-to-binding resolution without sidecar I/O."""

    def bind(self, scope: Scope) -> Binding: ...


class TailnetStatusPort(Protocol):
    """Observe local state. An explicit refresh fetches one bound network before reading it."""

    def read_own_address(self) -> str | None: ...

    def status(
        self,
        selection: StatusSelection,
        deadline: float | None = None,
        *,
        refresh: bool = False,
    ) -> MembershipSnapshot: ...

    def candidates(
        self,
        *,
        exclude_tailnet_id: str | None = None,
        tailnet_id: str | None = None,
        deadline: float | None = None,
        best_effort: bool = False,
    ) -> dict[str, str]: ...

    def owner_for_key(
        self,
        key: str,
        *,
        deadline: float | None = None,
    ) -> str | None: ...

    def readiness(
        self,
        *,
        zenoh_active: bool = False,
        orgfs_active: bool = False,
    ) -> dict[str, Any]: ...


class TailnetCreatePort(Protocol):
    """Authority initialization on owned tailnet bindings."""

    def allow_replica(self, target: Binding, owner: str, peer: str) -> dict[str, Any]: ...

    def offer_replica(self, target: Binding, authority: Mapping[str, Any]) -> None: ...

    def set_authorities(self, target: Binding, device_ids: tuple[str, ...]) -> None: ...

    def create(
        self,
        target: Binding,
        seed: AuthoritySeed,
        op: Op,
    ) -> CreateReceipt: ...


class TailnetInvitePort(Protocol):
    """Authority-side invitation issuance over root or inherited bindings."""

    def invite(
        self,
        target: Binding,
        grant: InviteGrant,
        op: Op,
    ) -> InviteReceipt: ...

    @property
    def invite_preview_capable(self) -> bool: ...

    def project_invitation(self, params: Mapping[str, Any], *, invalidate: bool) -> dict[str, Any]: ...

    def preview_invitation(self, invite: Mapping[str, Any], digest: str) -> dict[str, Any]: ...

    def confirm_invitation(
        self, target: Binding, invite: Mapping[str, Any], digest: str, proof: str, op: Op,
    ) -> JoinReceipt: ...

    def invitation_decisions(
        self, tailnet_id: str, after: str = ""
    ) -> tuple[list[dict[str, Any]], str]: ...

    def withdraw_invitation(self, tailnet_id: str, invite_id: str, generation: str) -> None: ...

    def withdraw_invitation_receipt(self, tailnet_id: str, invite_id: str, generation: str) -> dict[str, str]: ...

    def revoke_withdrawn_device(
        self, tailnet_id: str, device_id: str, revision: int, op: Op
    ) -> None: ...


class TailnetJoinPort(Protocol):
    """Recipient-side invitation redemption and persisted receipt recovery."""

    def join(
        self,
        target: Binding,
        entry: JoinEntry,
        op: Op,
    ) -> JoinReceipt: ...

    def announce_join(
        self, receipt: JoinReceipt, *, address: str | None, deadline: float | None,
    ) -> JoinReceipt: ...


class TailnetAdmissionPort(Protocol):
    """Read the legacy DM roster from the fixed authority, or this device's own evidence."""

    def fetch_dm_roster(self, target: Binding, deadline: float | None = None) -> Mapping[str, Any]: ...

    def read_org_evidence(self, target: Binding, deadline: float | None = None) -> Mapping[str, Any]: ...

    def read_signed_roster(self, target: Binding, deadline: float) -> SignedRosterView: ...

    def put_signed_roster(
        self, target: Binding, deadline: float, *,
        signer: str | None = None, rows: Sequence[tuple[bytes, bytes]] = (),
        changes: Sequence[tuple[bytes, bytes]] = (), first: bool = False,
    ) -> None: ...


class TailnetPort(
    TailnetBindPort,
    TailnetStatusPort,
    TailnetCreatePort,
    TailnetInvitePort,
    TailnetJoinPort,
    TailnetLeavePort,
    TailnetRevokePort,
    TailnetDestroyPort,
    TailnetAdmissionPort,
    Protocol,
):
    """Combined tailnet capability surface injected into org/app callers."""


__all__ = [
    "TailnetAdmissionPort",
    "TailnetBindPort",
    "TailnetCreatePort",
    "TailnetDestroyPort",
    "TailnetDeviceKeyPort",
    "TailnetInvitePort",
    "TailnetJoinPort",
    "TailnetLeavePort",
    "TailnetPort",
    "TailnetRevokePort",
    "TailnetStatusPort",
]
