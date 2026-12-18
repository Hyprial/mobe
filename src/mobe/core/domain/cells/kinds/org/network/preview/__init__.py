"""Owner-granted single-device invitation projections, serialized by the directory lock."""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from mobe.kernel import atomic_json_write, fsync_directory, ipc_errors


class ProjectionError(RuntimeError):
    """An invitation cannot safely cross a directory mutation."""


def _path(home: Path, space: str) -> Path:
    return home / "state" / "org" / "invitation-projections" / (hashlib.sha256(space.encode()).hexdigest() + ".json")


def read(home: Path, space: str) -> dict[str, Any]:
    try:
        rows = json.loads(_path(home, space).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(rows, dict):
        raise ProjectionError("Invalid projection journal.")
    for generation, row in rows.items():
        if (
            row["key"]["generation"] != generation or row["key"]["spaceId"] != space
            or row["key"]["tailnetId"] != space or row["phase"] not in {"publishing", "active", "closing", "closed"}
            or type(row["revision"]) is not int or not 0 <= row["revision"] < 2**53
        ):
            raise ProjectionError("Invalid projection journal.")
    return rows


def _save(home, space, rows):
    path = _path(home, space)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_json_write(path, rows)
    fsync_directory(path.parent)


def _transition(home, port, space, rows, row):
    closing = row["phase"] == "closing"
    op = ("invalidate-" if closing else "project-") + row["key"]["generation"] + "-" + str(row["revision"])
    result = port.project_invitation({
        **row["key"], "expectedRevision": row["revision"], "operationId": op,
        **({} if closing else row["target"]),
    }, invalidate=closing)
    if result["revision"] != row["revision"] + 1 or result["active"] is not (not closing):
        raise ProjectionError("Projection did not commit.")
    current = decision(port, row["key"])
    if current.get("revision") != result["revision"] or current.get("active") is not result["active"]:
        raise ProjectionError("Superseded projection receipt.")
    row.update(phase="closed" if closing else "active", revision=result["revision"])
    _save(home, space, rows)


def publish(home, port, key, target, *, authority, expires_at):
    space = key["spaceId"]
    rows = read(home, space)
    if any(r["phase"] in {"publishing", "closing"} for r in rows.values()):
        invalidate(home, port, space, interrupted_only=True)
        rows = read(home, space)
    if key["generation"] in rows:
        raise ProjectionError("Unfinished projection.")
    row = rows[key["generation"]] = {
        "key": key, "phase": "publishing", "target": target, "authority": authority,
        "expiresAtMs": expires_at, "revision": 0,
    }
    _save(home, space, rows)
    _transition(home, port, space, rows, row)


def invalidate(home, port, space, *, interrupted_only=False):
    rows = read(home, space)
    phases = {"publishing", "closing"} if interrupted_only else {"active", "publishing", "closing"}
    pending = [row for row in rows.values() if row["phase"] in phases]
    if not pending:
        return
    for row in pending:
        if row["phase"] == "publishing":
            row["uncertain"] = True
        row["phase"] = "closing"
    _save(home, space, rows)
    for row in pending:
        if row.get("uncertain"):
            current = decision(port, row["key"])
            if current["state"] in {"withdrawn", "expired"}:
                row.update(phase="closed")
                _save(home, space, rows)
                continue
            row["revision"] = current.get("revision", 0)
            row.pop("uncertain")
            _save(home, space, rows)
        _transition(home, port, space, rows, row)


def decision(port, key):
    cursor = ""
    while True:
        page, cursor = port.invitation_decisions(key["tailnetId"], cursor)
        for row in page:
            if all(row[k] == v for k, v in key.items()):
                return row
        if not cursor or cursor >= key["inviteId"]:
            raise ProjectionError("No matching invitation decision.")


@contextmanager
def changing(service, space, *, unavailable=ipc_errors.SERVICE_UNAVAILABLE):
    from ..request.store import MailboxStoreError, mailbox_space_lock
    from ..service import OrgNetworkError

    home = getattr(service, "_home", None)
    if home is None:
        yield
        return
    try:
        with mailbox_space_lock(home, space):
            before_change(service, space, unavailable=unavailable)
            yield
    except MailboxStoreError as error:
        raise OrgNetworkError(unavailable, "Invitation change pending.") from error


def before_change(service, space, *, unavailable="AUTHORITY_UNREACHABLE"):
    from ..service import OrgNetworkError

    home = getattr(service, "_home", None)
    if home is None:
        return
    try:
        if any(row["phase"] != "closed" for row in read(home, space).values()):
            invalidate(home, service._tailnet_port(), space)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as error:
        raise OrgNetworkError(unavailable, "Invitation change pending.") from error


def publish_link(service, link, generation, encoded):
    from ..authorities import GRANT, read_policy
    from ..create.metadata import org_key_for_space_id, validate_name
    from ..service import OrgNetworkError
    from ..binding import OrgFsError
    from mobe.core.runtime.ports import TailnetError

    if link.parent_org is not None or getattr(service._tailnet, "invite_preview_capable", False) is not True:
        return
    space, acl = link.space_id, link.acl_space_id
    try:
        pin = link.tailnet["authority"]
        policy, version = read_policy(service._fs, acl)
        if (
            policy.policy != GRANT or policy.authorities != (service._node_id,)
            or pin["deviceId"] != service._node_id or pin["owner"] != service._owner
            or link.org != org_key_for_space_id(space) or link.tailnet["tailnetId"] != space
            or service._org_state(link.org) != "active"
            or service._org_cell_bound is None or service._org_cell_bound(link.org, space) is not True
        ):
            return
        meta = service._fs.space_meta(space)
        if (
            meta.get("aclSpaceId") != acl or meta.get("parentSpaceId")
            or service._require_space(link.org).space_id != space
            or service._require_acl_space(link.org).space_id != acl
        ):
            return
        target = {
            "name": validate_name(meta.get("orgName")), "aclSpaceId": acl,
            "inviteDigest": hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        }
        authority = [pin[k] for k in ("deviceId", "owner", "masterPublic", "serverPublic")]
        publish(
            service._home, service._tailnet_port(),
            dict(spaceId=space, tailnetId=space, inviteId=link.tailnet["inviteId"], generation=generation),
            target, authority=[*authority, version], expires_at=link.tailnet["expiresAtMs"],
        )
    except (KeyError, ValueError, OSError, OrgFsError, TailnetError, OrgNetworkError, ProjectionError):
        service._log("warn", "org", "org.invite_preview_unavailable")


def matches_projection(home, fs, port, row, authority):
    from ..authorities import GRANT, read_policy
    from ..create.metadata import validate_name

    space = row["spaceId"]
    rows = read(home, space)
    saved = rows.get(row["generation"])
    if not saved or saved["phase"] != "active" or any(r["phase"] == "closing" for r in rows.values()):
        return False
    target = saved["target"]
    bound = row["confirmedV1"]
    policy, version = read_policy(fs, target["aclSpaceId"])
    meta = fs.space_meta(space)
    return (
        saved["authority"] == [*authority, version] and policy.policy == GRANT
        and policy.authorities == (authority[0],) and meta.get("aclSpaceId") == target["aclSpaceId"]
        and not meta.get("parentSpaceId") and validate_name(meta.get("orgName")) == target["name"]
        and row["active"] and row["state"] == "redeemed" and saved["revision"] == row["revision"]
        and bound == dict(revision=saved["revision"], inviteDigest=target["inviteDigest"],
                          aclSpaceId=target["aclSpaceId"], expiresAtMs=saved["expiresAtMs"])
        and decision(port, saved["key"]) == row and time.time_ns() // 1_000_000 < bound["expiresAtMs"]
    )
