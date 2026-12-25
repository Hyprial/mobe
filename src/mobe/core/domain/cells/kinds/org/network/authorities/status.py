"""Read authority policy and local transport state without changing either."""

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
