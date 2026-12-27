# Decision record (tailnet-module-unification slice 4, 2026-12-13):
# - Consolidates read-only membership store inspection, offline authority
#   selection, migration space skip rules, and directory row hygiene from
#   forwarding/membership/hardening/{store,authority,spaces,rows}.py into one
#   module so tailnet/maintenance/ stays at 6 direct files (under the 7-file
#   structural limit).
"""Read-only membership store view, authority selection, space skip rules, and row hygiene."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re

from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
from mobe.identity import (
    ORG_META_DOC,
    directory_owner_principal,
    org_from_space_name,
    protected_directory_doc_id,
)

from .left_orgs import read_left_orgs
from .settings import tailnet_settings

AUTHORITY_KEYS = ("owner", "deviceId", "masterPublic", "serverPublic", "address")
DEFAULT_CONTROL_PORT = 7448

SKIP_ORG_DELETED = "org-deleted"
SKIP_LEFT = "left"
SKIP_NOT_A_MEMBER = "not-a-member"
SKIP_NO_ROWS = "no-device-rows"
SKIP_SPACE_MISSING = "space-missing"
SKIP_INHERITED = "inherited-tailnet"

NODEKEY = re.compile(r"^nodekey:[0-9a-f]{64}$")
DUPLICATE_KEY = "DUPLICATE_KEY"
_OLDEST = (0, datetime.min.replace(tzinfo=UTC))


def _read_store(home: Path) -> object:
    """The sidecar store as JSON, or None when there is no store."""
    path = Path(tailnet_settings(home)["membershipStore"])
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        raise ForwardingSidecarError(
            "Membership store is unreadable.", code="MEMBERSHIP_STORE_INVALID"
        ) from error


def store_tailnets(home: Path) -> set[str]:
    """Tailnet IDs the sidecar store already holds; an absent store holds none."""
    data = _read_store(home)
    tailnets = data.get("tailnets") if isinstance(data, dict) else None
    return set(tailnets) if isinstance(tailnets, dict) else set()


def stored_removals(home: Path) -> dict[str, tuple[int, frozenset[str]]] | None:
    """Per tailnet, the roster revision and the devices marked removed; None without a store.

    For the removal check only: it may refuse a device and must never admit one.
    The stored rows carry no signature and no lease, so active rows and owners
    are not returned.  When devices keep a signed roster (#2635), this function
    is the one place that changes.
    """
    data = _read_store(home)
    if data is None:
        return None
    try:
        if data["schemaVersion"] != 1:
            raise ValueError("unknown schema version")
        return {
            tailnet: (int(row["revision"]), frozenset(
                device for device, member in row["members"].items() if member["state"] == "tombstone"
            )) for tailnet, row in data["tailnets"].items()
        }
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ForwardingSidecarError(
            "Membership store is unreadable.", code="MEMBERSHIP_STORE_INVALID"
        ) from error


def remediation(tailnet_id: str, device_id: str = "<deviceId>") -> str:
    return f"mobe org pin-authority {tailnet_id} --device {device_id} --yes"


def missing(tailnet_id: str, candidates: list[str], detail: str) -> ForwardingSidecarError:
    listed = ", ".join(sorted(candidates)) or "(none)"
    return ForwardingSidecarError(
        f"{detail} Candidate owner devices: {listed}. Pin one with: {remediation(tailnet_id)}",
        code="MIGRATION_AUTHORITY_MISSING",
    )


def pinned_authority(pin: dict) -> dict:
    if not isinstance(pin, dict) or any(
        not isinstance(pin.get(key), str) or not pin[key] for key in AUTHORITY_KEYS
    ):
        raise ForwardingSidecarError("Invalid tailnet authority pin.", code="BAD_REQUEST")
    port = pin.get("controlPort", DEFAULT_CONTROL_PORT)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ForwardingSidecarError("Invalid tailnet authority pin.", code="BAD_REQUEST")
    return {key: pin[key] for key in AUTHORITY_KEYS} | {"controlPort": port}


def select_authority(
    members: list[dict],
    *,
    owner: str,
    pin: dict | None,
    tailnet_id: str = "",
    local_device_id: str | None = None,
    authority_default: str | None = None,
) -> dict:
    if pin is not None:
        return pinned_authority(pin)
    bare_owner = owner.removeprefix("user:")
    rows = [
        row
        for row in members
        if row.get("owner") == bare_owner and row.get("address")
    ]
    candidates = [row["deviceId"] for row in rows]
    local = next((row for row in rows if row["deviceId"] == local_device_id), None)
    if local is not None and (len(rows) == 1 or authority_default == "self"):
        selected = local
    elif not rows:
        raise missing(
            tailnet_id, candidates, "No owner device row with an address was found."
        )
    elif local is None:
        raise missing(
            tailnet_id,
            candidates,
            "Authority is a local fact and no pin is set; this member node imports a pin, it does not elect one.",
        )
    else:
        raise missing(
            tailnet_id,
            candidates,
            "Several owner devices and no authority pin; this node will not elect one.",
        )
    return {key: selected[key] for key in AUTHORITY_KEYS} | {
        "controlPort": DEFAULT_CONTROL_PORT
    }


def read_org_metadata(fs, space_id: str) -> dict:
    try:
        text, _version = fs.read_text(space_id, ORG_META_DOC)
        record = json.loads(text)
    except Exception as error:  # noqa: BLE001
        if getattr(error, "code", None) not in (None, "unknown-doc"):
            raise
        return {}
    return record if isinstance(record, dict) else {}


def org_state(fs, space_id: str) -> str | None:
    """The explicit ``directory/org.json`` state, or None when absent/unreadable."""
    state = read_org_metadata(fs, space_id).get("state")
    return state if isinstance(state, str) else None


def space_skip_reason(
    fs, space, home: Path, *, local_owner: str, metadata: dict | None = None,
) -> str | None:
    """Return the skip reason for ``space`` before any directory row is read."""
    org = org_from_space_name(space.name, space_id=space.space_id)
    if org in read_left_orgs(home):
        return SKIP_LEFT
    if metadata is None:
        metadata = read_org_metadata(fs, space.space_id)
    if metadata.get("state") == "deleted":
        return SKIP_ORG_DELETED
    if (
        "parent" in metadata
        or "parentSpaceId" in metadata
        or metadata.get("tailnetId") not in (None, space.space_id)
    ):
        return SKIP_INHERITED
    members = {
        member.user.removeprefix("user:") for member in fs.members(space.space_id)
    }
    if local_owner.removeprefix("user:") not in members:
        return SKIP_NOT_A_MEMBER
    return None


def log_skip(app, space, reason: str) -> None:
    log = getattr(app, "_log", None)
    if log is not None:
        log(
            "info",
            "zenoh",
            "membership.migration.skipped",
            spaceId=space.space_id,
            org=org_from_space_name(space.name, space_id=space.space_id),
            reason=reason,
        )


def validate_row(row: dict) -> str | None:
    """Return the rejection code for one accepted directory row, or None."""
    if not isinstance(row.get("owner"), str) or not row["owner"]:
        return "MISSING_OWNER"
    if not isinstance(row.get("deviceId"), str) or not row["deviceId"]:
        return "MISSING_DEVICE_ID"
    master, server = row.get("masterPublic"), row.get("serverPublic")
    if (
        not isinstance(master, str)
        or not isinstance(server, str)
        or not NODEKEY.match(master)
        or not NODEKEY.match(server)
    ):
        return "INVALID_KEY"
    if master == server:
        return "KEYS_EQUAL"
    if not isinstance(row.get("address"), str) or not row["address"]:
        return "MISSING_ADDRESS"
    return None


def parse_updated_at(value: object) -> datetime | None:
    """The directory's ISO-8601 UTC timestamp, or None when it is corrupted."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        return None
    return parsed


def updated_at_rank(value: object) -> tuple:
    """Sort key: unparsable or missing timestamps rank as the oldest."""
    parsed = parse_updated_at(value)
    return _OLDEST if parsed is None else (1, parsed)


def dedupe_rows(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Keep one row per connected group of rows sharing any key; newest wins."""
    parent = list(range(len(rows)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    owners_of_key: dict[str, int] = {}
    for index, row in enumerate(rows):
        for value in (row.get("masterPublic"), row.get("serverPublic")):
            if value in owners_of_key:
                parent[find(index)] = find(owners_of_key[value])
            else:
                owners_of_key[value] = index
    groups: dict[int, list[int]] = {}
    for index in range(len(rows)):
        groups.setdefault(find(index), []).append(index)
    winners: dict[int, int] = {}
    for members in groups.values():
        best = max(
            members,
            key=lambda index: (
                updated_at_rank(rows[index].get("updatedAt")),
                rows[index]["deviceId"],
            ),
        )
        for index in members:
            winners[index] = best
    kept = [row for index, row in enumerate(rows) if winners[index] == index]
    dropped = [
        {
            "deviceId": row["deviceId"],
            "keptDeviceId": rows[winners[index]]["deviceId"],
            "reason": DUPLICATE_KEY,
        }
        for index, row in enumerate(rows)
        if winners[index] != index
    ]
    return kept, dropped


def offline_rows(fs, space) -> tuple[list[dict], dict]:
    from ..receipts import parse_legacy_member

    accepted, rejected, sources = [], [], []
    current = {
        member.user.removeprefix("user:") for member in fs.members(space.space_id)
    }
    owners = fs.listdir(space.space_id, "directory/devices")
    for owner in owners:
        if owner.kind != "dir":
            continue
        try:
            principal = directory_owner_principal(owner.name).removeprefix("user:")
            entries = fs.listdir(space.space_id, f"id:{owner.node_id}")
        except ValueError:
            rejected.append({"owner": owner.name, "code": "INVALID_OWNER"})
            continue
        for entry in entries:
            if entry.kind != "doc" or not entry.name.endswith(".json"):
                continue
            path = f"directory/devices/{owner.name}/{entry.name}"
            try:
                if entry.doc_id != protected_directory_doc_id(
                    space.space_id, path, space_owner=space.owner
                ):
                    raise ValueError("document identity mismatch")
                text, _ = fs.read_text(space.space_id, path)
                sources.append((path, text))
                row = parse_legacy_member(json.loads(text))
                if (
                    row["owner"] != principal
                    or row["deviceId"] != entry.name[:-5]
                    or principal not in current
                ):
                    raise ValueError("owner/device mismatch or removed member")
                code = validate_row(row)
                if code is not None:
                    rejected.append({"path": path, "code": code})
                    continue
                accepted.append(row)
            except Exception as error:  # noqa: BLE001
                refusal = {"path": path, "code": getattr(error, "code", "INVALID_ROW")}
                if refusal["code"] == "unavailable" and (reason := error.details.get("reason")):
                    refusal["reason"] = reason
                rejected.append(refusal)
    kept, dropped = dedupe_rows(accepted)
    members = [
        {key: value for key, value in row.items() if key != "updatedAt"}
        for row in kept
    ]
    digest = hashlib.sha256(
        json.dumps(sorted(sources), separators=(",", ":")).encode()
    ).hexdigest()
    return members, {
        "sourceDigest": digest,
        "accepted": [row["deviceId"] for row in members],
        "rejected": rejected,
        "dropped": dropped,
        "droppedDeviceIds": [item["deviceId"] for item in dropped],
    }


__all__ = [
    "AUTHORITY_KEYS",
    "DEFAULT_CONTROL_PORT",
    "DUPLICATE_KEY",
    "NODEKEY",
    "SKIP_INHERITED",
    "SKIP_LEFT",
    "SKIP_NOT_A_MEMBER",
    "SKIP_NO_ROWS",
    "SKIP_ORG_DELETED",
    "SKIP_SPACE_MISSING",
    "dedupe_rows",
    "log_skip",
    "missing",
    "offline_rows",
    "org_state",
    "parse_updated_at",
    "pinned_authority",
    "remediation",
    "select_authority",
    "space_skip_reason",
    "store_tailnets",
    "stored_removals",
    "updated_at_rank",
    "validate_row",
]
