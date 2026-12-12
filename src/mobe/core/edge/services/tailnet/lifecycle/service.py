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
"""Single per-home daemon tailnet lifecycle service."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.core.runtime.ports import (
    AllLocal,
    AuthoritySeed,
    Binding,
    CreateReceipt,
    DeviceKeyMaterial,
    InviteGrant,
    InviteReceipt,
    JoinEntry,
    JoinReceipt,
    MembershipSnapshot,
    Op,
    PreparedSpaceImport,
    Readiness,
    RootSpace,
    Scope,
    StatusSelection,
    TailnetDeviceKeyPort,
)

from ..receipts import plan_startup_imports, replay_startup_receipts
from ..sidecar import DeviceKeyReader, SidecarRpc
from .bind import bind as bind_scope_impl
from .create import create_tailnet
from .invite import invite_tailnet
from .join import (
    announce_join as announce_join_impl,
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


def _page(raw: dict, tailnet_id: str, after: str) -> tuple[list[dict], str]:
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
            or set(row) not in (_FIELDS, _FIELDS | {"boundSubject"})
            or any(not isinstance(value, str) for value in row.values())
            or row["tailnetId"] != tailnet_id
            or not row["spaceId"]
            or not row["generation"]
            or row["inviteId"] <= after
            or row["state"] not in ("issued", "redeemed", "withdrawn")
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
            or (row["state"] == "issued" and any(identity))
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

    def invitation_decisions(
        self, tailnet_id: str, after: str = ""
    ) -> tuple[list[dict], str]:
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

    def child_admission(self, target: Binding, owner: str) -> tuple[str, str] | None:
        if target.kind != "sub" or target.local_scope_id == target.tailnet_id:
            raise ValueError("Expected inherited organization binding")
        after = ""
        deadline = time.monotonic() + 1.0
        while True:
            rows, after = self.invitation_decisions(target.tailnet_id, after)
            for row in rows:
                if (
                    row["state"] == "redeemed"
                    and row["spaceId"] == target.local_scope_id
                    and row["owner"] == owner
                ):
                    return row["inviteId"], row["generation"]
            if not after:
                return None
            if time.monotonic() >= deadline:
                raise ForwardingSidecarError(
                    "Invitation lookup timed out.", code="AUTHORITY_UNREACHABLE"
                )

    def withdraw_invitation(
        self, tailnet_id: str, invite_id: str, generation: str
    ) -> None:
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
            result.get("withdrawn") is not True
            or result.get("state") != "withdrawn"
            or result.get("tailnetId") != tailnet_id
            or result.get("inviteId") != invite_id
            or result.get("generation") != generation
            or type(result.get("consumed")) is not bool
        ):
            raise ForwardingSidecarError(
                "Invalid withdrawal receipt.", code="INVALID_STATUS"
            )

    def revoke_withdrawn_device(
        self, tailnet_id: str, device_id: str, revision: int, op: Op
    ) -> None:
        self._rpc.request(
            "member-revoke",
            {
                "operationId": op.operation_id,
                "tailnetId": tailnet_id,
                "deviceIds": [device_id],
                "expectedRevision": revision,
                "confirmed": True,
                "reason": "invite-withdrawn",
            },
            deadline=op.deadline,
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
                self.bind(RootSpace(tailnet_id))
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
