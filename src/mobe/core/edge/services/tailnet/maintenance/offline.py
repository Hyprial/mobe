# Decision record (#2346): status inspects local catalogs without startup recovery.
# Authority pins hold daemon state ownership across preview, confirmation and write.
"""Operator tools for tailnets the one-time import has not migrated yet."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
from typing import Any

from mobe.core.edge.adapters.storage.replicated_spaces.interface import offline_membership_catalogs
from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.identity import org_from_space_name, read_device_record
from mobe.kernel import DaemonOwnershipBusy, DaemonStateOwnershipFence

from .settings import pin_authority, tailnet_settings
from .store import (
    AUTHORITY_KEYS,
    DEFAULT_CONTROL_PORT,
    SKIP_NO_ROWS,
    offline_rows,
    read_org_metadata,
    space_skip_reason,
    store_tailnets,
)


def read_receipt(home: Path, tailnet_id: str) -> dict | None:
    from ..receipts import receipt_path

    try:
        return json.loads(receipt_path(home, tailnet_id).read_text())
    except FileNotFoundError:
        return None


_RECOVER_CUT_FILE = "Start the daemon once, stop it, and try again."


def _status_receipt(home: Path, tailnet_id: str) -> tuple[dict | None, dict | None]:
    try:
        receipt = read_receipt(home, tailnet_id)
        if receipt is None:
            return None, None
        diagnostics = receipt.get("diagnostics", {})
        params = receipt.get("params", {})
        last_error = receipt.get("lastError")
        if not all(isinstance(section, dict) for section in (diagnostics, params)):
            raise ValueError("invalid receipt sections")
        if any(not isinstance(params.get(key, {}), dict) for key in ("migration", "authority")):
            raise ValueError("invalid receipt parameters")
        if any(not isinstance(diagnostics.get(key, []), list) for key in ("accepted", "rejected", "droppedDeviceIds")):
            raise ValueError("invalid receipt diagnostics")
        if last_error is not None and not isinstance(last_error, dict):
            raise ValueError("invalid receipt error")
        return receipt, last_error
    except (AttributeError, OSError, ValueError):
        return None, {"code": "MIGRATION_RECEIPT_INVALID", "message": "The membership migration receipt is unreadable."}


class _ProvidedCatalogs:
    def __init__(self, fs):
        self._fs = fs

    def space_ids(self):
        return tuple(space.space_id for space in self._fs.spaces())

    def inspect(self, space_id, read):
        for space in self._fs.spaces():
            if space.space_id == space_id:
                return read(self._fs, space), None
        return None, "unknown-space"


class OfflineMembership:
    def __init__(
        self,
        home: Path,
        state_dir: Path,
        *,
        runtime_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.home, self.state_dir = Path(home), Path(state_dir)
        self._runtime_factory = runtime_factory
        self.runtime = None
        self._catalogs = None
        self._fence: DaemonStateOwnershipFence | None = None
        self.skipped_spaces: list[dict[str, str]] = []

    def __enter__(self):
        record = read_device_record(self.home)
        if record is None:
            raise ForwardingSidecarError(
                "Device identity is required.", code="MEMBERSHIP_NOT_INITIALIZED"
            )
        self.record = record
        if self._runtime_factory is None:
            self._catalogs = offline_membership_catalogs(self.state_dir)
        else:
            self.runtime = self._runtime_factory(
                self.state_dir,
                node_id=record.device_id,
                author="user:" + record.owner.removeprefix("user:"),
            )
            self._catalogs = _ProvidedCatalogs(self.runtime.facade)
        return self

    def __exit__(self, *_error):
        try:
            if self.runtime is not None:
                self.runtime.close()
        finally:
            self.runtime = self._catalogs = None
            if self._fence is not None:
                self._fence.close()
                self._fence = None

    @property
    def fs(self):
        if self._catalogs is None:
            raise RuntimeError("Open the offline membership tool with a `with` block.")
        return self._catalogs

    def _acquire_pin_fence(self) -> None:
        if self._fence is not None:
            return
        try:
            self._fence = DaemonStateOwnershipFence.acquire(self.state_dir, timeout=0.0)
        except DaemonOwnershipBusy as error:
            raise ForwardingSidecarError(
                "Stop the daemon with `mobe daemon stop` before pinning authority. "
                "If another offline maintenance command holds the lock, wait for it to finish.",
                code="NETWORK_NOT_QUIESCENT",
            ) from error

    def pin_authority(
        self,
        space_id: str,
        device_id: str,
        *,
        confirmed: bool,
        control_port: int = DEFAULT_CONTROL_PORT,
    ) -> dict:
        if type(control_port) is not int or not 1 <= control_port <= 65535:
            raise ForwardingSidecarError("Invalid authority control port.", code="BAD_REQUEST")
        catalogs = self.fs
        self._acquire_pin_fence()
        if space_id not in catalogs.space_ids():
            raise ForwardingSidecarError(
                "Unknown org space; pass the spaceId, not the org name.", code="SPACE_UNKNOWN",
            )
        initialized = space_id in store_tailnets(self.home)
        source, reason = catalogs.inspect(
            space_id, lambda fs, space: self._pin_source(fs, space, initialized),
        )
        if reason is not None:
            next_step = _RECOVER_CUT_FILE if reason == "corrupt-file" else "Check `mobe org migration-status`."
            raise ForwardingSidecarError(
                f"Cannot inspect org space {space_id} ({reason}). {next_step}", code="SPACE_UNKNOWN",
            )
        if source is None:
            raise ForwardingSidecarError(
                "Unknown org space; pass the spaceId, not the org name.", code="SPACE_UNKNOWN",
            )
        if initialized:
            raise ForwardingSidecarError(
                "Membership table already exists; use `mobe org repin` for an initialized tailnet.",
                code="MEMBERSHIP_ALREADY_INITIALIZED",
            )
        org, owner, rows, rejected = source
        candidates = sorted(row["deviceId"] for row in rows if row["owner"] == owner and row.get("address"))
        selected = next((row for row in rows if row["owner"] == owner and row["deviceId"] == device_id), None)
        if selected is None or not selected.get("address"):
            message = (
                f"{device_id!r} is not an owner device row with an address in this space; "
                f"candidates: {', '.join(candidates) or '(none)'}."
            )
            matching = [row for row in rejected if row.get("path", "").rsplit("/", 1)[-1] == f"{device_id}.json"]
            if matching:
                details = ", ".join(f"{row['path']} ({row.get('reason', row['code'])})" for row in matching)
                message += f" Rejected rows: {details}."
                if any(row.get("reason") == "corrupt-file" for row in matching):
                    message += f" {_RECOVER_CUT_FILE}"
            raise ForwardingSidecarError(message, code="MEMBER_UNKNOWN")
        existing = tailnet_settings(self.home)["authorities"].get(space_id)
        pinned_device = existing.get("deviceId") if isinstance(existing, dict) else None
        if confirmed:
            authority = {key: selected[key] for key in AUTHORITY_KEYS} | {"controlPort": control_port}
            pin_authority(self.home, space_id, authority, replace=True)
            pinned_device = device_id
        return {
            "spaceId": space_id,
            "org": org,
            "owner": owner,
            "deviceId": device_id,
            "controlPort": control_port,
            "candidates": candidates,
            "pinned": confirmed,
            "pinnedDeviceId": pinned_device,
            "restartRequired": True,
        }

    @staticmethod
    def _pin_source(fs, space, initialized: bool) -> tuple[str, str, list[dict], list[dict]] | None:
        org = org_from_space_name(space.name, space_id=space.space_id)
        if org is None:
            return None
        rows, rejected = [], []
        if not initialized:
            read_org_metadata(fs, space.space_id)
            rows, diagnostics = offline_rows(fs, space)
            rejected = diagnostics["rejected"]
        return org, space.owner.removeprefix("user:"), rows, rejected

    def migration_status(self) -> list[dict]:
        settings = tailnet_settings(self.home)
        initialized = store_tailnets(self.home)
        report = []
        self.skipped_spaces = []
        for space_id in self.fs.space_ids():
            row, reason = self.fs.inspect(space_id, lambda fs, space: self._status_row(fs, space, settings, initialized))
            if reason is not None:
                self.skipped_spaces.append({"spaceId": space_id, "reason": reason})
            elif row is not None:
                report.append(row)
        return report

    def _status_row(self, fs, space, settings: dict, initialized: set[str]) -> dict | None:
        tailnet_id = space.space_id
        org = org_from_space_name(space.name, space_id=tailnet_id)
        if org is None:
            return None
        receipt, last_error = _status_receipt(self.home, tailnet_id)
        pin = settings["authorities"].get(tailnet_id)
        metadata = read_org_metadata(fs, tailnet_id)
        state = metadata.get("state")
        skip = space_skip_reason(fs, space, self.home, local_owner=self.record.owner, metadata=metadata)
        if receipt is not None:
            diagnostics = receipt.get("diagnostics", {})
        else:
            _rows, diagnostics = offline_rows(fs, space)
            if skip is None and not diagnostics.get("accepted"):
                skip = SKIP_NO_ROWS
        return {
            "spaceId": tailnet_id,
            "org": org,
            "state": state if isinstance(state, str) else None,
            "skipReason": skip,
            "pinned": pin is not None,
            "pinnedDeviceId": pin.get("deviceId") if isinstance(pin, dict) else None,
            "sidecarInitialized": tailnet_id in initialized,
            "receipt": None
            if receipt is None
            else {
                "state": receipt.get("state"),
                "source": receipt.get("params", {}).get("migration", {}).get("source"),
                "authorityDeviceId": receipt.get("params", {}).get("authority", {}).get("deviceId"),
                "skipReason": receipt.get("skipReason"),
                "superseded": "supersededParams" in receipt.get("diagnostics", {}),
            },
            "rows": {
                "accepted": list(diagnostics.get("accepted", [])),
                "rejected": list(diagnostics.get("rejected", [])),
                "dropped": list(diagnostics.get("droppedDeviceIds", [])),
            },
            "lastError": last_error,
        }


__all__ = [
    "OfflineMembership",
    "read_receipt",
]
