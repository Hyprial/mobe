"""Authority-side OrgFS seat and device evidence for S2."""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from mobe.kernel import ORGFS_CONTENT_PENDING, RequestPortError

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _daemon_runner import IsolatedDaemon  # noqa: E402
from _org_network_membership_auth import ScenarioFailure  # noqa: E402
from _org_network_membership_probes import daemon_request  # noqa: E402

SEAT_PUBLICATION_TIMEOUT_SECONDS = 30.0


def read_authority_account_seats(
    daemon: IsolatedDaemon,
    space_id: str,
    owner: str,
    device_slots: Mapping[str, str],
    *,
    request_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Count account seats and live device documents on the authority using run-relative IDs."""

    call = request_fn or daemon_request
    users = {owner, f"user:{owner}"}
    members = call(daemon, "orgfs.members", {"spaceId": space_id}).get("members")
    if not isinstance(members, list):
        raise ScenarioFailure(
            "authority returned an invalid OrgFS member document", step="step3-convergence",
            item="seat", code="ORGFS_MEMBERS_INVALID",
        )
    seats = [row for row in members if isinstance(row, Mapping) and row.get("user") in users]
    if not seats:
        return {"seatCount": 0, "devicesPerSeat": []}

    directory = f"directory/devices/{owner}"
    try:
        nodes = call(daemon, "orgfs.ls", {"spaceId": space_id, "path": directory}).get("nodes")
    except RequestPortError as error:
        if error.code != "unknown-doc":
            raise
        nodes = []
    if not isinstance(nodes, list):
        raise ScenarioFailure(
            "authority returned an invalid OrgFS device directory", step="step3-convergence",
            item="seat", code="ORGFS_DEVICES_INVALID",
        )
    device_ids: set[str] = set()
    for node in nodes:
        if not isinstance(node, Mapping) or node.get("deleted") is True:
            continue
        name = node.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9._-]+\.json", name):
            continue
        try:
            response = call(daemon, "orgfs.read", {"spaceId": space_id, "path": f"{directory}/{name}", "waitSeconds": 0})
        except RequestPortError as error:
            if error.code in ("unknown-doc", ORGFS_CONTENT_PENDING):
                continue
            raise
        try:
            device = json.loads(response.get("text", ""))
        except (TypeError, ValueError):
            device = None
        if not isinstance(device, dict) or device.get("deviceId") != name.removesuffix(".json") or device.get("owner") not in users:
            raise ScenarioFailure(
                "authority device document disagreed with its OrgFS path", step="step3-convergence",
                item="seat", code="ORGFS_DEVICES_INVALID",
            )
        device_ids.add(device["deviceId"])
    aliases = sorted(device_slots[device_id] for device_id in device_ids & device_slots.keys())
    unknown_count = len(device_ids - device_slots.keys())
    aliases.extend(f"other-{index}" for index in range(1, unknown_count + 1))
    devices = {"deviceCount": len(device_ids), "deviceIds": aliases}
    return {"seatCount": len(seats), "devicesPerSeat": [devices for _ in seats]}


def wait_for_authority_account_seat(
    daemon: IsolatedDaemon, space_id: str, owner: str, device_slots: Mapping[str, str],
    evidence: dict[str, Any], *, request_fn: Callable[..., dict[str, Any]] | None = None,
) -> None:
    deadline = time.monotonic() + SEAT_PUBLICATION_TIMEOUT_SECONDS
    expected_slots = set(device_slots.values())
    while True:
        seat = read_authority_account_seats(daemon, space_id, owner, device_slots, request_fn=request_fn)
        evidence.setdefault("authoritySeatInitial", seat)
        evidence["authoritySeat"] = seat
        valid = seat["seatCount"] == 1 and expected_slots.issubset(seat["devicesPerSeat"][0]["deviceIds"])
        evidence["singleSeatPreserved"] = valid
        if valid:
            return
        remaining = deadline - time.monotonic()
        if seat["seatCount"] > 1 or remaining <= 0:
            raise ScenarioFailure(
                "converged default org seat or device count invalid",
                step="step3-convergence", item="seat", code="DEFAULT_SEAT_INVALID",
            )
        time.sleep(min(0.5, remaining))
