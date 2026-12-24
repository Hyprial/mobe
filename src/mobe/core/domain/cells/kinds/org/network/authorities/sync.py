# Decision record (finishing the sync, 2026-12-24):
# - The address registered while waiting is published only if the directory
#   that arrived names no mailbox, or one backfill would rebuild as well.
#   Another authority may be receiving in any other mailbox, so that one stays.
# - Then the registry gets back the address this device had replaced, if it
#   names the kept mailbox, and none otherwise; an address registered by another
#   device since is not touched. Only after that is our own mailbox released, so
#   nobody is sent to a mailbox that is no longer polled.
# - Anything unreadable or changed meanwhile leaves the entry waiting; the next
#   poll finishes it.
"""Introduce an existing replica to an account authority without an OrgFS copy."""

import base64
import hashlib
import json
from pathlib import Path
import time

from mobe.core.runtime.ports import Scope, TailnetError
from mobe.identity import directory_owner_principal
from mobe.kernel import DaemonRequestError, ipc_errors

from . import AUTO, read_policy, update_policy
from .login import waiting
from ..binding import await_org_join_bodies
from ..create.metadata import org_key_for_space_id
from ..request.address import decode_address_v2, encode_address_v2
from ..request.invitations.upkeep import may_rebuild, retire_leftovers
from ..request.policy import (
    RequestPolicyPlan, commit_request_policy_set, planned_mailbox, policy_operation_lock, settle_published_mailbox,
)
from ..request.ports import MailboxRequestInvalid, MailboxRequestItem

PREFIX = "mobe-replica:v1:"


def nonce(purpose, root, key):
    digest = hashlib.sha256(f"mobe-replica:{purpose}:{root}:{key}".encode()).digest()
    return base64.urlsafe_b64encode(digest[:16]).decode("ascii").rstrip("=")


def has_replica(app, root):
    runtime = getattr(app, "_orgfs_runtime", None)
    if runtime is None:
        return False
    return any(
        row.space_id == root and row.name == org_key_for_space_id(root)
        for row in runtime.facade.spaces()
    )


def _check(ports, address, item, now):
    return ports.verifier.verify_request(
        item, expected_issuer=address.issuer, expected_mailbox_id=address.mailbox_id, now_ms=now,
    )


def supply(app, address, payload):
    root = address.org_id
    org = org_key_for_space_id(root)
    service = app.org_request_admission.authority_service()
    directory = service._require_space(org)
    authority = payload["authority"]
    proof = MailboxRequestItem(**payload["proof"])
    checked = _check(app._request_mailbox_ports, address, proof, int(time.time() * 1000))
    if (
        checked.device_public_key != address.authority_server_public
        or checked.nonce != nonce("owner", root, checked.device_public_key)
        or authority["serverPublic"] != checked.device_public_key
        or authority["owner"] != checked.preferred_username
        or directory_owner_principal(directory.owner) != directory_owner_principal(checked.preferred_username)
        or service._org_state(org) != "active"
    ):
        raise DaemonRequestError(ipc_errors.ORG_REQUEST_AUTHORITY_CHANGED, "The replica authority changed.")
    acl = service._require_acl_space(org)
    policy, _ = read_policy(service._fs, acl.space_id)
    target = service._resolve_membership_target(org)
    if not target.owns_network or policy.policy != AUTO:
        raise DaemonRequestError("ORG_ACTION_NOT_AUTHORIZED", "Automatic authority admission is disabled.")
    try:
        service._tailnet_port().offer_replica(target, authority)
    except TailnetError as error:
        raise DaemonRequestError(ipc_errors.SERVICE_UNAVAILABLE, "Replica connection failed.") from error
    app._request_forwarding_reconcile("org-replica")
    return {"org": org, "spaceId": root, "steps": [
        {"kind": "connect-members", "ok": True, "detail": "Connected the existing replica for synchronization."}
    ]}


def _publish_pending(app, service, pending) -> str | None:
    """Publish the pending mailbox, or return the id of the one that stays. Hold the policy lock."""

    from ..service import OrgNetworkError

    root, org = pending.address.org_id, pending.org
    ours = pending.address.issuer, pending.address.mailbox_id
    published, readable = planned_mailbox(service._fs, root)
    if not readable:
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", f"the directory of org {org!r} cannot be read now")
    if published not in (None, ours) and not may_rebuild(
        app, Path(service._home), service._fs, root, root, published[1],
    ):
        return published[1]
    plan = RequestPolicyPlan(org, root, root, "active", None, *(published or (None, None)), "ensure")
    if commit_request_policy_set(service, org, None, issuer=ours[0], mailbox_id=ours[1], plan=plan) is None:
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", f"the mailbox of org {org!r} changed; trying again")
    settle_published_mailbox(service, org, root, *ours)
    return None


def _withdraw_pending(app, service, pending, kept: str) -> None:
    """Stop advertising the pending mailbox, then release it."""

    root, previous = pending.address.org_id, pending.previous_address
    registry = app.org_request_admission.org_registry_claim()
    if registry is not None and registry.get_join_address(root, timeout=5) == encode_address_v2(pending.address):
        try:
            names_kept = previous is not None and decode_address_v2(previous).mailbox_id == kept
        except ValueError:
            names_kept = False
        registry.set_join_address(root, previous if names_kept else None)
    with policy_operation_lock(Path(service._home), pending.org):
        retire_leftovers(service._home, app._request_mailbox_ports, root, kept)


def _finish(app, service, pending, target):
    """Join the arrived replica as an authority and settle which mailbox it publishes."""

    root = pending.address.org_id
    org = pending.org
    if not has_replica(app, root):
        service._connect_tailnet_peers(target)
        service._join_with_retry(root)
    directory = service._require_space(org)
    if directory.space_id != root or directory_owner_principal(directory.owner) != directory_owner_principal(service._owner):
        raise ValueError("Replica owner or directory mismatch")
    acl_id = service._fs.space_meta(root)["aclSpaceId"]
    service._join_with_retry(acl_id)
    await_org_join_bodies(service, root, acl_id, org=org)
    acl = service._require_acl_space(org)
    current, _ = read_policy(service._fs, acl.space_id)
    if current.policy != AUTO or service._org_state(org) != "active":
        raise DaemonRequestError("ORG_ACTION_NOT_AUTHORIZED", "Automatic authority admission is disabled.")
    if app.org_request_admission.principal() != pending.principal:
        raise DaemonRequestError(ipc_errors.IDENTITY_CONFLICT, "The login changed.")
    updated = update_policy(service._fs, acl_id, add=service._node_id)
    service._tailnet_port().set_authorities(target, updated.authorities)
    service._publish_into(org)
    with policy_operation_lock(Path(service._home), org):
        kept = _publish_pending(app, service, pending)
    if kept is not None:
        _withdraw_pending(app, service, pending, kept)
    waiting(app).pop(root, None)
    app._request_forwarding_reconcile("org-replica")
    app._log("info", "org", "org.authority.synced", orgId=root)


def poll_waiting(app, pending, cancel, *, polls=None):
    address = pending.address
    root, box = address.org_id, address.mailbox_id
    if app.org_request_admission.principal() != pending.principal:
        waiting(app).pop(root, None)
        return False
    service = app.org_request_admission.authority_service()
    target = service._bind_scope(Scope(local_scope_id=root))
    row = service._tailnet_status(target).tailnet(root)
    if row is None or row.role != "authority" or row.closed:
        return False
    if row.replica_peer is not None or has_replica(app, root):
        _finish(app, service, pending, target)
        return True
    if cancel is not None and cancel.is_set():
        return False
    ports = app._request_mailbox_ports
    now = int(time.time() * 1000)

    def read():
        return ports.mailbox.list_requests(box)

    page = read() if polls is None else polls.mailbox_query("device-sync", read)
    proof, candidate = None, None
    for item in page.items:
        if item.status != "pending" or not item.request_jwt:
            continue
        try:
            verified = _check(ports, address, item, now)
        except MailboxRequestInvalid:
            continue
        key = verified.device_public_key
        if key == address.authority_server_public and verified.nonce == nonce("owner", root, key):
            if verified.sub == pending.principal.uid:
                proof = item
        elif verified.nonce == nonce("offer", root, key):
            candidate = verified
    if candidate is None or (cancel is not None and cancel.is_set()):
        return True
    if proof is None:
        key = address.authority_server_public
        ports.mailbox.post_request(box, device_public_key=key, nonce=nonce("owner", root, key))
        return True
    if app.org_request_admission.principal() != pending.principal:
        return False
    pin = service._tailnet_port().allow_replica(target, candidate.preferred_username, candidate.device_public_key)
    public_proof = {field: getattr(proof, field) for field in (
        "request_id", "mailbox_id", "status", "request_jwt", "uid", "device_public_key", "nonce",
    )}
    sealed = app._forwarding_supervisor.mailbox_seal(
        binding={
            "requestId": candidate.request_id, "mailboxId": box, "org": root,
            "uid": candidate.sub, "owner": candidate.preferred_username,
            "devicePublicKey": candidate.device_public_key, "expiresAtMs": candidate.exp_ms,
        },
        payload=PREFIX + json.dumps({"authority": pin, "proof": public_proof}, separators=(",", ":")),
    )
    if app.org_request_admission.principal() != pending.principal or (cancel is not None and cancel.is_set()):
        return False
    ports.mailbox.reply_request(box, candidate.request_id, decision="approve", reply_ciphertext=sealed["ciphertext"])
    return True


def offer_to_new_device(app, root: str, fs, *, polls=None) -> None:
    """Offer an existing replica when a new owner device publishes its address."""
    from ..binding import resolve_org_acl_space
    admission = getattr(app, "org_request_admission", None)
    if admission is None or not getattr(admission, "registry_lifecycle", None):
        return
    acl, _ = resolve_org_acl_space(fs, org_key_for_space_id(root))
    if acl is None or read_policy(fs, acl.space_id)[0].policy != AUTO:
        return
    now = time.monotonic()
    due = getattr(admission, "_replica_due", {})
    if now < due.get(root, 0):
        if polls is not None:
            polls.not_due()
        return
    admission._replica_due = due
    due[root] = now + 60
    prior = getattr(admission, "_previous_routes", {})
    locator = prior.get(root)
    if not locator:
        def lookup():
            return admission.org_registry_claim().get_join_address(root, timeout=5)

        locator = lookup() if polls is None else polls.query("registry", lookup)
    if not locator:
        return
    address = decode_address_v2(locator)
    port = app._tailnet_service
    table = port.status(port.bind(Scope(local_scope_id=root))).tailnet(root)
    if address.org_id != root or table is None or any(
        member.server_public == address.authority_server_public for member in table.members
    ):
        prior.pop(root, None)
        return
    try:
        admission.request(locator, deadline_seconds=15)
    except DaemonRequestError as error:
        if error.code == ipc_errors.REQUEST_PENDING:
            due[root] = now + 10
            return
        raise
    prior.pop(root, None)
