# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Implements the single per-home edge TailnetService injected by core/app
#   into org, service_grants, orgfs_bridge, forwarding, and startup transport
#   consumers.  Covers slice 1 operations (bind, status, create, projections,
#   device key reading, and prepared-input startup receipt planning/replay).
# - Never imports or calls OrgFS or app._start_forwarding_supervisor directly
#   for startup planning; callers pass prepared immutable space snapshots down.
# Decision record (tailnet-module-unification slice 2, 2026-12-12):
# - Exposes immutable typed invite, join, and bounded-backoff degraded
#   redemption retry on TailnetService with zero upward calls or callbacks.
# Decision record (tailnet-module-unification slice 3, 2026-12-13):
# - Exposes TailnetLeavePort (leave, authority_pin, clear_local_redemption)
#   and TailnetRevokePort (revoke_devices, prepare_revoke, commit_revoke,
#   mark_revoke_projected, pending_self_leaves, forget_removals) delegating
#   into lifecycle/departure/ without adding direct files to lifecycle/.
# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Exposes TailnetDestroyPort (destroy) and TailnetAdmissionPort
#   (fetch_admission_description) on TailnetService.
"""Single per-home daemon tailnet lifecycle service."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    AllLocal,
    AuthoritySeed,
    Binding,
    ConfirmedDevices,
    CreateReceipt,
    DeleteConfirmation,
    DestroyReceipt,
    DeviceKeyMaterial,
    InviteGrant,
    InviteReceipt,
    JoinEntry,
    JoinReceipt,
    LeaveReason,
    LeaveReceipt,
    LocalReferences,
    MembershipSnapshot,
    Op,
    PreparedSpaceImport,
    Readiness,
    RevokePlan,
    RevokeReceipt,
    RevokeRequest,
    Scope,
    StatusSelection,
    TailnetDeviceKeyPort,
)

from ..receipts import plan_startup_imports, replay_startup_receipts
from ..sidecar import DeviceKeyReader, SidecarRpc
from .bind import bind as bind_scope_impl
from .create import create_tailnet
from .departure import (
    authority_pin as authority_pin_impl,
    clear_local_redemption as clear_local_redemption_impl,
    commit_revoke as commit_revoke_impl,
    destroy_tailnet,
    forget_removals as forget_removals_impl,
    leave_tailnet,
    mark_revoke_projected as mark_revoke_projected_impl,
    pending_self_leaves as pending_self_leaves_impl,
    prepare_revoke as prepare_revoke_impl,
    revoke_devices as revoke_devices_impl,
)
from .invite import invite_tailnet
from .join import (
    announce_join as announce_join_impl,
    confirm_invitation as confirm_invitation_impl,
    join_tailnet,
    retry_degraded_redemption as retry_degraded_redemption_impl,
)
from .projection import (
    candidates as project_candidates,
    owner_for_key as project_owner_for_key,
    readiness_from_observation,
    snapshot_from_raw,
)


_FIELDS = {
    "tailnetId",
    "spaceId",
    "inviteId",
    "generation",
    "state",
    "owner",
    "deviceId",
    "peer",
    "masterPublic",
    "serverPublic",
}


def _decision_shape(row: dict[str, Any]) -> bool:
    if set(row) in (_FIELDS, _FIELDS | {"boundSubject"}):
        return all(isinstance(value, str) for value in row.values())
    projected = _FIELDS | {"revision", "active"}
    if (
        set(row) not in (projected, projected | {"confirmedV1"})
        or not all(isinstance(row[key], str) for key in _FIELDS)
        or type(row["revision"]) is not int
        or not 0 < row["revision"] < 2**53
        or type(row["active"]) is not bool
        or (row["active"] and row["state"] == "withdrawn")
    ):
        return False
    if "confirmedV1" not in row:
        return True
    value = row["confirmedV1"]
    return (
        row["state"] in {"redeemed", "withdrawn"} and bool(row["deviceId"])
        and isinstance(value, dict)
        and set(value) == {"revision", "aclSpaceId", "inviteDigest", "expiresAtMs"}
        and type(value["revision"]) is int and 0 < value["revision"] <= row["revision"]
        and (not row["active"] or value["revision"] == row["revision"])
        and isinstance(value["aclSpaceId"], str) and bool(value["aclSpaceId"])
        and isinstance(value["inviteDigest"], str)
        and re.fullmatch("[a-f0-9]{64}", value["inviteDigest"]) is not None
        and type(value["expiresAtMs"]) is int and 0 < value["expiresAtMs"] < 2**53
    )


def _page(raw: dict, tailnet_id: str, after: str) -> tuple[list[dict[str, Any]], str]:
    decisions, cursor = raw.get("decisions"), raw.get("next")
    if (
        set(raw) != {"decisions", "next"}
        or not isinstance(decisions, list)
        or len(decisions) > 64
    ):
        raise ValueError("invalid decision page")
    for row in decisions:
        if (
            not isinstance(row, dict)
            or not _decision_shape(row)
            or row["tailnetId"] != tailnet_id
            or not row["spaceId"]
            or not row["generation"]
            or row["inviteId"] <= after
            or row["state"] not in ("issued", "redeemed", "withdrawn", "expired")
            or (
                "boundSubject" in row
                and (not row["boundSubject"] or row["boundSubject"].startswith("user:"))
            )
        ):
            raise ValueError("invalid decision")
        identity = [
            row[key]
            for key in ("owner", "deviceId", "peer", "masterPublic", "serverPublic")
        ]
        if (
            any(identity) != all(identity)
            or (row["state"] in ("issued", "expired") and any(identity))
            or (row["state"] == "redeemed" and not all(identity))
        ):
            raise ValueError("invalid decision consumer")
        after = row["inviteId"]
    if cursor != "" and (not decisions or cursor != after):
        raise ValueError("invalid decision cursor")
    return decisions, cursor


class TailnetService:
    """Per-home tailnet service backing bind, status/projections, create, invite, and join."""

    def __init__(
        self,
        *,
        home: Path,
        get_supervisor: Callable[[], Any] | None = None,
        rpc: Callable[..., dict[str, Any]] | None = None,
        keys: TailnetDeviceKeyPort | None = None,
        own_address: Callable[[], str | None] | None = None,
        logger: Callable[..., None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._home = Path(home)
        self._keys: TailnetDeviceKeyPort = (
            keys
            if keys is not None
            else DeviceKeyReader(self._home, own_address=own_address)
        )
        self._rpc = SidecarRpc(
            get_supervisor=get_supervisor,
            rpc=rpc,
        )
        self._log = logger
        self._clock = clock

    @property
    def home(self) -> Path:
        return self._home

    def bind(self, scope: Scope) -> Binding:
        return bind_scope_impl(scope)

    def read_device_identity(self) -> DeviceKeyMaterial | None:
        return self._keys.read_device_identity()

    def read_own_address(self) -> str | None:
        return self._keys.read_own_address()

    def status(
        self,
        selection: StatusSelection,
        deadline: float | None = None,
    ) -> MembershipSnapshot:
        if not isinstance(selection, (AllLocal, Binding)):
            raise TypeError(f"unsupported status selection: {type(selection).__name__}")
        if isinstance(selection, Binding) and not selection.tailnet_id:
            raise ValueError("status selection Binding.tailnet_id must be non-empty")
        if not self._rpc.available():
            return MembershipSnapshot(
                source="unavailable",
                selection=selection,
                readiness=Readiness(sidecar=False, control=False, member=False),
                tailnets=(),
            )
        params = (
            {}
            if isinstance(selection, AllLocal)
            else {"tailnetId": selection.tailnet_id}
        )
        raw = self._rpc.request(
            "membership-status",
            params,
            deadline=deadline,
        )
        return snapshot_from_raw(raw, selection=selection)

    def allow_replica(self, target: Binding, owner: str, peer: str) -> dict[str, Any]:
        return self._rpc.request(
            "replica-allow", {"tailnetId": target.tailnet_id, "owner": owner, "peer": peer}, deadline=10.0,
        )

    def offer_replica(self, target: Binding, authority: Mapping[str, Any]) -> None:
        self._rpc.request(
            "replica-offer", {"tailnetId": target.tailnet_id, "authority": dict(authority)}, deadline=30.0,
        )

    def set_authorities(self, target: Binding, device_ids: tuple[str, ...]) -> None:
        if not target.owns_network or not target.tailnet_id:
            raise ValueError("Only a root network can change authorities")
        params = {"tailnetId": target.tailnet_id, "deviceIds": sorted(device_ids)}
        result = self._rpc.request("authority-set", params, deadline=10.0)
        if result != params:
            raise ForwardingSidecarError("Unexpected authority set response.", code="INVALID_STATUS")

    def create(
        self,
        target: Binding,
        seed: AuthoritySeed,
        op: Op,
    ) -> CreateReceipt:
        return create_tailnet(
            home=self._home,
            target=target,
            seed=seed,
            op=op,
            keys=self._keys,
            rpc=self._rpc,
            status_reader=self.status,
        )

    def invite(
        self,
        target: Binding,
        grant: InviteGrant,
        op: Op,
    ) -> InviteReceipt:
        return invite_tailnet(
            target=target,
            grant=grant,
            op=op,
            rpc=self._rpc,
        )

    def join(
        self,
        target: Binding,
        entry: JoinEntry,
        op: Op,
    ) -> JoinReceipt:
        return join_tailnet(
            home=self._home,
            target=target,
            entry=entry,
            op=op,
            keys=self._keys,
            rpc=self._rpc,
            status_reader=self.status,
            clock=self._clock,
        )

    def announce_join(
        self, receipt: JoinReceipt, *, address: str | None, deadline: float | None,
    ) -> JoinReceipt:
        return announce_join_impl(
            receipt, address=address, deadline=deadline, keys=self._keys, rpc=self._rpc,
        )

    def leave(
        self,
        target: Binding,
        reason: LeaveReason,
        references: LocalReferences,
        op: Op,
        *,
        clear_local_state: bool = True,
    ) -> LeaveReceipt:
        return leave_tailnet(
            home=self._home,
            target=target,
            reason=reason,
            references=references,
            op=op,
            rpc=self._rpc,
            clear_local_state=clear_local_state,
        )

    def authority_pin(self, target: Binding) -> str | None:
        return authority_pin_impl(home=self._home, target=target)

    def clear_local_redemption(
        self,
        target: Binding,
        references: LocalReferences,
    ) -> bool:
        return clear_local_redemption_impl(
            home=self._home,
            target=target,
            references=references,
        )

    def revoke_devices(
        self,
        target: Binding,
        selection: ConfirmedDevices,
        op: Op,
    ) -> RevokeReceipt:
        return revoke_devices_impl(
            target=target,
            selection=selection,
            op=op,
            rpc=self._rpc,
        )

    def prepare_revoke(
        self,
        target: Binding,
        request: RevokeRequest,
        *,
        confirmed: bool,
        operation_id: str | None,
        device_ids: tuple[str, ...] | None,
        seat_snapshot: Mapping[str, Mapping[str, Any]] | None,
        local_device: str,
        operator: str,
        track_projection: bool = True,
        require_seat: bool = False,
        deadline: float | None = None,
    ) -> RevokePlan:
        return prepare_revoke_impl(
            home=self._home,
            rpc=self._rpc,
            target=target,
            request=request,
            confirmed=confirmed,
            operation_id=operation_id,
            device_ids=device_ids,
            seat_snapshot=seat_snapshot,
            local_device=local_device,
            operator=operator,
            track_projection=track_projection,
            require_seat=require_seat,
            deadline=deadline,
        )

    def commit_revoke(
        self,
        target: Binding,
        plan: RevokePlan,
        *,
        upper_receipt: Literal["committed", "preserved"],
        local_device: str,
        operator: str,
        seat_snapshot: Mapping[str, Mapping[str, Any]] | None = None,
        deadline: float | None = None,
    ) -> RevokeReceipt:
        return commit_revoke_impl(
            home=self._home,
            rpc=self._rpc,
            target=target,
            plan=plan,
            upper_receipt=upper_receipt,
            local_device=local_device,
            operator=operator,
            seat_snapshot=seat_snapshot,
            deadline=deadline,
        )

    def mark_revoke_projected(
        self,
        target: Binding,
        receipt: RevokePlan | RevokeReceipt,
        *,
        seat_snapshot: Mapping[str, Mapping[str, Any]],
        local_device: str,
        operator: str,
        deadline: float | None = None,
    ) -> RevokeReceipt:
        return mark_revoke_projected_impl(
            home=self._home,
            rpc=self._rpc,
            target=target,
            receipt=receipt,
            seat_snapshot=seat_snapshot,
            local_device=local_device,
            operator=operator,
            deadline=deadline,
        )

    def pending_self_leaves(self, target: Binding) -> tuple[str, ...]:
        return pending_self_leaves_impl(home=self._home, target=target)

    def forget_removals(self, target: Binding) -> int:
        return forget_removals_impl(home=self._home, target=target)

    def destroy(
        self,
        target: Binding,
        confirmation: DeleteConfirmation | None,
        op: Op,
    ) -> DestroyReceipt:
        return destroy_tailnet(
            target=target,
            confirmation=confirmation,
            op=op,
            rpc=self._rpc,
        )

    def fetch_admission_description(
        self,
        target: Binding,
        space_id: str,
        deadline: float | None = None,
    ) -> Mapping[str, Any]:
        if not isinstance(target, Binding):
            raise TypeError(f"target must be a Binding, got {type(target).__name__}")
        if not target.tailnet_id or not isinstance(space_id, str) or not space_id:
            raise ValueError("tailnet_id and space_id must be non-empty strings")
        return self._rpc.request(
            "org-admission-fetch",
            {"tailnetId": target.tailnet_id, "spaceId": space_id},
            deadline=deadline,
        )

    def fetch_dm_roster(
        self, target: Binding, deadline: float | None = None, *, signing_keys: bool = False,
    ) -> Mapping[str, Any]:
        if not isinstance(target, Binding) or not target.local_scope_id or not target.tailnet_id:
            raise ValueError("Expected a bound scope")
        return self._rpc.request(
            "dm-roster",
            {"tailnetId": target.tailnet_id, "spaceId": target.local_scope_id,
             **({"signingKeys": True} if signing_keys else {})},
            deadline=deadline,
        )

    def set_signing_key(self, device_uid: str, public_key: str, *, deadline: float) -> None:
        params = {"deviceUid": device_uid, "publicKey": public_key}
        if self._rpc.request("signing-key-set", params, deadline=deadline) != params:
            raise ForwardingSidecarError("Invalid signing key response.", code="BAD_REQUEST")

    def dm_seal(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        return self._rpc.request("dm-seal", params, deadline=deadline)

    def dm_open(self, params: Mapping[str, Any], *, deadline: float | None = None) -> dict[str, Any]:
        return self._rpc.request("dm-open", params, deadline=deadline)

    def retry_degraded_redemption(
        self,
        *,
        deadline: float | None = None,
        now_ms: int | None = None,
        log: Callable[..., None] | None = None,
    ) -> bool:
        return retry_degraded_redemption_impl(
            home=self._home,
            rpc=self._rpc,
            deadline=deadline,
            now_ms=now_ms,
            log=log if log is not None else self._log,
        )

    @property
    def invite_preview_capable(self) -> bool:
        return self._rpc.invite_preview_capable

    def project_invitation(self, params: Mapping[str, Any], *, invalidate: bool) -> dict[str, Any]:
        op = "invite-invalidate-v1" if invalidate else "invite-project-v1"
        result = self._rpc.request(op, params, deadline=10.0)
        expected = {k: params[k] for k in ("tailnetId", "spaceId", "inviteId", "generation")}
        expected.update(revision=params["expectedRevision"] + 1, active=not invalidate)
        if result != expected or type(result["revision"]) is not int or type(result["active"]) is not bool:
            raise ForwardingSidecarError("Projection receipt mismatch.", code="INVALID_STATUS")
        return result

    def preview_invitation(self, invite: Mapping[str, Any], digest: str) -> dict[str, Any]:
        return self._rpc.request(
            "invite-preview-v1", {"invite": dict(invite), "inviteDigest": digest}, deadline=35.0,
        )

    def confirm_invitation(
        self, target: Binding, invite: Mapping[str, Any], digest: str, proof: str, op: Op,
    ) -> JoinReceipt:
        return confirm_invitation_impl(self._home, target, invite, digest, proof, op, self._rpc)

    def invitation_decisions(
        self, tailnet_id: str, after: str = ""
    ) -> tuple[list[dict[str, Any]], str]:
        params = {"tailnetId": tailnet_id}
        if after:
            params["after"] = after
        raw = self._rpc.request("invite-decisions", params, deadline=1.0)
        try:
            return _page(raw, tailnet_id, after)
        except (AttributeError, TypeError, ValueError) as error:
            raise ForwardingSidecarError(
                "Invalid invitation decisions.", code="INVALID_STATUS"
            ) from error

    def withdraw_invitation(self, tailnet_id: str, invite_id: str, generation: str) -> None:
        self.withdraw_invitation_receipt(tailnet_id, invite_id, generation)

    def withdraw_invitation_receipt(
        self, tailnet_id: str, invite_id: str, generation: str
    ) -> dict[str, str]:
        digest = hashlib.sha256(
            f"{tailnet_id}\0{invite_id}\0{generation}".encode()
        ).hexdigest()
        result = self._rpc.request(
            "invite-withdraw",
            {
                "operationId": f"withdraw-invite-{digest}",
                "tailnetId": tailnet_id,
                "inviteId": invite_id,
                "generation": generation,
            },
            deadline=1.0,
        )
        if (
            not isinstance(result, dict)
            or set(result) != _FIELDS | {"withdrawn", "consumed"}
            or result["withdrawn"] is not True
            or result["state"] != "withdrawn"
            or result["inviteId"] != invite_id
            or result["generation"] != generation
            or result["consumed"] is not bool(result["deviceId"])
        ):
            raise ForwardingSidecarError("Invalid withdrawal receipt.", code="INVALID_STATUS")
        row = {key: result[key] for key in _FIELDS}
        try:
            _page({"decisions": [row], "next": ""}, tailnet_id, "")
        except (TypeError, ValueError) as error:
            raise ForwardingSidecarError("Invalid withdrawal receipt.", code="INVALID_STATUS") from error
        return row

    def revoke_withdrawn_device(
        self, tailnet_id: str, device_id: str, revision: int, op: Op
    ) -> None:
        self.revoke_devices(
            self.bind(Scope(local_scope_id=tailnet_id)),
            ConfirmedDevices(
                device_ids=(device_id,),
                expected_revision=revision,
                authority_device_id="",
                target_identity_digests={},
                target_key_digests=(),
                reason="invite-withdrawn",
                confirmed=True,
            ),
            op,
        )

    def candidates(
        self,
        *,
        exclude_tailnet_id: str | None = None,
        tailnet_id: str | None = None,
        deadline: float | None = None,
        best_effort: bool = False,
    ) -> dict[str, str]:
        if best_effort and not self._rpc.available():
            return {}
        try:
            identity = self._keys.read_device_identity()
            if identity is None:
                if best_effort:
                    return {}
                raise ForwardingSidecarError(
                    "no device record under the mobe home; run login to provision the device key first",
                    code="DEVICE_RECORD_MISSING",
                )
            selection = (
                self.bind(Scope(local_scope_id=tailnet_id))
                if tailnet_id is not None
                else AllLocal()
            )
            snapshot = self.status(selection, deadline=deadline)
            if snapshot.source == "unavailable":
                if best_effort:
                    return {}
                raise ForwardingSidecarError(
                    "Tailnet sidecar unavailable.",
                    code="MEMBERSHIP_NOT_INITIALIZED",
                )
            return project_candidates(
                snapshot,
                master_public=identity.client_public,
                device_id=identity.device_id,
                exclude_tailnet_id=exclude_tailnet_id,
            )
        except Exception as error:
            if not best_effort:
                raise
            if self._log is not None:
                self._log(
                    "warn",
                    "org",
                    "tailnet.projection.failed",
                    code=getattr(error, "code", "MEMBERSHIP_UNAVAILABLE"),
                )
            return {}

    def owner_for_key(
        self,
        key: str,
        *,
        deadline: float | None = None,
    ) -> str | None:
        identity = self._keys.read_device_identity()
        if identity is None:
            return None
        snapshot = self.status(AllLocal(), deadline=deadline)
        return project_owner_for_key(snapshot, key, identity.server_public)

    def readiness(
        self,
        *,
        zenoh_active: bool = False,
        orgfs_active: bool = False,
    ) -> dict[str, Any]:
        current, observation = self._rpc.current_observation()
        return readiness_from_observation(
            current=current,
            observation=observation,
            zenoh_active=zenoh_active,
            orgfs_active=orgfs_active,
        )

    def plan_startup_imports(
        self,
        *,
        spaces: Sequence[PreparedSpaceImport],
        log: Callable[..., None] | None = None,
    ) -> list[dict[str, Any]]:
        return plan_startup_imports(
            home=self._home,
            identity=self._keys.read_device_identity(),
            spaces=spaces,
            log=log if log is not None else self._log,
        )

    def replay_startup_receipts(
        self,
        *,
        plans: Sequence[dict[str, Any]],
        snapshot: MembershipSnapshot | None = None,
        log: Callable[..., None] | None = None,
    ) -> None:
        if snapshot is None:
            snapshot = self.status(AllLocal())
        if snapshot.source == "unavailable":
            return
        replay_startup_receipts(
            statuses={row.tailnet_id for row in snapshot.tailnets},
            home=self._home,
            identity=self._keys.read_device_identity(),
            plans=plans,
            rpc=lambda op, params: self._rpc.request(op, params),
            own_address=self._keys.read_own_address,
            log=log if log is not None else self._log,
        )


__all__ = ["TailnetService"]
