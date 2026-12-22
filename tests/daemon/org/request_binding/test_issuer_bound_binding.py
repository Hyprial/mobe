# Decision record (tailnet slice 2 verified 3-field device binding, 2026-12-12):
# - Covers OrgCredentialIssuer / issue_bound_credential routed strictly through
#   service._tailnet_port().invite(service._bind_scope(...), InviteGrant(
#   space_id, expires_at_ms, bound_owner, bound_subject, bound_client_public),
#   Op(operation_id, deadline)).to_dict() with no fallback to sidecar
#   create_bound_invite and no approval-time masterPublic field.
# - Verifies missing/invalid/zero binding input refusal, durable retry-state
#   drift refusal across all 3 bound fields, receipt binding mismatch refusal,
#   and unchanged mailbox_seal binding using synthetic fixtures only.
"""Focused issuer tests for signed UID and derived devicePublicKey binding."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
import base64
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.domain.cells.kinds.org.network.request import (
    IssuedCredentialReply,
    OrgCredentialIssuer,
    issue_bound_credential,
    read_issuance_state,
    write_issuance_state,
    write_private_mailbox,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.core.edge.services.tailnet.lifecycle.bind import bind as bind_tailnet_scope
from mobe.core.runtime.ports import (
    Binding,
    InviteGrant,
    Op,
    Scope,
    TailnetError,
)
from mobe.identity import INVITES_DIR, ORG_META_DOC, decode_invite

from tests.support.actor_hosts import module_actor_host_registry

ISSUER = "https://accounts.example.test"
ORG = "group-bound"
SUB_ORG = "group-bound-sub"
MAILBOX_ID = "mbx-bound-1"
BOB_SUB = "ba_user_bob_bound_01"
CAROL_SUB = "ba_user_carol_bound_02"
BOB_USER = "Bob Display"
CAROL_USER = "Carol Display"
DEV_KEY_A = "nodekey:" + "11" * 32
DEV_KEY_B = "nodekey:" + "22" * 32
AUTH_SERVER_KEY = "nodekey:" + "aa" * 32
AUTH_MASTER_KEY = "nodekey:" + "bb" * 32
ZERO_KEY = "nodekey:" + "00" * 32
NOW_MS = 1_791_028_800_000


def _create_space(
    fs: LocalOrgFs,
    home: Path,
    org: str,
    *,
    mailbox_id: str = MAILBOX_ID,
    parent: str | None = None,
    parent_space_id: str | None = None,
    tailnet_id: str | None = None,
) -> tuple[str, str]:
    dir_sp = fs.create_space(org)
    acl_sp = fs.create_space(f"{org}-acl")
    fs.update_space_meta(dir_sp.space_id, {"aclSpaceId": acl_sp.space_id})
    fs.mkdir(dir_sp.space_id, "directory")
    fs.mkdir(dir_sp.space_id, INVITES_DIR)
    meta: dict[str, Any] = {
        "state": "active",
        "acceptRequests": True,
        "requestMailbox": {"issuer": ISSUER, "mailboxId": mailbox_id},
    }
    if parent is not None:
        meta.update({"parent": parent, "parentSpaceId": parent_space_id, "tailnetId": tailnet_id})
    fs.write_text(dir_sp.space_id, ORG_META_DOC, json.dumps(meta))
    write_private_mailbox(
        home,
        org=org,
        space_id=dir_sp.space_id,
        issuer=ISSUER,
        mailbox_id=mailbox_id,
        state="active",
        now_ms=NOW_MS,
    )
    return dir_sp.space_id, acl_sp.space_id


class _FakeInviteReceipt:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def to_dict(self) -> dict[str, Any]:
        return dict(self._payload)


class _FakeTailnetPort:
    def __init__(
        self,
        *,
        override_receipt_fields: dict[str, Any] | None = None,
        fail_with: TailnetError | None = None,
    ) -> None:
        self.calls: list[tuple[Binding, InviteGrant, Op]] = []
        self.override_receipt_fields = override_receipt_fields or {}
        self.fail_with = fail_with
        self._by_op: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}

    def bind(self, scope: Scope) -> Binding:
        return bind_tailnet_scope(scope)

    def invite(self, target: Binding, grant: InviteGrant, op: Op) -> _FakeInviteReceipt:
        self.calls.append((target, grant, op))
        if self.fail_with is not None:
            raise self.fail_with
        fingerprint = (
            target.tailnet_id,
            grant.space_id,
            grant.bound_owner,
            grant.bound_subject,
            grant.bound_client_public,
        )
        if op.operation_id in self._by_op:
            prev_fp, prev = self._by_op[op.operation_id]
            if prev_fp != fingerprint:
                raise TailnetError("operationId reused with different binding", code="OPERATION_CONFLICT")
            return _FakeInviteReceipt(prev)
        digest = hashlib.sha256(op.operation_id.encode("utf-8")).digest()
        invite = {
            "version": 3,
            "tailnetId": target.tailnet_id,
            "authority": {
                "owner": "alice",
                "deviceId": "node-owner",
                "masterPublic": AUTH_MASTER_KEY,
                "serverPublic": AUTH_SERVER_KEY,
                "address": "tcSyntheticAuthorityAddr0000000000000000",
                "controlPort": 7448,
            },
            "inviteId": f"inv-{digest.hex()[:16]}",
            "token": base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
            "expiresAtMs": grant.expires_at_ms,
        }
        receipt_dict: dict[str, Any] = {
            "invite": invite,
            "boundOwner": grant.bound_owner,
            "boundSubject": grant.bound_subject,
            "boundClientPublic": grant.bound_client_public,
            **self.override_receipt_fields,
        }
        self._by_op[op.operation_id] = (fingerprint, receipt_dict)
        return _FakeInviteReceipt(receipt_dict)


class _SealOnlySidecarMailbox:
    def __init__(self) -> None:
        self.seal_calls: list[dict[str, Any]] = []
        self.fail_seal_once = False

    def mailbox_seal(
        self,
        *,
        binding: dict[str, Any],
        payload: str,
        timeout: float | None = None,
        cancel: Any = None,
    ) -> dict[str, str]:
        self.seal_calls.append({"binding": dict(binding), "payload": payload})
        if self.fail_seal_once:
            self.fail_seal_once = False
            raise RuntimeError("transient-seal-error")
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        return {
            "authorityServerPublic": AUTH_SERVER_KEY,
            "ciphertext": f"sealed-box-{len(self.seal_calls)}-{digest}",
        }


class _SyntheticStore:
    def __init__(self, fs: LocalOrgFs, spaces: dict[str, tuple[str, str]]) -> None:
        self._fs = fs
        self._spaces = spaces

    def is_member(self, org: str, member_uri: str) -> bool:
        return org in self._spaces and bool(member_uri)

    def put_invite(self, org: str, token_id: str, record: dict[str, Any]) -> None:
        self._fs.write_text(
            self._spaces[org][0],
            f"{INVITES_DIR}/{token_id}.json",
            json.dumps(record, sort_keys=True, separators=(",", ":")),
        )


class _SyntheticOrgService:
    def __init__(
        self,
        *,
        fs: LocalOrgFs,
        home: Path,
        tailnet: _FakeTailnetPort | None,
        spaces: dict[str, tuple[str, str]],
        now_dt: datetime,
    ) -> None:
        self._fs = fs
        self._home = home
        self._tailnet = tailnet
        self._spaces = spaces
        self._store = _SyntheticStore(fs, spaces)
        self._owner = "alice"
        self._org_cell_bound = None
        self._now_dt = now_dt
        self._invite_ttl_seconds = 7200.0
        self._network_isolated = False
        self._membership_timeout = 12.0
        self._token_seq = 0
        self.prepared = 0
        self.logs: list[tuple[str, str, str, dict[str, Any]]] = []

    def _find_space(self, name: str) -> Any | None:
        entry = self._spaces.get(name)
        return SimpleNamespace(space_id=entry[0], name=name) if entry is not None else None

    def _tailnet_port(self) -> _FakeTailnetPort:
        if self._tailnet is None:
            raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable.")
        return self._tailnet

    def _bind_scope(self, scope: Scope) -> Binding:
        return self._tailnet_port().bind(scope)

    def _prepare_tailnet(self) -> None:
        self.prepared += 1

    def _require_allows(self, *, org: str, action: str, resource: str) -> None:
        return None

    def _require_space(self, org: str) -> Any:
        return SimpleNamespace(space_id=self._spaces[org][0], name=org)

    def _require_acl_space(self, org: str) -> Any:
        return SimpleNamespace(space_id=self._spaces[org][1], name=f"{org}-acl")

    def _require_device_record(self) -> Any:
        return SimpleNamespace(owner="alice", device_id="node-owner")

    def _own_address(self) -> str:
        return "tcSyntheticAuthorityAddr0000000000000000"

    def _org_state(self, org: str) -> str:
        return "active"

    def _now(self) -> datetime:
        return self._now_dt

    def _new_token(self) -> str:
        self._token_seq += 1
        return f"synthetic-token-{self._token_seq}"

    def _log(self, level: str, area: str, event: str, **fields: Any) -> None:
        self.logs.append((level, area, event, fields))


def test_issuer_routes_through_tailnet_port_invite_without_fallback_and_preserves_seal(
    tmp_path: Path,
) -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    root_dir, root_acl = _create_space(fs, tmp_path, ORG)
    sub_dir, sub_acl = _create_space(
        fs,
        tmp_path,
        SUB_ORG,
        mailbox_id="mbx-sub-1",
        parent=ORG,
        parent_space_id=root_dir,
        tailnet_id=root_dir,
    )
    now_dt = datetime.now(UTC).replace(microsecond=0)
    tailnet = _FakeTailnetPort()
    service = _SyntheticOrgService(
        fs=fs,
        home=tmp_path,
        tailnet=tailnet,
        spaces={ORG: (root_dir, root_acl), SUB_ORG: (sub_dir, sub_acl)},
        now_dt=now_dt,
    )
    sidecar = _SealOnlySidecarMailbox()
    assert not hasattr(sidecar, "create_bound_invite")

    sidecar.fail_seal_once = True
    issuer = OrgCredentialIssuer(service_factory=lambda: service, sidecar_mailbox=sidecar)
    with pytest.raises(RuntimeError, match="transient-seal-error"):
        issuer.issue_and_encrypt(
            operation_id="op-bound-1",
            org=ORG,
            space_id=root_dir,
            tailnet_id=root_dir,
            mailbox_id=MAILBOX_ID,
            verified_sub=BOB_SUB,
            preferred_username=BOB_USER,
            device_public_key=DEV_KEY_A,
            request_id="req-bound-1",
        )
    invites_after_first = [entry.name for entry in fs.listdir(root_dir, INVITES_DIR)]
    assert len(invites_after_first) == 1

    reply = issuer.issue_and_encrypt(
        operation_id="op-bound-1",
        org=ORG,
        space_id=root_dir,
        tailnet_id=root_dir,
        mailbox_id=MAILBOX_ID,
        verified_sub=BOB_SUB,
        preferred_username=BOB_USER,
        device_public_key=DEV_KEY_A,
        request_id="req-bound-1",
    )
    assert isinstance(reply, IssuedCredentialReply)
    assert [entry.name for entry in fs.listdir(root_dir, INVITES_DIR)] == invites_after_first
    assert len(tailnet.calls) == 2
    binding, grant, op = tailnet.calls[0]
    assert binding == Binding(
        local_scope_id=root_dir,
        network_owner_id=root_dir,
        tailnet_id=root_dir,
        owns_network=True,
    )
    expected_exp_ms = int((now_dt + timedelta(seconds=3600)).timestamp() * 1000)
    assert grant == InviteGrant(
        space_id=root_dir,
        expires_at_ms=expected_exp_ms,
        bound_owner=BOB_USER,
        bound_subject=BOB_SUB,
        bound_client_public=DEV_KEY_A,
    )
    assert op == Op(operation_id="op-bound-1", deadline=12.0)

    saved = read_issuance_state(tmp_path, root_dir, "op-bound-1")
    assert saved is not None
    assert (saved["sub"], saved["preferredUsername"], saved["devicePublicKey"]) == (
        BOB_SUB, BOB_USER, DEV_KEY_A,
    )
    assert "masterPublic" not in saved
    assert sidecar.seal_calls[-1]["binding"] == {
        "requestId": "req-bound-1",
        "mailboxId": MAILBOX_ID,
        "org": root_dir,
        "uid": BOB_SUB,
        "owner": BOB_USER,
        "devicePublicKey": DEV_KEY_A,
        "expiresAtMs": expected_exp_ms,
    }
    decoded = decode_invite(sidecar.seal_calls[-1]["payload"])
    assert decoded.org == ORG and decoded.tailnet is not None

    sub_reply = issuer.issue_and_encrypt(
        operation_id="op-sub-bound-1",
        org=SUB_ORG,
        space_id=sub_dir,
        tailnet_id=root_dir,
        mailbox_id="mbx-sub-1",
        verified_sub=BOB_SUB,
        preferred_username=BOB_USER,
        device_public_key=DEV_KEY_A,
        request_id="req-sub-bound-1",
    )
    assert isinstance(sub_reply, IssuedCredentialReply)
    sub_binding, sub_grant, sub_op = tailnet.calls[-1]
    assert sub_binding == Binding(
        local_scope_id=sub_dir,
        network_owner_id=root_dir,
        tailnet_id=root_dir,
        owns_network=False,
    )
    assert sub_grant == InviteGrant(
        space_id=sub_dir,
        expires_at_ms=expected_exp_ms,
        bound_owner=BOB_USER,
        bound_subject=BOB_SUB,
        bound_client_public=DEV_KEY_A,
    )
    assert sub_op.operation_id == "op-sub-bound-1"
    assert sidecar.seal_calls[-1]["binding"]["org"] == sub_dir


@pytest.mark.parametrize(
    ("sub", "owner", "dev_key"),
    [
        ("", BOB_USER, DEV_KEY_A),
        ("user:bob", BOB_USER, DEV_KEY_A),
        (" bad sub", BOB_USER, DEV_KEY_A),
        (BOB_SUB, "", DEV_KEY_A),
        (BOB_SUB, BOB_USER, ""),
        (BOB_SUB, BOB_USER, "nodekey:short"),
        (BOB_SUB, BOB_USER, ZERO_KEY),
    ],
)
def test_issuer_refuses_missing_or_invalid_binding_without_bearer_downgrade(
    tmp_path: Path, sub: str, owner: str, dev_key: str
) -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    root_dir, root_acl = _create_space(fs, tmp_path, ORG)
    tailnet = _FakeTailnetPort()
    service = _SyntheticOrgService(
        fs=fs,
        home=tmp_path,
        tailnet=tailnet,
        spaces={ORG: (root_dir, root_acl)},
        now_dt=datetime.now(UTC).replace(microsecond=0),
    )
    sidecar = _SealOnlySidecarMailbox()
    with pytest.raises(OrgNetworkError) as caught:
        issue_bound_credential(
            service,
            sidecar_mailbox=sidecar,
            operation_id="op-invalid-input",
            org=ORG,
            space_id=root_dir,
            tailnet_id=root_dir,
            mailbox_id=MAILBOX_ID,
            verified_sub=sub,
            preferred_username=owner,
            device_public_key=dev_key,
            request_id="req-invalid-input",
        )
    assert caught.value.code == "INVITE_INVALID"
    assert tailnet.calls == []
    assert sidecar.seal_calls == []


def test_issuer_refuses_retry_drift_corrupt_state_receipt_mismatch_and_unavailable_port(
    tmp_path: Path,
) -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    root_dir, root_acl = _create_space(fs, tmp_path, ORG)
    now_dt = datetime.now(UTC).replace(microsecond=0)
    tailnet = _FakeTailnetPort()
    service = _SyntheticOrgService(
        fs=fs,
        home=tmp_path,
        tailnet=tailnet,
        spaces={ORG: (root_dir, root_acl)},
        now_dt=now_dt,
    )
    sidecar = _SealOnlySidecarMailbox()
    issue_bound_credential(
        service,
        sidecar_mailbox=sidecar,
        operation_id="op-drift-1",
        org=ORG,
        space_id=root_dir,
        tailnet_id=root_dir,
        mailbox_id=MAILBOX_ID,
        verified_sub=BOB_SUB,
        preferred_username=BOB_USER,
        device_public_key=DEV_KEY_A,
        request_id="req-drift-1",
    )
    for drift_sub, drift_owner, drift_dev in (
        (CAROL_SUB, BOB_USER, DEV_KEY_A),
        (BOB_SUB, CAROL_USER, DEV_KEY_A),
        (BOB_SUB, BOB_USER, DEV_KEY_B),
    ):
        with pytest.raises(OrgNetworkError) as drift_err:
            issue_bound_credential(
                service,
                sidecar_mailbox=sidecar,
                operation_id="op-drift-1",
                org=ORG,
                space_id=root_dir,
                tailnet_id=root_dir,
                mailbox_id=MAILBOX_ID,
                verified_sub=drift_sub,
                preferred_username=drift_owner,
                device_public_key=drift_dev,
                request_id="req-drift-1",
            )
        assert drift_err.value.code == "OPERATION_CONFLICT"
    assert len(tailnet.calls) == 1

    write_issuance_state(
        tmp_path,
        {
            "operationId": "op-corrupt-issuance",
            "replyBindingVersion": 2,
            "org": ORG,
            "spaceId": root_dir,
            "aclSpaceId": root_acl,
            "tailnetId": root_dir,
            "mailboxId": MAILBOX_ID,
            "requestId": "req-corrupt",
            "sub": BOB_SUB,
            "preferredUsername": BOB_USER,
            "token": "corrupt-tok",
            "tokenDigest": hashlib.sha256(b"corrupt-tok").hexdigest(),
            "issuedAtIso": now_dt.isoformat(),
            "expiresAtIso": (now_dt + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
            "expiresAtMs": int((now_dt + timedelta(hours=1)).timestamp() * 1000),
            "workflowSha256": "0" * 64,
            "inviteStored": False,
            "storedInviteId": None,
        },
    )
    with pytest.raises(OrgNetworkError) as corrupt_err:
        issue_bound_credential(
            service,
            sidecar_mailbox=sidecar,
            operation_id="op-corrupt-issuance",
            org=ORG,
            space_id=root_dir,
            tailnet_id=root_dir,
            mailbox_id=MAILBOX_ID,
            verified_sub=BOB_SUB,
            preferred_username=BOB_USER,
            device_public_key=DEV_KEY_A,
            request_id="req-corrupt",
        )
    assert corrupt_err.value.code == "OPERATION_CONFLICT"

    for field, bad_val in (
        ("boundOwner", CAROL_USER),
        ("boundSubject", CAROL_SUB),
        ("boundClientPublic", DEV_KEY_B),
        ("boundClientPublic", ""),
    ):
        bad_service = _SyntheticOrgService(
            fs=fs,
            home=tmp_path,
            tailnet=_FakeTailnetPort(override_receipt_fields={field: bad_val}),
            spaces={ORG: (root_dir, root_acl)},
            now_dt=now_dt,
        )
        bad_sidecar = _SealOnlySidecarMailbox()
        with pytest.raises(OrgNetworkError) as mismatch_err:
            issue_bound_credential(
                bad_service,
                sidecar_mailbox=bad_sidecar,
                operation_id=f"op-mismatch-{field}-{bool(bad_val)}",
                org=ORG,
                space_id=root_dir,
                tailnet_id=root_dir,
                mailbox_id=MAILBOX_ID,
                verified_sub=BOB_SUB,
                preferred_username=BOB_USER,
                device_public_key=DEV_KEY_A,
                request_id=f"req-mismatch-{field}",
            )
        assert mismatch_err.value.code == "OPERATION_CONFLICT"
        assert bad_sidecar.seal_calls == []

    class _FallbackTrapSidecar(_SealOnlySidecarMailbox):
        def create_bound_invite(self, **_kwargs: Any) -> dict[str, Any]:
            raise AssertionError("must never fall back to sidecar create_bound_invite")

    no_port_service = _SyntheticOrgService(
        fs=fs,
        home=tmp_path,
        tailnet=None,
        spaces={ORG: (root_dir, root_acl)},
        now_dt=now_dt,
    )
    trap_sidecar = _FallbackTrapSidecar()
    with pytest.raises(OrgNetworkError) as unavail_err:
        issue_bound_credential(
            no_port_service,
            sidecar_mailbox=trap_sidecar,
            operation_id="op-no-port",
            org=ORG,
            space_id=root_dir,
            tailnet_id=root_dir,
            mailbox_id=MAILBOX_ID,
            verified_sub=BOB_SUB,
            preferred_username=BOB_USER,
            device_public_key=DEV_KEY_A,
            request_id="req-no-port",
        )
    assert unavail_err.value.code == "MEMBERSHIP_NOT_INITIALIZED"
    assert trap_sidecar.seal_calls == []

    err_service = _SyntheticOrgService(
        fs=fs,
        home=tmp_path,
        tailnet=_FakeTailnetPort(fail_with=TailnetError("authority required", code="AUTHORITY_REQUIRED")),
        spaces={ORG: (root_dir, root_acl)},
        now_dt=now_dt,
    )
    with pytest.raises(OrgNetworkError) as translated_err:
        issue_bound_credential(
            err_service,
            sidecar_mailbox=trap_sidecar,
            operation_id="op-tailnet-err",
            org=ORG,
            space_id=root_dir,
            tailnet_id=root_dir,
            mailbox_id=MAILBOX_ID,
            verified_sub=BOB_SUB,
            preferred_username=BOB_USER,
            device_public_key=DEV_KEY_A,
            request_id="req-tailnet-err",
        )
    assert translated_err.value.code == "AUTHORITY_REQUIRED"
