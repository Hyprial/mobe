"""Startup existing-receipt replay over app-prepared space inputs."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import hashlib
from pathlib import Path
from typing import Any
import uuid

from mobe.core.edge.services.forwarding.membership.hardening.authority import (
    select_authority,
)
from mobe.core.edge.services.forwarding.membership.hardening.spaces import (
    SKIP_NO_ROWS,
    SKIP_SPACE_MISSING,
)
from mobe.core.edge.services.forwarding.membership.hardening.store import store_tailnets
from mobe.core.edge.services.forwarding.membership.settings import tailnet_settings
from mobe.core.edge.services.forwarding.policy import (
    ForwardingSidecarError,
    is_managed_private_inbound_listener,
)
from mobe.core.runtime.ports import DeviceKeyMaterial, PreparedSpaceImport

from .initialization import (
    DEGRADED_DETAIL,
    STALE_DETAIL,
    clear_degraded_redemption,
    read_degraded_redemption,
    record_degraded_redemption,
    initialize_once,
    read_receipts,
    receipt_path,
    recompute_receipt,
    skip_receipt,
    stale_redemption_code,
    stale_redemption_error,
)


def validate_managed_listeners(
    listen: tuple[str, ...],
    connect: tuple[str, ...],
) -> None:
    """Validate managed-forwarding Zenoh listen/connect invariants."""
    if connect:
        raise ValueError(
            "Managed networking accepts sidecar slots only, not explicit Zenoh connect endpoints."
        )
    if any(not is_managed_private_inbound_listener(endpoint) for endpoint in listen):
        raise ValueError(
            "sidecar-managed networking requires a private Unix listener or a Windows loopback TCP listener"
        )


def plan_startup_imports(
    *,
    home: Path,
    identity: DeviceKeyMaterial | None,
    spaces: Sequence[PreparedSpaceImport],
    log: Callable[..., None] | None = None,
) -> list[dict[str, Any]]:
    """Plan pending offline directory imports from app-prepared immutable inputs."""
    if identity is None:
        return []
    settings = tailnet_settings(home)
    initialized = store_tailnets(home)
    plans: list[dict[str, Any]] = []
    advisory = {
        tailnet_id: receipt
        for tailnet_id, receipt in read_receipts(home).items()
        if tailnet_id not in initialized
        and receipt.get("state") != "complete"
        and "redemption" not in receipt
    }
    for space in spaces:
        tailnet_id = space.space_id
        receipt = advisory.pop(tailnet_id, None)
        if tailnet_id in initialized or (
            receipt is None and receipt_path(home, tailnet_id).exists()
        ):
            continue
        reason = space.skip_reason
        if receipt is not None and _is_new_create(receipt) and reason is None:
            if receipt["state"] == "pending":
                plans.append(
                    {
                        "tailnetId": tailnet_id,
                        "params": receipt["params"],
                        "diagnostics": {},
                    }
                )
            continue
        members, diagnostics = ([], {}) if reason else space.import_rows()
        if reason is None and not members:
            reason = SKIP_NO_ROWS
        if reason is not None:
            if log is not None:
                log(
                    "info",
                    "zenoh",
                    "membership.migration.skipped",
                    spaceId=tailnet_id,
                    org=space.org,
                    reason=reason,
                )
            if receipt is not None:
                skip_receipt(home, tailnet_id, receipt, reason)
            continue
        authority = select_authority(
            members,
            owner=space.owner,
            tailnet_id=tailnet_id,
            pin=settings["authorities"].get(tailnet_id),
            local_device_id=identity.device_id,
            authority_default=settings["authorityDefault"],
        )
        params = {
            "operationId": "migration-"
            + hashlib.sha256(tailnet_id.encode()).hexdigest(),
            "tailnetId": tailnet_id,
            "authority": authority,
            "migration": {
                "source": "directory-0.5.5",
                "sourceDigest": diagnostics["sourceDigest"],
                "completed": True,
            },
            "members": members if identity.device_id == authority["deviceId"] else [],
        }
        if receipt is not None:
            recompute_receipt(home, tailnet_id, receipt, params, diagnostics)
        plans.append(
            {"tailnetId": tailnet_id, "params": params, "diagnostics": diagnostics}
        )
    for tailnet_id, receipt in advisory.items():
        if receipt.get("state") != "skipped":
            skip_receipt(home, tailnet_id, receipt, SKIP_SPACE_MISSING)
            if log is not None:
                log(
                    "info",
                    "zenoh",
                    "membership.migration.skipped",
                    spaceId=tailnet_id,
                    org=None,
                    reason=SKIP_SPACE_MISSING,
                )
    return plans


def _degrade_pending(
    home: Path,
    tailnet_id: str,
    receipt: dict[str, Any],
    error: ForwardingSidecarError,
    log: Callable[..., None] | None,
) -> None:
    invite = receipt.get("redemption", {}).get("invite", {})
    record = record_degraded_redemption(
        home,
        tailnet_id=tailnet_id,
        invite_id=invite.get("inviteId") if isinstance(invite, dict) else None,
        code=error.code,
        error=str(error),
    )
    if log is not None:
        log(
            "warn",
            "zenoh",
            "membership.redemption.degraded",
            tailnetId=tailnet_id,
            code=error.code,
            error=str(error)[:300],
            attempts=record["attempts"],
            nextRetryAtMs=record["nextAttemptAtMs"],
            retryable=record["retryable"],
            detail=DEGRADED_DETAIL if record["retryable"] else STALE_DETAIL,
        )


def hold_stale_redemptions(
    home: Path,
    receipts: dict[str, dict[str, Any]],
    log: Callable[..., None] | None,
) -> None:
    for tailnet_id, receipt in sorted(receipts.items()):
        code = stale_redemption_code(receipt)
        if code is None:
            continue
        invite = receipt.get("redemption", {}).get("invite", {})
        invite_id = invite.get("inviteId") if isinstance(invite, dict) else None
        record = read_degraded_redemption(home)
        if (
            record is None
            or record["tailnetId"] != tailnet_id
            or record.get("inviteId") != invite_id
            or record.get("retryable") is not False
        ):
            record = record_degraded_redemption(
                home,
                tailnet_id=tailnet_id,
                invite_id=invite_id,
                code=code,
                error=stale_redemption_error(code),
            )
        if log is not None:
            log(
                "warn",
                "zenoh",
                "membership.redemption.degraded",
                tailnetId=tailnet_id,
                code=code,
                attempts=record["attempts"],
                nextRetryAtMs=None,
                retryable=False,
                replayed=False,
                detail=STALE_DETAIL,
            )


def replay_startup_receipts(
    *,
    home: Path,
    identity: DeviceKeyMaterial | None,
    plans: Sequence[dict[str, Any]],
    statuses: set[str],
    rpc: Callable[[str, dict[str, Any]], dict[str, Any]],
    own_address: Callable[[], str | None],
    log: Callable[..., None] | None = None,
) -> None:
    """Resume existing receipts and apply prepared offline import plans over sidecar RPC."""
    if identity is None:
        return
    receipts = read_receipts(home)
    for tailnet_id, receipt in sorted(receipts.items()):
        if (
            receipt.get("state") == "skipped"
            or stale_redemption_code(receipt) is not None
        ):
            continue
        pending_redemption = (
            receipt.get("state") != "complete" and "redemption" in receipt
        )
        if (
            receipt.get("state") == "complete"
            or "redemption" in receipt
            or tailnet_id in statuses
        ):
            try:
                initialize_once(
                    home,
                    receipt["params"],
                    rpc,
                    initialized=tailnet_id in statuses,
                )
            except ForwardingSidecarError as error:
                if not pending_redemption:
                    raise
                _degrade_pending(home, tailnet_id, receipt, error, log)
                continue
            if pending_redemption:
                clear_degraded_redemption(home, tailnet_id=tailnet_id)
    hold_stale_redemptions(home, receipts, log)
    for plan in plans:
        tailnet_id = plan["tailnetId"]
        receipt = read_receipts(home).get(tailnet_id)
        if tailnet_id in statuses or (
            receipt is not None and receipt.get("state") == "complete"
        ):
            continue
        initialize_once(
            home,
            plan["params"],
            rpc,
            initialized=False,
            diagnostics=plan["diagnostics"],
        )
        if plan["params"]["migration"]["source"] != "new":
            rpc("roster-fetch", {"tailnetId": tailnet_id})
        address = own_address()
        if not address:
            raise ForwardingSidecarError(
                "Local address not ready.", code="AUTHORITY_UNREACHABLE"
            )
        rpc(
            "member-announce",
            {
                "operationId": "announce-" + uuid.uuid4().hex,
                "tailnetId": tailnet_id,
                "address": address,
                "clientPublicByServer": {},
            },
        )


def _is_new_create(receipt: dict) -> bool:
    return receipt.get("params", {}).get("migration", {}).get("source") == "new"


def startup_exclusions(home: Path) -> tuple[set[str], set[str]]:
    """Separate full exclusions from creates needing eligibility checks but no directory rows."""
    excluded = set(store_tailnets(home))
    creates = set()
    for key, receipt in read_receipts(home).items():
        if receipt.get("state") == "complete" or "redemption" in receipt:
            excluded.add(key)
        elif _is_new_create(receipt):
            creates.add(key)
    return excluded, creates
