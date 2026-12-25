"""Read authority policy and local transport state without changing either.

``with_notices`` adds to the answer of an organization command what the signed device
list needs people to do. The command shows ``notices`` as they are.
"""

from mobe.core.runtime.ports import TailnetError

from ..binding import OrgFsError
from ..create.metadata import org_key_for_space_id
from . import AUTO, read_policy
from .login import waiting


def views(service, orgs, snapshot):
    from ..service import OrgNetworkError

    result = {}
    for org in orgs:
        try:
            target = service._resolve_membership_target(org)
            root = org_key_for_space_id(target.tailnet_id)
            acl = service._require_acl_space(root)
            policy, _ = read_policy(service._fs, acl.space_id)
        except (OrgFsError, OrgNetworkError, TailnetError, ValueError):
            continue
        table = snapshot.tailnet(target.tailnet_id) if snapshot else None
        known = table is not None and not table.closed
        result[org] = {
            **policy.to_dict(),
            "localRole": table.role if known else None,
            "leaseRemainingSeconds": table.lease_remaining_seconds if known else None,
            "eligibleDevices": sorted(row.device_id for row in table.members if row.state == "active") if known else [],
            "syncState": (
                "unknown" if not known else
                "ready" if table.member_ready and table.authority_device_ids == tuple(sorted(policy.authorities)) else "pending"
            ),
        }
    return result


def with_notices(app, request_service, result, orgs):
    """Return ``result`` with ``notices`` about ``orgs``, or as it is; the command itself never fails here."""
    rosters = getattr(app, "_signed_roster", None)
    if rosters is None:
        return result
    notices: dict[str, None] = {}
    for org in orgs:
        try:
            root = request_service(app)._resolve_membership_target(org).tailnet_id
            notices.update(dict.fromkeys(rosters.notices(root)))
        except Exception as error:  # noqa: BLE001 - an invitation that was made must still be returned
            app._log("warn", "org", "org.notices.failed", org=org, cause=type(error).__name__)
    return {**result, "notices": list(notices)} if notices else result


def pending_views(app):
    for root, pending in tuple(waiting(app).items()):
        if pending.principal.uid != getattr(app, "user_id", None) or pending.principal.issuer != app.user_issuer:
            continue
        yield root, pending.org, {
            "policy": AUTO, "authorities": [app.node_id], "localRole": "authority",
            "leaseRemainingSeconds": None, "eligibleDevices": [], "syncState": "waiting-for-sync",
        }


def annotate_list(app, listing):
    rows = {item["org"]: item for item in listing["orgs"]}
    for root, org, view in pending_views(app):
        if org not in rows:
            rows[org] = {
                "org": org, "name": None, "role": "owner", "devices": 1, "spaceId": root,
                "authorityDevice": True, "state": "waiting-for-sync",
            }
            listing["orgs"].append(rows[org])
        rows[org]["authority"] = view


def annotate_network(app, result, selected):
    statuses = {org: view for _, org, view in pending_views(app) if not selected or org == selected}
    if statuses:
        result.setdefault("authorities", {}).update(statuses)
