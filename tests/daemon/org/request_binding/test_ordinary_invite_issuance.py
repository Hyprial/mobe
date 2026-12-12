# Decision record (tailnet slice 2 ordinary one-time link issuance, 2026-12-12):
# - Covers OrgNetworkService.invite routing ordinary unregistered one-time links
#   strictly through TailnetPort.invite with RootSpace / SubSpace scope binding,
#   unbound InviteGrant, no extra approval or pre-registration, and no fallback
#   to membership_request.
# - Verifies the preserved public signature, unique per-call links, minimal
#   operationId persistence in the existing store_org_invite OrgFS record before
#   delivery without creating a second local invitation store, TailnetError
#   translation, real TailnetService wire payload/validation, and retired
#   create_bound_invite wrappers.
"""Focused tests for ordinary unregistered one-time org link issuance."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.directory import (
    InvalidDeviceQuarantine,
    OrgFsDirectoryStore,
)
from mobe.core.domain.cells.kinds.org.network.service import (
    OrgNetworkError,
    OrgNetworkService,
)
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.services.forwarding import (
    ForwardingControllerAuthority,
    SidecarMailboxAdapter,
)
from mobe.core.edge.services.forwarding.mailbox import (
    ForwardingMailboxMixin,
    MailboxWireMixin,
)
from mobe.core.edge.services.tailnet import TailnetService
from mobe.core.edge.services.tailnet.lifecycle.bind import bind as bind_tailnet_scope
from mobe.core.runtime.ports import (
    Binding,
    DeviceKeyMaterial,
    InviteGrant,
    InviteReceipt,
    Op,
    RootSpace,
    SubSpace,
    TailnetError,
)
from mobe.identity import (
    ACTION_INVITE,
    DeviceRecord,
    INVITES_DIR,
    ORG_META_DOC,
    RESOURCE_ORG_MEMBERS,
    decode_invite,
    write_device_record,
)

OWNER = "alice"
NODE_ID = "node-owner"
ORG = "group-ordinary"
SUB_ORG = "group-ordinary-sub"
GRANDCHILD_ORG = "group-ordinary-leaf"
AUTH_SERVER_KEY = "nodekey:" + "aa" * 32
AUTH_MASTER_KEY = "nodekey:" + "bb" * 32
OWN_ADDRESS = "tcSyntheticAuthorityAddr0000000000000000"


@dataclass
class _InMemoryOrgFs:
    author: str = f"user:{OWNER}"
    space_ids: dict[str, str] = field(default_factory=dict)
    metadata: dict[str, dict[str, object]] = field(default_factory=dict)
    docs: dict[tuple[str, str], str] = field(default_factory=dict)
    dirs: set[tuple[str, str]] = field(default_factory=set)

    def create_space(self, name: str) -> Any:
        space_id = f"space-{name}"
        self.space_ids[name] = space_id
        self.metadata[space_id] = {
            "name": name,
            "owner": self.author,
            "createdAt": "t0",
            "spaceId": space_id,
        }
        return SimpleNamespace(
            space_id=space_id,
            name=name,
            owner=self.author,
            created_at="t0",
        )

    def spaces(self) -> tuple[Any, ...]:
        return tuple(
            SimpleNamespace(
                space_id=space_id,
                name=name,
                owner=str(self.metadata[space_id]["owner"]),
                created_at="t0",
            )
            for name, space_id in sorted(self.space_ids.items())
        )

    def space_meta(self, space_id: str) -> dict[str, object]:
        return dict(self.metadata[space_id])

    def update_space_meta(self, space_id: str, values: dict[str, object]) -> dict[str, object]:
        self.metadata[space_id].update(values)
        return self.space_meta(space_id)

    def mkdir(self, space_id: str, path: str) -> None:
        self.dirs.add((space_id, path.strip("/")))

    def write_text(self, space_id: str, path: str, content: str) -> None:
        self.docs[(space_id, path.strip("/"))] = content

    def read_text(self, space_id: str, path: str) -> tuple[str, int]:
        key = (space_id, path.strip("/"))
        if key not in self.docs:
            raise OrgFsError("unknown-doc", {"spaceId": space_id, "path": path})
        return self.docs[key], 1

    def listdir(self, space_id: str, path: str) -> tuple[Any, ...]:
        prefix = path.strip("/") + "/"
        names = sorted(
            doc_path[len(prefix) :]
            for (sid, doc_path) in self.docs
            if sid == space_id and doc_path.startswith(prefix) and "/" not in doc_path[len(prefix) :]
        )
        return tuple(SimpleNamespace(name=name) for name in names)

    def members(self, space_id: str) -> tuple[Any, ...]:
        owner = str(self.metadata[space_id]["owner"])
        return (
            SimpleNamespace(
                space_id=space_id,
                user=owner,
                mode="rw",
                added_by=owner,
                added_at="t0",
            ),
        )


class _AllowOwnerInvitePolicy:
    def allows(self, *, org: str, subject: str, action: str, resource: str) -> bool:
        return subject == OWNER and action == ACTION_INVITE and resource == RESOURCE_ORG_MEMBERS


class _RecordingKeyPort:
    def read_device_identity(self) -> DeviceKeyMaterial:
        return DeviceKeyMaterial(
            owner=OWNER,
            device_id=NODE_ID,
            client_public=AUTH_MASTER_KEY,
            server_public=AUTH_SERVER_KEY,
        )

    def read_own_address(self) -> str:
        return OWN_ADDRESS


class _FakeTailnetPort:
    def __init__(self, *, fail_with: TailnetError | None = None) -> None:
        self.bind_calls: list[RootSpace | SubSpace] = []
        self.invite_calls: list[tuple[Binding, InviteGrant, Op]] = []
        self.fail_with = fail_with

    def bind(self, scope: RootSpace | SubSpace) -> Binding:
        self.bind_calls.append(scope)
        return bind_tailnet_scope(scope)

    def invite(self, target: Binding, grant: InviteGrant, op: Op) -> InviteReceipt:
        self.invite_calls.append((target, grant, op))
        if self.fail_with is not None:
            raise self.fail_with
        digest = hashlib.sha256(op.operation_id.encode("utf-8")).digest()
        invite = {
            "version": 3,
            "tailnetId": target.tailnet_id,
            "authority": {
                "owner": OWNER,
                "deviceId": NODE_ID,
                "masterPublic": AUTH_MASTER_KEY,
                "serverPublic": AUTH_SERVER_KEY,
                "address": OWN_ADDRESS,
                "controlPort": 7448,
            },
            "inviteId": f"inv-{digest.hex()[:16]}",
            "token": base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
            "expiresAtMs": grant.expires_at_ms,
        }
        return InviteReceipt(
            target=target,
            operation_id=op.operation_id,
            space_id=grant.space_id,
            invite_id=str(invite["inviteId"]),
            expires_at_ms=int(invite["expiresAtMs"]),
            invite=invite,
            bound=grant.is_bound,
        )


class _FlakyInviteStore(OrgFsDirectoryStore):
    def __init__(self, fs: _InMemoryOrgFs) -> None:
        super().__init__(fs, invalid_devices=InvalidDeviceQuarantine())
        self.fail_next_put_invite = False

    def put_invite(self, org: str, token_id: str, record: dict[str, Any]) -> None:
        if self.fail_next_put_invite:
            self.fail_next_put_invite = False
            raise RuntimeError("transient-orgfs-write-error")
        super().put_invite(org, token_id, record)


def _seed_home(home: Path) -> Path:
    write_device_record(
        home,
        DeviceRecord(
            device_id=NODE_ID,
            owner=OWNER,
            server_public=AUTH_SERVER_KEY,
            client_public=AUTH_MASTER_KEY,
        ),
    )
    return home


def _create_org_spaces(
    fs: _InMemoryOrgFs,
    org: str,
    *,
    parent: str | None = None,
    parent_space_id: str | None = None,
    tailnet_id: str | None = None,
) -> tuple[str, str]:
    dir_sp = fs.create_space(org)
    acl_sp = fs.create_space(f"{org}-acl")
    fs.update_space_meta(dir_sp.space_id, {"aclSpaceId": acl_sp.space_id})
    fs.mkdir(dir_sp.space_id, "directory")
    fs.mkdir(dir_sp.space_id, INVITES_DIR)
    meta: dict[str, Any] = {"state": "active"}
    if parent is not None:
        meta.update(
            {
                "parent": parent,
                "parentSpaceId": parent_space_id,
                "tailnetId": tailnet_id,
            }
        )
    fs.write_text(dir_sp.space_id, ORG_META_DOC, json.dumps(meta))
    return dir_sp.space_id, acl_sp.space_id


def _make_service(
    fs: _InMemoryOrgFs,
    home: Path,
    *,
    tailnet: Any,
    now_dt: datetime,
    store: OrgFsDirectoryStore | None = None,
    membership_request: Any = None,
    start_tailnet: Any = None,
    invite_ttl_seconds: float = 7200.0,
) -> OrgNetworkService:
    return OrgNetworkService(
        fs=fs,
        home=home,
        node_id=NODE_ID,
        owner=OWNER,
        store=store,
        invalid_devices=None if store is not None else InvalidDeviceQuarantine(),
        policy=_AllowOwnerInvitePolicy(),
        read_own_address=lambda: OWN_ADDRESS,
        membership_request=membership_request,
        tailnet=tailnet,
        start_tailnet=start_tailnet,
        membership_timeout=11.0,
        invite_ttl_seconds=invite_ttl_seconds,
        now=lambda: now_dt,
        org_cell_bound=lambda _org, _space_id: True,
    )


def _membership_trap(op: str, params: dict[str, Any]) -> dict[str, Any]:
    raise AssertionError(f"ordinary invite must never call membership_request directly: {op}")


def test_ordinary_root_and_sub_org_invite_routes_through_tailnet_port_without_fallback(
    tmp_path: Path,
) -> None:
    params = tuple(inspect.signature(OrgNetworkService.invite).parameters)
    assert params == ("self", "org")

    home = _seed_home(tmp_path)
    fs = _InMemoryOrgFs()
    root_dir, root_acl = _create_org_spaces(fs, ORG)
    sub_dir, sub_acl = _create_org_spaces(
        fs,
        SUB_ORG,
        parent=ORG,
        parent_space_id=root_dir,
        tailnet_id=root_dir,
    )
    leaf_dir, leaf_acl = _create_org_spaces(
        fs,
        GRANDCHILD_ORG,
        parent=SUB_ORG,
        parent_space_id=sub_dir,
        tailnet_id=root_dir,
    )
    now_dt = datetime.now(UTC).replace(microsecond=0)
    tailnet = _FakeTailnetPort()
    started: list[int] = []
    service = _make_service(
        fs,
        home,
        tailnet=tailnet,
        now_dt=now_dt,
        membership_request=_membership_trap,
        start_tailnet=lambda: started.append(1),
    )

    root_members_before = fs.members(root_dir)
    root_acl_members_before = fs.members(root_acl)
    result = service.invite(ORG)

    assert len(started) == 1
    assert set(result) == {
        "org",
        "spaceId",
        "aclSpaceId",
        "link",
        "deepLink",
        "command",
        "invite",
        "expiresAt",
    }
    assert result["org"] == ORG
    assert result["spaceId"] == root_dir
    assert result["aclSpaceId"] == root_acl
    assert result["deepLink"] == result["link"]
    assert result["command"] == f"mobe org join '{result['link']}'"
    assert fs.members(root_dir) == root_members_before
    assert fs.members(root_acl) == root_acl_members_before
    assert not (home / "state" / "org").exists()

    expected_exp_ms = int((now_dt + timedelta(seconds=3600)).timestamp() * 1000)
    assert tailnet.bind_calls[-1] == RootSpace(space_id=root_dir)
    binding, grant, op = tailnet.invite_calls[-1]
    assert binding == Binding(
        kind="root",
        local_scope_id=root_dir,
        network_owner_id=root_dir,
        tailnet_id=root_dir,
        owns_network=True,
    )
    assert grant == InviteGrant(space_id=root_dir, expires_at_ms=expected_exp_ms)
    assert grant.is_bound is False
    assert grant.bound_owner is None
    assert grant.bound_subject is None
    assert grant.bound_client_public is None
    assert op.deadline == 11.0
    assert op.operation_id

    decoded = decode_invite(result["link"])
    assert decoded.org == ORG
    assert decoded.space_id == root_dir
    assert decoded.acl_space_id == root_acl
    assert decoded.parent_org is None
    assert decoded.tailnet["tailnetId"] == root_dir
    for forbidden in ("boundOwner", "boundSubject", "boundClientPublic"):
        assert forbidden not in decoded.tailnet

    invite_docs = [entry.name for entry in fs.listdir(root_dir, INVITES_DIR)]
    assert len(invite_docs) == 1
    doc_text, _ = fs.read_text(root_dir, f"{INVITES_DIR}/{invite_docs[0]}")
    assert decoded.token not in doc_text
    stored_record = json.loads(doc_text)
    assert stored_record["org"] == ORG
    assert stored_record["operationId"] == op.operation_id
    assert stored_record["inviteId"] == decoded.tailnet["inviteId"]
    assert stored_record["inviter"] == OWNER
    assert stored_record["inviterDevice"] == NODE_ID
    assert stored_record["tokenDigest"] == hashlib.sha256(decoded.token.encode("utf-8")).hexdigest()
    assert stored_record["workflowSha256"] == decoded.workflow_sha256
    assert stored_record["expiresAt"] == result["expiresAt"]

    sub_result = service.invite(SUB_ORG)
    assert sub_result["spaceId"] == sub_dir
    assert sub_result["aclSpaceId"] == sub_acl
    assert tailnet.bind_calls[-1] == SubSpace(
        space_id=sub_dir,
        root_space_id=root_dir,
        parent_space_id=root_dir,
    )
    sub_binding, sub_grant, sub_op = tailnet.invite_calls[-1]
    assert sub_binding == Binding(
        kind="sub",
        local_scope_id=sub_dir,
        network_owner_id=root_dir,
        tailnet_id=root_dir,
        owns_network=False,
    )
    assert sub_grant == InviteGrant(space_id=sub_dir, expires_at_ms=expected_exp_ms)
    assert sub_grant.is_bound is False
    decoded_sub = decode_invite(sub_result["link"])
    assert decoded_sub.parent_org == ORG
    assert decoded_sub.space_id == sub_dir
    assert decoded_sub.tailnet["tailnetId"] == root_dir
    sub_docs = [entry.name for entry in fs.listdir(sub_dir, INVITES_DIR)]
    assert len(sub_docs) == 1
    assert json.loads(fs.read_text(sub_dir, f"{INVITES_DIR}/{sub_docs[0]}")[0])["operationId"] == sub_op.operation_id

    leaf_result = service.invite(GRANDCHILD_ORG)
    assert leaf_result["spaceId"] == leaf_dir
    assert leaf_result["aclSpaceId"] == leaf_acl
    assert tailnet.bind_calls[-1] == SubSpace(
        space_id=leaf_dir,
        root_space_id=root_dir,
        parent_space_id=sub_dir,
    )
    leaf_binding, leaf_grant, _ = tailnet.invite_calls[-1]
    assert leaf_binding == Binding(
        kind="sub",
        local_scope_id=leaf_dir,
        network_owner_id=root_dir,
        tailnet_id=root_dir,
        owns_network=False,
    )
    assert leaf_grant == InviteGrant(space_id=leaf_dir, expires_at_ms=expected_exp_ms)
    decoded_leaf = decode_invite(leaf_result["link"])
    assert decoded_leaf.parent_org == SUB_ORG
    assert decoded_leaf.tailnet["tailnetId"] == root_dir


def test_ordinary_invite_issues_unique_links_persists_before_delivery_and_translates_errors(
    tmp_path: Path,
) -> None:
    home = _seed_home(tmp_path)
    fs = _InMemoryOrgFs()
    root_dir, _root_acl = _create_org_spaces(fs, ORG)
    now_dt = datetime.now(UTC).replace(microsecond=0)
    tailnet = _FakeTailnetPort()
    store = _FlakyInviteStore(fs)
    service = _make_service(
        fs,
        home,
        tailnet=tailnet,
        now_dt=now_dt,
        store=store,
        membership_request=_membership_trap,
    )

    store.fail_next_put_invite = True
    with pytest.raises(RuntimeError, match="transient-orgfs-write-error"):
        service.invite(ORG)
    assert fs.listdir(root_dir, INVITES_DIR) == ()

    first = service.invite(ORG)
    second = service.invite(ORG)
    assert first["link"] != second["link"]
    assert decode_invite(first["link"]).token != decode_invite(second["link"]).token
    assert (
        decode_invite(first["link"]).tailnet["inviteId"]
        != decode_invite(second["link"]).tailnet["inviteId"]
    )
    assert tailnet.invite_calls[-2][2].operation_id != tailnet.invite_calls[-1][2].operation_id
    assert len(fs.listdir(root_dir, INVITES_DIR)) == 2
    assert not (home / "state" / "org").exists()

    no_port_service = _make_service(
        fs,
        home,
        tailnet=None,
        now_dt=now_dt,
        membership_request=_membership_trap,
    )
    with pytest.raises(OrgNetworkError) as unavail:
        no_port_service.invite(ORG)
    assert unavail.value.code == "MEMBERSHIP_NOT_INITIALIZED"

    err_service = _make_service(
        fs,
        home,
        tailnet=_FakeTailnetPort(
            fail_with=TailnetError(
                "authority required",
                code="AUTHORITY_REQUIRED",
                details={"tailnetId": root_dir},
            )
        ),
        now_dt=now_dt,
        membership_request=_membership_trap,
    )
    with pytest.raises(OrgNetworkError) as translated:
        err_service.invite(ORG)
    assert translated.value.code == "AUTHORITY_REQUIRED"
    assert translated.value.details == {"tailnetId": root_dir}


def test_ordinary_invite_with_real_tailnet_service_wire_payload_and_validation(
    tmp_path: Path,
) -> None:
    home = _seed_home(tmp_path)
    fs = _InMemoryOrgFs()
    root_dir, _ = _create_org_spaces(fs, ORG)
    sub_dir, _ = _create_org_spaces(
        fs,
        SUB_ORG,
        parent=ORG,
        parent_space_id=root_dir,
        tailnet_id=root_dir,
    )
    rpc_calls: list[tuple[str, dict[str, Any]]] = []
    override_tailnet_id: list[str | None] = [None]

    def fake_rpc(op: str, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        rpc_calls.append((op, dict(params)))
        assert op == "invite-create"
        op_id = str(params["operationId"])
        digest = hashlib.sha256(op_id.encode("utf-8")).digest()
        return {
            "invite": {
                "version": 3,
                "tailnetId": override_tailnet_id[0] or params["tailnetId"],
                "authority": {
                    "owner": OWNER,
                    "deviceId": NODE_ID,
                    "masterPublic": AUTH_MASTER_KEY,
                    "serverPublic": AUTH_SERVER_KEY,
                    "address": OWN_ADDRESS,
                    "controlPort": 7448,
                },
                "inviteId": f"inv-{digest.hex()[:16]}",
                "token": base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
                "expiresAtMs": params["expiresAtMs"],
            }
        }

    tailnet = TailnetService(
        home=home,
        rpc=fake_rpc,
        keys=_RecordingKeyPort(),
    )
    now_dt = datetime.now(UTC).replace(microsecond=0)
    service = _make_service(
        fs,
        home,
        tailnet=tailnet,
        now_dt=now_dt,
        membership_request=_membership_trap,
    )

    root_reply = service.invite(ORG)
    sub_reply = service.invite(SUB_ORG)

    assert rpc_calls[0][0] == "invite-create"
    assert set(rpc_calls[0][1]) == {"operationId", "tailnetId", "spaceId", "expiresAtMs"}
    assert rpc_calls[0][1]["tailnetId"] == root_dir
    assert rpc_calls[0][1]["spaceId"] == root_dir
    assert set(rpc_calls[1][1]) == {"operationId", "tailnetId", "spaceId", "expiresAtMs"}
    assert rpc_calls[1][1]["tailnetId"] == root_dir
    assert rpc_calls[1][1]["spaceId"] == sub_dir
    assert decode_invite(root_reply["link"]).tailnet["tailnetId"] == root_dir
    assert decode_invite(sub_reply["link"]).tailnet["tailnetId"] == root_dir

    override_tailnet_id[0] = "space-wrong-tailnet"
    with pytest.raises(OrgNetworkError) as mismatch:
        service.invite(ORG)
    assert mismatch.value.code == "INVITE_INVALID"


def test_retired_create_bound_invite_wrappers_are_absent() -> None:
    for cls in (
        ForwardingMailboxMixin,
        MailboxWireMixin,
        ForwardingControllerAuthority,
        SidecarMailboxAdapter,
    ):
        assert not hasattr(cls, "create_bound_invite")
    assert set(SidecarMailboxAdapter.__dataclass_fields__) == {
        "derive_client_key",
        "mailbox_seal",
        "mailbox_open",
    }
