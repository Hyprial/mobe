# Decision record (E2E-034 per-pair forwarding slot control, 2026-12-11):
# - Isolates assert_pair_slot_control from _org_network_membership_auth.py so
#   each E2E-034 helper stays well under the 1000-line structural limit.
# - In forwarding membership projection (projection.py), only one side of a
#   pair dials the other and holds an assigned forwarding slot while the peer
#   accepts with zero assigned slots (two nodes observe 0/1 or 1/0; three nodes
#   observe 2/1/0). Checking slot assignment per pair rather than per node
#   prevents false BLOCKED verdicts on the accepting side while still verifying
#   that each joined pair has a live forwarding slot in daemon.status.
# - Returns only derived counts/booleans (pairSlotAssigned, dialingSides) and
#   never includes device ids, keys, or addresses in return values or errors.
"""Per-pair forwarding slot positive control for E2E-034."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_SIBLINGS = str(Path(__file__).resolve().parent)
if _SIBLINGS not in sys.path:
    sys.path.insert(0, _SIBLINGS)

from _org_network_membership_auth import PrerequisiteUnavailable  # noqa: E402


def _assigned_slot_peers(ps_snapshot: object) -> set[str]:
    if not isinstance(ps_snapshot, Mapping):
        return set()
    forwarding = ps_snapshot.get("forwarding")
    if not isinstance(forwarding, Mapping):
        return set()
    slots = forwarding.get("slots")
    if not isinstance(slots, Mapping):
        return set()
    assigned = slots.get("assigned")
    if not isinstance(assigned, list):
        return set()
    peers: set[str] = set()
    for entry in assigned:
        if isinstance(entry, Mapping):
            peer = entry.get("peer")
            if isinstance(peer, str) and peer:
                peers.add(peer)
    return peers


def assert_pair_slot_control(
    left_ps: Mapping[str, Any],
    left_device_id: str,
    right_ps: Mapping[str, Any],
    right_device_id: str,
) -> dict[str, Any]:
    """Positive control: verify at least one side of a pair holds an assigned slot for the other."""

    left_has_right = bool(right_device_id) and right_device_id in _assigned_slot_peers(left_ps)
    right_has_left = bool(left_device_id) and left_device_id in _assigned_slot_peers(right_ps)
    dialing_sides = int(left_has_right) + int(right_has_left)
    if dialing_sides < 1:
        raise PrerequisiteUnavailable(
            "probe-control.pairSlot did not observe an assigned slot on either side",
            item="probe-control.pairSlot",
        )
    return {
        "pairSlotAssigned": True,
        "dialingSides": dialing_sides,
    }
