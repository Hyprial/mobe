# Decision record (tailnet-module-unification slice 1, 2026-12-12):
# - Centralizes initialization receipt storage, idempotent replay, offline
#   legacy directory row parsing, and permanent redemption code classification
#   under core/edge/services/tailnet/receipts/ while preserving the exact
#   on-disk paths (<home>/tailnet/migration/<sha256>.json) and JSON schema.
"""Initialization receipts and offline directory row parsing."""

from __future__ import annotations

from datetime import UTC, datetime
import threading
import time
import hashlib
import json
from pathlib import Path

from ..maintenance import (
    durable_json_write as atomic_json_write,
    parse_updated_at,
    pin_authority,
)
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.identity import (
    DirectoryDevice,
)

EXPIRED_REDEMPTION_TEXT = (
    "The recorded invite expired (stage=invite-redemption); "
    "retry with a fresh invite from the same authority."
)

PERMANENT_REDEMPTION_CODES = frozenset(
    {
        "INVITE_EXPIRED",
        "INVITE_INVALID",
        "INVITE_CONSUMED",
        "INVITE_WITHDRAWN",
        "INVITE_VERSION_UNSUPPORTED",
        "MEMBER_CONFLICT",
        "OPERATION_CONFLICT",
    }
)


def parse_legacy_member(value: dict, *, check_address=None) -> dict:
    """Parse one legacy directory device row for offline one-time import."""
    raw = dict(value)
    raw["clientPublicByServer"] = {}
    updated_at = (
        raw.get("updatedAt")
        if parse_updated_at(raw.get("updatedAt")) is not None
        else None
    )
    if updated_at is None:
        raw["updatedAt"] = "1970-01-01T00:00:00Z"
    device = DirectoryDevice.from_record(raw)
    if check_address is not None and not check_address(
        device.address, device.server_public
    ):
        raise ValueError("address/server mismatch")
    return {
        "owner": device.owner.removeprefix("user:"),
        "deviceId": device.device_id,
        "masterPublic": device.client_public,
        "serverPublic": device.server_public,
        "clientPublicByServer": {},
        "address": device.address,
        "state": "active",
        "revision": 1,
        "updatedAt": updated_at,
    }


def receipt_path(home: Path, tailnet_id: str) -> Path:
    digest = hashlib.sha256(tailnet_id.encode()).hexdigest()
    return Path(home) / "tailnet" / "migration" / (digest + ".json")


def read_receipts(home: Path) -> dict[str, dict]:
    receipts: dict[str, dict] = {}
    for path in (Path(home) / "tailnet" / "migration").glob("*.json"):
        receipt = json.loads(path.read_text())
        receipts[receipt["params"]["tailnetId"]] = receipt
    return receipts


def read_receipt(home: Path, tailnet_id: str) -> dict | None:
    path = receipt_path(home, tailnet_id)
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def initialize_once(
    home: Path,
    params: dict,
    rpc,
    *,
    initialized: bool,
    diagnostics=None,
    completed_join: dict | None = None,
) -> None:
    """Persist and idempotently replay one tailnet initialization or redemption."""
    path = receipt_path(home, params["tailnetId"])
    receipt = read_receipt(home, params["tailnetId"])
    if receipt and receipt["state"] == "complete":
        if not initialized:
            raise ForwardingSidecarError(
                "Membership store is missing after completed migration; restore its backup.",
                code="MEMBERSHIP_NOT_INITIALIZED",
            )
        return
    if receipt and receipt["state"] == "skipped":
        return
    if receipt is None:
        receipt = {
            "state": "pending",
            "params": params,
            "diagnostics": diagnostics or {},
        }
        atomic_json_write(path, receipt)
    pin_authority(home, params["tailnetId"], receipt["params"]["authority"])
    try:
        if "redemption" in receipt:
            rpc("invite-redeem", receipt["redemption"])
        else:
            rpc("membership-init", receipt["params"])
    except ForwardingSidecarError as error:
        receipt["lastError"] = {
            "code": error.code,
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        if completed_join is not None and stale_redemption_code(receipt) is not None:
            atomic_json_write(path, completed_join)
        else:
            atomic_json_write(path, receipt)
        if "redemption" in receipt and error.code == "INVITE_EXPIRED":
            raise ForwardingSidecarError(
                EXPIRED_REDEMPTION_TEXT,
                code=error.code,
                details=error.details,
                cause=error.cause,
            ) from error
        raise
    receipt.pop("lastError", None)
    receipt["state"] = "complete"
    atomic_json_write(path, receipt)


def stale_redemption_code(receipt: dict) -> str | None:
    """The permanent failure code of a pending redemption receipt, or None when replayable."""
    if receipt.get("state") == "complete" or "redemption" not in receipt:
        return None
    code = (receipt.get("lastError") or {}).get("code")
    return code if code in PERMANENT_REDEMPTION_CODES else None


def stale_redemption_error(code: str) -> str:
    """The degraded-record text for a stale receipt."""
    if code == "INVITE_EXPIRED":
        return EXPIRED_REDEMPTION_TEXT
    return (
        f"The recorded invite was refused with {code} (stage=invite-redemption); "
        "retry with a fresh invite from the same authority."
    )


def recompute_receipt(
    home: Path,
    tailnet_id: str,
    receipt: dict,
    params: dict,
    diagnostics: dict,
) -> None:
    """Rewrite an advisory receipt to the recomputed request; keep lastError and old params."""
    if receipt.get("state") == "pending" and receipt["params"] == params:
        return
    diagnostics = dict(diagnostics)
    if receipt["params"] != params:
        diagnostics["supersededParams"] = {
            "params": receipt["params"],
            "reason": "recomputed-on-startup",
            "previousState": receipt.get("state"),
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
    receipt = {
        key: value
        for key, value in receipt.items()
        if key not in ("skipReason", "skippedAt")
    }
    receipt.update(state="pending", params=params, diagnostics=diagnostics)
    atomic_json_write(receipt_path(home, tailnet_id), receipt)


def skip_receipt(home: Path, tailnet_id: str, receipt: dict, reason: str) -> None:
    receipt.update(
        state="skipped",
        skipReason=reason,
        skippedAt=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    atomic_json_write(receipt_path(home, tailnet_id), receipt)


DEGRADED_REDEMPTION_FILE = "redemption-degraded.json"
RETRY_BASE_MS = 30_000
RETRY_MAX_MS = 600_000
_REDEMPTION_LOCK = threading.Lock()


def degraded_redemption_path(home: Path) -> Path:
    return Path(home) / "tailnet" / DEGRADED_REDEMPTION_FILE


def redemption_retry_delay_ms(attempts: int) -> int:
    return min(RETRY_BASE_MS * 2 ** max(attempts - 1, 0), RETRY_MAX_MS)


def read_degraded_redemption(home: Path) -> dict | None:
    """The durable degraded-redemption record, or None when absent/unreadable."""
    try:
        record = json.loads(degraded_redemption_path(home).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("tailnetId"), str):
        return None
    if not isinstance(record.get("attempts"), int) or record["attempts"] < 1:
        return None
    if record.get("code") in PERMANENT_REDEMPTION_CODES:
        record["retryable"] = False
        record["nextAttemptAtMs"] = None
    else:
        record.setdefault("retryable", True)
    return record


def record_degraded_redemption(
    home: Path, *, tailnet_id: str, invite_id: str | None, code: str, error: str
) -> dict:
    """Count one more failed redemption attempt and arm the next bounded-backoff retry.

    A permanent code (PERMANENT_REDEMPTION_CODES) arms no retry: the record says
    ``retryable: false`` with ``nextAttemptAtMs: null``. Another tailnet's record
    is kept (and the returned record not written) unless it is stale and this
    one is retryable.
    """
    now = datetime.now(UTC).isoformat(timespec="seconds")
    retryable = code not in PERMANENT_REDEMPTION_CODES
    with _REDEMPTION_LOCK:
        previous = read_degraded_redemption(home)
        other = previous is not None and previous["tailnetId"] != tailnet_id
        same = previous if previous is not None and not other else None
        attempts = (same["attempts"] if same else 0) + 1
        record = {
            "tailnetId": tailnet_id,
            "inviteId": invite_id,
            "code": code,
            "error": error[:500],
            "attempts": attempts,
            "firstAt": same["firstAt"] if same and same.get("firstAt") else now,
            "lastAt": now,
            "retryable": retryable,
            "nextAttemptAtMs": (
                time.time_ns() // 1_000_000 + redemption_retry_delay_ms(attempts)
                if retryable
                else None
            ),
        }
        if not other or (retryable and previous.get("retryable") is False):
            atomic_json_write(degraded_redemption_path(home), record)
    return record


def clear_degraded_redemption(
    home: Path, *, tailnet_id: str | None = None
) -> dict | None:
    """Remove the degraded record (only ``tailnet_id``'s when given); return what was removed."""
    with _REDEMPTION_LOCK:
        previous = read_degraded_redemption(home)
        if tailnet_id is not None and (
            previous is None or previous["tailnetId"] != tailnet_id
        ):
            return None
        try:
            degraded_redemption_path(home).unlink()
        except OSError:
            pass
    return previous


DEGRADED_DETAIL = (
    "pending org invite redemption is degraded; the daemon serves and the "
    "redemption retries with bounded backoff until the authority is reachable"
)
STALE_DETAIL = (
    "the recorded org invite cannot be redeemed; the daemon serves and does not "
    "replay it; join again with a fresh invite from the same authority"
)
