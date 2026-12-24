"""Ordinary invitations use the per-home Tailnet port and the existing OrgFS directory."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from mobe.core.domain.cells.kinds.org.network.create import write_default_acl_policy
from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceDiagnostics
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from tests.support.org_keys.service import make_org_network_service
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.runtime.ports import InviteGrant, Scope, TailnetError
from mobe.identity import DeviceRecord, INVITES_DIR, ORG_META_DOC, decode_invite, write_device_record
from tests.support.actor_hosts import module_actor_host_registry
from tests.support.tailnet_membership import FakeMembershipSidecar, key, make_tailnet_service

OWNER, NODE_ID = "alice", "node-owner"
ORG, SUB_ORG, LEAF_ORG = "group-ordinary", "group-ordinary-sub", "group-ordinary-leaf"


def _create_org(
    fs: LocalOrgFs, org: str, *, parent: str | None = None,
    parent_space_id: str | None = None, tailnet_id: str | None = None,
) -> tuple[str, str]:
    directory, acl = fs.create_space(org), fs.create_space(f"{org}-acl")
    fs.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
    write_default_acl_policy(fs, acl.space_id)
    fs.mkdir(directory.space_id, "directory")
    fs.mkdir(directory.space_id, INVITES_DIR)
    meta: dict[str, Any] = {"state": "active"}
    if parent is not None:
        meta.update({"parent": parent, "parentSpaceId": parent_space_id, "tailnetId": tailnet_id})
    fs.write_text(directory.space_id, ORG_META_DOC, json.dumps(meta))
    return directory.space_id, acl.space_id


@pytest.fixture
def issuance(tmp_path: Path):
    write_device_record(
        tmp_path,
        DeviceRecord(
            device_id=NODE_ID, owner=OWNER,
            server_public=key("server-" + NODE_ID), client_public=key("client-" + NODE_ID),
        ),
    )
    fs = LocalOrgFs(author=f"user:{OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    root, acl = _create_org(fs, ORG)
    now = datetime.now(UTC).replace(microsecond=0)
    sidecar = FakeMembershipSidecar(owner=OWNER, device_id=NODE_ID, now_ms=int(now.timestamp() * 1000))
    sidecar.seed(root)
    port = Mock(wraps=make_tailnet_service(tmp_path, rpc=sidecar.membership_request))
    start = Mock()
    service = make_org_network_service(
        fs=fs,
        home=tmp_path,
        node_id=NODE_ID,
        owner=OWNER,
        invalid_devices=InvalidDeviceDiagnostics(),
        read_own_address=lambda: sidecar.local["address"],
        tailnet=port,
        start_tailnet=start,
        membership_timeout=2.5,
        invite_ttl_seconds=7200,
        now=lambda: now,
        org_cell_bound=lambda _org, _space_id: True,
    )
    return service, fs, root, acl, port, sidecar, start, now


def test_ordinary_invite_binds_root_and_nested_sub_orgs_via_port_without_fallback(issuance) -> None:
    service, fs, root, acl, port, sidecar, start, now = issuance
    child, child_acl = _create_org(fs, SUB_ORG, parent=ORG, parent_space_id=root, tailnet_id=root)
    leaf, leaf_acl = _create_org(fs, LEAF_ORG, parent=SUB_ORG, parent_space_id=child, tailnet_id=root)
    expiry_ms = int((now + timedelta(hours=1)).timestamp() * 1000)
    operations = set()
    for org, parent, scope, acl_id in (
        (ORG, None, Scope(local_scope_id=root), acl),
        (SUB_ORG, ORG, Scope(local_scope_id=child, tailnet_id=root, owns_network=False, parent_scope_id=root), child_acl),
        (LEAF_ORG, SUB_ORG, Scope(local_scope_id=leaf, tailnet_id=root, owns_network=False, parent_scope_id=child), leaf_acl),
    ):
        space_id = scope.local_scope_id
        result = service.invite(org)
        port.bind.assert_called_with(scope)
        binding, grant, op = port.invite.call_args.args
        assert (binding.local_scope_id, binding.tailnet_id) == (space_id, root)
        assert binding.owns_network == (parent is None)
        assert grant == InviteGrant(space_id=space_id, expires_at_ms=expiry_ms)
        assert not grant.is_bound
        assert op.deadline == 2.5 and op.operation_id
        operations.add(op.operation_id)
        assert sidecar.calls[-1] == ("invite-create", {
            "operationId": op.operation_id, "tailnetId": root,
            "spaceId": space_id, "expiresAtMs": expiry_ms,
        })
        assert set(result) == {
            "org", "spaceId", "aclSpaceId", "link", "deepLink", "command", "invite", "expiresAt",
        }
        assert result["link"].startswith("mobe://join#v3.")
        assert result["invite"].startswith("mobe-invite:v3:")
        decoded = decode_invite(result["link"])
        assert (decoded.org, decoded.parent_org, decoded.space_id, decoded.acl_space_id) == (
            org, parent, space_id, acl_id,
        )
        assert decoded.tailnet["tailnetId"] == root
        assert "operationId" not in decoded.tailnet
        digest = hashlib.sha256(decoded.token.encode()).hexdigest()
        doc, _ = fs.read_text(space_id, f"{INVITES_DIR}/{digest}.json")
        assert decoded.token not in doc
        row = json.loads(doc)
        assert row["operationId"] == op.operation_id
        assert row["inviteId"] == decoded.tailnet["inviteId"]
        assert row["tokenDigest"] == digest
        assert row["expiresAt"] == result["expiresAt"]
    assert len(operations) == start.call_count == port.invite.call_count == 3
    assert sidecar.timeouts == [("invite-create", 2.5)] * 3


def test_ordinary_invite_persists_before_delivery_and_uses_fresh_operations(
    issuance, monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, fs, root, _, port, *_ = issuance
    with monkeypatch.context() as patch:
        patch.setattr(service._store, "put_invite", Mock(side_effect=RuntimeError("write failed")))
        with pytest.raises(RuntimeError, match="write failed"):
            service.invite(ORG)
    assert not fs.listdir(root, INVITES_DIR)
    first, second = service.invite(ORG), service.invite(ORG)
    assert first["link"] != second["link"]
    operations = [call.args[2].operation_id for call in port.invite.call_args_list]
    assert len(set(operations)) == 3
    rows = [
        json.loads(fs.read_text(root, f"{INVITES_DIR}/{entry.name}")[0])
        for entry in fs.listdir(root, INVITES_DIR)
    ]
    assert len(rows) == 2
    assert {row["operationId"] for row in rows} == set(operations[1:])


@pytest.mark.parametrize("failure", ["missing", "bind", "invite"])
def test_ordinary_invite_port_errors_do_not_fall_back(issuance, failure: str, monkeypatch) -> None:
    service, fs, root, _, port, sidecar, *_ = issuance
    if failure == "missing":
        monkeypatch.setattr(service, "_tailnet", None)
        code, details = "MEMBERSHIP_NOT_INITIALIZED", {}
    else:
        code, details = "AUTHORITY_REQUIRED", {"tailnetId": root}
        getattr(port, failure).side_effect = TailnetError("authority required", code=code, details=details)
    with pytest.raises(OrgNetworkError) as refused:
        service.invite(ORG)
    assert refused.value.code == code
    assert refused.value.details == details
    assert not sidecar.calls
    assert not fs.listdir(root, INVITES_DIR)
