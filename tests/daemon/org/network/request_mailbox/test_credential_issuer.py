"""Red-green tests for the authority-side P2 BetterAuth CredentialIssuerPort implementation."""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.composition.actors import ActorHostRegistry
from mobe.core.domain.cells.kinds.org.interface import (
    IssuedCredentialReply,
    OrgCredentialIssuer,
    build_org_credential_issuer,
)
from mobe.core.domain.cells.kinds.org.network.directory import (
    InvalidDeviceDiagnostics,
    OrgFsDirectoryStore,
)
from mobe.core.domain.cells.kinds.org.network.request import (
    MailboxRequestItem,
    MailboxRequestPage,
    RequestMailboxPorts,
    VerifiedMailboxRequest,
    process_org_mailbox_once,
    write_private_mailbox,
)
from mobe.core.domain.cells.kinds.org.network.request.ports import InvitationProof
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError, OrgNetworkService
from tests.support.org_keys.service import make_org_network_service
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.identity import (
    INVITES_DIR,
    ORG_META_DOC,
    ROLE_MEMBER,
    ROLE_OWNER,
    CasbinOrgPolicy,
    DeviceRecord,
    InviteError,
    bootstrap_yaml,
    decode_invite,
    default_bootstrap,
    default_role_grants_document,
    role_grants_from_document,
    write_device_record,
)
from mobe.kernel import secure_private_directory
from tests.daemon.orgfs.contracts.support.network import FakeNetwork
from tests.support.tailnet_membership import (
    FakeMembershipSidecar,
    key,
    make_tailnet_service,
    member,
)

ORG = "group-issuer"
SUB_ORG = "group-issuer-sub"
ISSUER = "https://accounts.example.test"
OWNER = "alice"
BOB_SUB = "ba_user_bob_9zKq3mX7"
BOB_USER = "bob"
BOB_PUB = key("device-bob-issuer")
CAROL_SUB = "ba_user_carol_4xMn8pQ2"
CAROL_USER = "carol"
CAROL_PUB = key("device-carol-issuer")


class _FakeSidecarMailbox:
    def __init__(self, *, authority_member: dict[str, Any], max_expires_at_ms: int | None = None) -> None:
        self.authority_member = dict(authority_member)
        self.server_public = str(authority_member["serverPublic"])
        self.max_expires_at_ms = max_expires_at_ms
        self.create_calls: list[dict[str, Any]] = []
        self.seal_calls: list[dict[str, Any]] = []
        self._by_op: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
        self.server_rows: dict[str, dict[str, Any]] = {}
        self.fail_seal_once = False
        self._sealed_boxes: dict[str, tuple[dict[str, Any], str]] = {}

    def invite_create(self, params: dict[str, Any]) -> dict[str, Any]:
        operation_id = params["operationId"]
        tailnet_id = params["tailnetId"]
        space_id = params["spaceId"]
        expires_at_ms = params["expiresAtMs"]
        bound_owner = params["boundOwner"]
        bound_subject = params["boundSubject"]
        bound_client_public = params["boundClientPublic"]
        self.create_calls.append(
            {
                "operationId": operation_id,
                "tailnetId": tailnet_id,
                "spaceId": space_id,
                "expiresAtMs": expires_at_ms,
                "boundOwner": bound_owner,
                "boundSubject": bound_subject,
                "boundClientPublic": bound_client_public,
            }
        )
        fingerprint = (tailnet_id, space_id, bound_owner, bound_subject, bound_client_public)
        if operation_id in self._by_op:
            prev_fp, prev_invite = self._by_op[operation_id]
            if prev_fp != fingerprint:
                raise OrgNetworkError("OPERATION_CONFLICT", "operationId reused with different binding")
            return {"invite": dict(prev_invite)}
        effective_exp = (
            min(expires_at_ms, self.max_expires_at_ms)
            if self.max_expires_at_ms is not None
            else expires_at_ms
        )
        digest = hashlib.sha256(operation_id.encode()).digest()
        invite_id = f"inv-{digest.hex()[:16]}"
        token = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        invite = {
            "version": 3,
            "tailnetId": tailnet_id,
            "authority": {
                "owner": self.authority_member["owner"],
                "deviceId": self.authority_member["deviceId"],
                "masterPublic": self.authority_member["masterPublic"],
                "serverPublic": self.authority_member["serverPublic"],
                "address": self.authority_member["address"],
                "controlPort": 7448,
            },
            "inviteId": invite_id,
            "token": token,
            "expiresAtMs": effective_exp,
        }
        self._by_op[operation_id] = (fingerprint, invite)
        self.server_rows[invite_id] = {
            "tailnetId": tailnet_id,
            "spaceId": space_id,
            "boundOwner": bound_owner,
            "boundSubject": bound_subject,
            "boundClientPublic": bound_client_public,
            "expiresAtMs": effective_exp,
        }
        return {"invite": dict(invite)}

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
        box_id = f"box-{len(self._sealed_boxes) + 1}-{hashlib.sha256(payload.encode()).hexdigest()[:12]}"
        self._sealed_boxes[box_id] = (dict(binding), payload)
        return {"authorityServerPublic": self.server_public, "ciphertext": box_id}

    def mailbox_open(
        self,
        *,
        ciphertext: str,
        request_id: str,
        mailbox_id: str,
        org: str,
        uid: str,
        owner: str,
        device_public_key: str,
    ) -> tuple[dict[str, Any], str]:
        binding, payload = self._sealed_boxes[ciphertext]
        expected = {
            "requestId": request_id,
            "mailboxId": mailbox_id,
            "org": org,
            "uid": uid,
            "owner": owner,
            "devicePublicKey": device_public_key,
            "expiresAtMs": binding["expiresAtMs"],
        }
        if binding != expected:
            raise ValueError("MAILBOX_BOX_INVALID")
        return binding, payload


def _invite_files(fs: Any, space_id: str) -> list[str]:
    entries = fs.listdir(space_id, INVITES_DIR)
    return sorted(entry.name for entry in entries)


def _write_home(root: Path, sidecar: FakeMembershipSidecar) -> Path:
    secure_private_directory(root / "state", create=True)
    write_device_record(
        root,
        DeviceRecord(
            device_id=sidecar.local["deviceId"],
            owner=sidecar.local["owner"],
            server_public=sidecar.local["serverPublic"],
            client_public=sidecar.local["masterPublic"],
        ),
    )
    return root


def test_credential_issuer_reuses_p1_workflow_separates_identities_recovers_unsealed_and_enforces_expiry(
    tmp_path: Path,
) -> None:
    network = FakeNetwork()
    authority = FakeMembershipSidecar(local=member(OWNER, "node-owner"))
    owner_home = _write_home(tmp_path / "owner", authority)
    actor_hosts = ActorHostRegistry()
    owner_rt = OrgFsRuntime(
        tmp_path / "owner-state",
        node_id="node-owner",
        author=f"user:{OWNER}",
        actor_host=actor_hosts.host_for("orgfs"),
    )
    owner_rt.bind_transport(
        network.add_node("node-owner"),
        supplier_online=network.online_for("node-owner"),
        holder_candidates=lambda: network.peers_of("node-owner"),
        observe_supplier_online=network.observe_for("node-owner"),
    )
    owner_app = SimpleNamespace(
        mobe_home=owner_home,
        owner=OWNER,
        node_id="node-owner",
        user_issuer=ISSUER,
        _orgfs_runtime=owner_rt,
        _require_orgfs_runtime=lambda: owner_rt,
    )
    try:
        base_now = datetime.now(UTC).replace(microsecond=0)
        clock = {"now": base_now}
        logs: list[tuple[str, str, str, dict[str, Any]]] = []
        grants = role_grants_from_document(default_role_grants_document())
        policy = CasbinOrgPolicy({ORG: {OWNER: ROLE_OWNER, "mallory": ROLE_MEMBER}}, grants)

        sidecar = _FakeSidecarMailbox(authority_member=authority.local)

        def rpc_for(mailbox: _FakeSidecarMailbox):
            def request(op: str, params: dict[str, Any], *, timeout: float | None = None):
                if op == "invite-create":
                    return mailbox.invite_create(params)
                return authority.membership_request(op, params)
            return request

        def make_svc(
            *,
            actor_owner: str = OWNER,
            mailbox: _FakeSidecarMailbox = sidecar,
            ttl_seconds: float = 7200.0,
            store: Any = None,
        ) -> OrgNetworkService:
            return make_org_network_service(
                fs=owner_rt.facade,
                home=owner_home,
                node_id="node-owner",
                owner=actor_owner,
                store=store
                or OrgFsDirectoryStore(
                    owner_rt.facade,
                    invalid_devices=InvalidDeviceDiagnostics(),
                    logger=lambda lvl, dom, ev, **f: logs.append((lvl, dom, ev, f)),
                ),
                policy=policy,
                invalid_devices=InvalidDeviceDiagnostics(),
                map_peer=lambda _p, _a: 41000,
                read_own_address=lambda: authority.local["address"],
                tailnet=make_tailnet_service(
                    owner_home,
                    rpc=rpc_for(mailbox),
                    own_address=lambda: authority.local["address"],
                ),
                invite_ttl_seconds=ttl_seconds,
                deployed_issuer=lambda: ISSUER,
                sleep=lambda _s: None,
                now=lambda: clock["now"],
                logger=lambda lvl, dom, ev, **f: logs.append((lvl, dom, ev, f)),
            )

        owner_svc = make_svc()
        created = owner_svc.create(ORG)
        space_id = created["spaceId"]
        acl_space_id = created["aclSpaceId"]

        issuer = build_org_credential_issuer(
            owner_app,
            sidecar_mailbox=sidecar,
            service_factory=lambda: owner_svc,
        )
        assert isinstance(issuer, OrgCredentialIssuer)

        sidecar.fail_seal_once = True
        with pytest.raises(RuntimeError, match="transient-seal-error"):
            issuer.issue_and_encrypt(
                operation_id="op-stable-1",
                org=ORG,
                space_id=space_id,
                tailnet_id=space_id,
                mailbox_id="mbx-1",
                verified_sub=BOB_SUB,
                preferred_username=BOB_USER,
                device_public_key=BOB_PUB,
                request_id="req-1",
            )
        after_first_write = _invite_files(owner_rt.facade, space_id)
        assert len(after_first_write) == 1

        reply = issuer.issue_and_encrypt(
            operation_id="op-stable-1",
            org=ORG,
            space_id=space_id,
            tailnet_id=space_id,
            mailbox_id="mbx-1",
            verified_sub=BOB_SUB,
            preferred_username=BOB_USER,
            device_public_key=BOB_PUB,
            request_id="req-1",
        )
        assert isinstance(reply, IssuedCredentialReply)
        assert _invite_files(owner_rt.facade, space_id) == after_first_write
        assert len(sidecar.create_calls) == 2
        assert sidecar.create_calls[0]["operationId"] == "op-stable-1"
        assert sidecar.create_calls[0]["boundOwner"] == BOB_USER
        assert sidecar.create_calls[0]["boundSubject"] == BOB_SUB
        assert sidecar.create_calls[0]["boundClientPublic"] == BOB_PUB

        expected_exp_ms = int((base_now + timedelta(seconds=3600)).timestamp() * 1000)
        assert reply.expires_at_ms == expected_exp_ms

        with pytest.raises(ValueError, match="MAILBOX_BOX_INVALID"):
            sidecar.mailbox_open(
                ciphertext=reply.reply_ciphertext,
                request_id="req-1",
                mailbox_id="mbx-1",
                org=space_id,
                uid=BOB_USER,
                owner=BOB_USER,
                device_public_key=BOB_PUB,
            )

        binding, payload = sidecar.mailbox_open(
            ciphertext=reply.reply_ciphertext,
            request_id="req-1",
            mailbox_id="mbx-1",
            org=space_id,
            uid=BOB_SUB,
            owner=BOB_USER,
            device_public_key=BOB_PUB,
        )
        assert binding["expiresAtMs"] == expected_exp_ms

        decoded = decode_invite(payload)
        assert decoded.org == ORG
        assert decoded.space_id == space_id
        assert decoded.acl_space_id == acl_space_id
        assert decoded.inviter == OWNER
        assert decoded.inviter_device == "node-owner"
        assert decoded.inviter_address == authority.local["address"]
        expected_yaml = bootstrap_yaml(default_bootstrap())
        assert decoded.workflow_yaml == expected_yaml
        assert decoded.workflow_sha256 == hashlib.sha256(expected_yaml.encode("utf-8")).hexdigest()
        assert decoded.tailnet is not None
        assert decoded.tailnet["expiresAtMs"] == expected_exp_ms
        row = sidecar.server_rows[decoded.tailnet["inviteId"]]
        assert row["boundOwner"] == BOB_USER
        assert row["boundSubject"] == BOB_SUB
        assert row["boundClientPublic"] == BOB_PUB
        token_digest = hashlib.sha256(decoded.token.encode("utf-8")).hexdigest()
        assert after_first_write == [f"{token_digest}.json"]
        stored_doc = json.loads(
            owner_rt.facade.read_text(space_id, f"{INVITES_DIR}/{token_digest}.json")[0]
        )
        assert stored_doc["inviteId"] == decoded.tailnet["inviteId"]
        assert stored_doc["tokenDigest"] == token_digest
        assert stored_doc["expiresAt"] == decoded.expires_at

        with pytest.raises(OrgNetworkError) as conflict_err:
            issuer.issue_and_encrypt(
                operation_id="op-stable-1",
                org=ORG,
                space_id=space_id,
                tailnet_id=space_id,
                mailbox_id="mbx-1",
                verified_sub=CAROL_SUB,
                preferred_username=CAROL_USER,
                device_public_key=CAROL_PUB,
                request_id="req-1",
            )
        assert conflict_err.value.code == "OPERATION_CONFLICT"

        clamped_sidecar = _FakeSidecarMailbox(
            authority_member=authority.local,
            max_expires_at_ms=int((base_now + timedelta(minutes=10)).timestamp() * 1000),
        )
        clamped_issuer = OrgCredentialIssuer(
            service_factory=lambda: make_svc(mailbox=clamped_sidecar),
            sidecar_mailbox=clamped_sidecar,
        )
        clamped_reply = clamped_issuer.issue_and_encrypt(
            operation_id="op-clamped",
            org=ORG,
            space_id=space_id,
            tailnet_id=space_id,
            mailbox_id="mbx-1",
            verified_sub=CAROL_SUB,
            preferred_username=CAROL_USER,
            device_public_key=CAROL_PUB,
            request_id="req-clamped",
        )
        expected_clamped_ms = int(base_now.timestamp() * 1000) + 600_000
        assert clamped_reply.expires_at_ms == expected_clamped_ms
        _, clamped_payload = clamped_sidecar.mailbox_open(
            ciphertext=clamped_reply.reply_ciphertext,
            request_id="req-clamped",
            mailbox_id="mbx-1",
            org=space_id,
            uid=CAROL_SUB,
            owner=CAROL_USER,
            device_public_key=CAROL_PUB,
        )
        clamped_link = decode_invite(clamped_payload)
        assert clamped_link.tailnet is not None
        assert clamped_link.tailnet["expiresAtMs"] == expected_clamped_ms
        assert clamped_link.expires_at == datetime.fromtimestamp(
            expected_clamped_ms / 1000, tz=UTC
        ).isoformat().replace("+00:00", "Z")

        from mobe.core.domain.cells.kinds.org.network.request import OrgAddressV2
        from mobe.core.domain.cells.kinds.org.network.request.invitations import (
            AccountInvitation, register_invitation, resolve_proof,
        )
        from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock

        now_ms = int(base_now.timestamp() * 1000)
        outer_deadline = now_ms + 45_000
        outer = AccountInvitation.create(OrgAddressV2(space_id, ISSUER, "mbx-invite", clamped_sidecar.server_public), outer_deadline)
        nonce = outer.nonce(CAROL_SUB, CAROL_USER, CAROL_PUB)
        verified = VerifiedMailboxRequest(
            "req-invitation", "mbx-invite", ISSUER, CAROL_SUB, CAROL_USER, CAROL_PUB, now_ms, outer_deadline, nonce,
        )
        with mailbox_space_lock(owner_home, space_id):
            register_invitation(owner_home, outer, tailnet_id=space_id, now_ms=now_ms)
            assert resolve_proof(owner_home, space_id, space_id, verified, now_ms=now_ms, reserve=True) == outer_deadline
        bound_reply = clamped_issuer.issue_and_encrypt(
            operation_id="op-invitation", org=ORG, space_id=space_id, tailnet_id=space_id,
            mailbox_id="mbx-invite", verified_sub=CAROL_SUB, preferred_username=CAROL_USER,
            device_public_key=CAROL_PUB, request_id="req-invitation", invitation=InvitationProof(nonce, outer_deadline),
        )
        assert bound_reply.expires_at_ms == outer_deadline
        _, bound_payload = clamped_sidecar.mailbox_open(
            ciphertext=bound_reply.reply_ciphertext, request_id="req-invitation", mailbox_id="mbx-invite",
            org=space_id, uid=CAROL_SUB, owner=CAROL_USER, device_public_key=CAROL_PUB,
        )
        prefix = InvitationProof(nonce, outer_deadline).grant_prefix
        assert bound_payload.startswith(prefix)
        assert decode_invite(bound_payload.removeprefix(prefix)).tailnet["expiresAtMs"] == outer_deadline

        clock["now"] = base_now - timedelta(seconds=7200)
        expired_sidecar = _FakeSidecarMailbox(authority_member=authority.local)
        expired_issuer = OrgCredentialIssuer(
            service_factory=lambda: make_svc(ttl_seconds=60.0, mailbox=expired_sidecar),
            sidecar_mailbox=expired_sidecar,
        )
        expired_reply = expired_issuer.issue_and_encrypt(
            operation_id="op-past",
            org=ORG,
            space_id=space_id,
            tailnet_id=space_id,
            mailbox_id="mbx-1",
            verified_sub=BOB_SUB,
            preferred_username=BOB_USER,
            device_public_key=BOB_PUB,
            request_id="req-past",
        )
        _, expired_payload = expired_sidecar.mailbox_open(
            ciphertext=expired_reply.reply_ciphertext,
            request_id="req-past",
            mailbox_id="mbx-1",
            org=space_id,
            uid=BOB_SUB,
            owner=BOB_USER,
            device_public_key=BOB_PUB,
        )
        with pytest.raises(InviteError) as exp_err:
            decode_invite(expired_payload)
        assert exp_err.value.code == "INVITE_EXPIRED"
        clock["now"] = base_now

        with pytest.raises(OrgNetworkError) as retry_exp_err:
            OrgCredentialIssuer(
                service_factory=lambda: make_svc(mailbox=expired_sidecar),
                sidecar_mailbox=expired_sidecar,
            ).issue_and_encrypt(
                operation_id="op-past",
                org=ORG,
                space_id=space_id,
                tailnet_id=space_id,
                mailbox_id="mbx-1",
                verified_sub=BOB_SUB,
                preferred_username=BOB_USER,
                device_public_key=BOB_PUB,
                request_id="req-past",
            )
        assert retry_exp_err.value.code == "INVITE_EXPIRED"

        unauth_sidecar = _FakeSidecarMailbox(authority_member=authority.local)
        with pytest.raises(OrgNetworkError) as auth_err:
            OrgCredentialIssuer(
                service_factory=lambda: make_svc(actor_owner="mallory", mailbox=unauth_sidecar),
                sidecar_mailbox=unauth_sidecar,
            ).issue_and_encrypt(
                operation_id="op-unauth",
                org=ORG,
                space_id=space_id,
                tailnet_id=space_id,
                mailbox_id="mbx-1",
                verified_sub=BOB_SUB,
                preferred_username=BOB_USER,
                device_public_key=BOB_PUB,
                request_id="req-unauth",
            )
        assert auth_err.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert unauth_sidecar.create_calls == []

        sub_created = owner_svc.create(SUB_ORG, parent=ORG)
        sub_space_id = sub_created["spaceId"]
        sub_policy = CasbinOrgPolicy({ORG: {OWNER: ROLE_OWNER}, SUB_ORG: {OWNER: ROLE_OWNER}}, grants)
        sub_svc = make_org_network_service(
            fs=owner_rt.facade,
            home=owner_home,
            node_id="node-owner",
            owner=OWNER,
            store=OrgFsDirectoryStore(owner_rt.facade),
            policy=sub_policy,
            map_peer=lambda _p, _a: 41000,
            read_own_address=lambda: authority.local["address"],
            tailnet=make_tailnet_service(
                owner_home,
                rpc=rpc_for(sidecar),
                own_address=lambda: authority.local["address"],
            ),
            deployed_issuer=lambda: ISSUER,
            sleep=lambda _s: None,
            now=lambda: clock["now"],
        )
        sub_meta = json.loads(owner_rt.facade.read_text(sub_space_id, ORG_META_DOC)[0])
        sub_meta.update(acceptRequests=True, requestMailbox={"issuer": ISSUER, "mailboxId": "mbx-sub"})
        owner_rt.facade.write_text(sub_space_id, ORG_META_DOC, json.dumps(sub_meta))
        from mobe.core.domain.cells.kinds.org.network.request.address import decode_address_v2

        sub_address = decode_address_v2(sub_svc.address(SUB_ORG)["address"])
        assert sub_address.org_id == sub_space_id != space_id
        assert sub_address.authority_server_public == authority.local["serverPublic"]
        sub_reply = OrgCredentialIssuer(
            service_factory=lambda: sub_svc,
            sidecar_mailbox=sidecar,
        ).issue_and_encrypt(
            operation_id="op-sub-1",
            org=SUB_ORG,
            space_id=sub_space_id,
            tailnet_id=space_id,
            mailbox_id="mbx-sub",
            verified_sub=BOB_SUB,
            preferred_username=BOB_USER,
            device_public_key=BOB_PUB,
            request_id="req-sub-1",
        )
        _, sub_payload = sidecar.mailbox_open(
            ciphertext=sub_reply.reply_ciphertext,
            request_id="req-sub-1",
            mailbox_id="mbx-sub",
            org=sub_space_id,
            uid=BOB_SUB,
            owner=BOB_USER,
            device_public_key=BOB_PUB,
        )
        sub_decoded = decode_invite(sub_payload)
        assert sub_decoded.org == SUB_ORG
        assert sub_decoded.parent_org == ORG
        assert sub_decoded.tailnet is not None
        assert sub_decoded.tailnet["tailnetId"] == space_id
        assert sidecar.server_rows[sub_decoded.tailnet["inviteId"]]["spaceId"] == sub_space_id

        owner_rt.facade.write_text(
            space_id,
            ORG_META_DOC,
            json.dumps(
                {
                    "state": "active",
                    "acceptRequests": True,
                    "requestMailbox": {"issuer": ISSUER, "mailboxId": "mbx-w"},
                }
            ),
        )
        now_ms = int(base_now.timestamp() * 1000)
        write_private_mailbox(
            owner_home,
            org=ORG,
            space_id=space_id,
            issuer=ISSUER,
            mailbox_id="mbx-w",
            state="active",
            now_ms=now_ms,
        )
        replies: list[dict[str, Any]] = []

        class _WorkerMailbox:
            def create_mailbox(self, org_id: str, *, timeout: float | None = None) -> Any:
                raise AssertionError("not called")

            def lookup_mailbox_for_org(self, org_id: str) -> Any:
                return None

            def list_requests(
                self, mailbox_id: str, *, cursor: str | None = None, limit: int | None = None, timeout: float | None = None
            ) -> MailboxRequestPage:
                if mailbox_id != "mbx-w":
                    return MailboxRequestPage(items=(), next_cursor=None)
                return MailboxRequestPage(
                    items=(
                        MailboxRequestItem(
                            mailbox_id="mbx-w",
                            request_id="req-w-1",
                            status="pending",
                            request_jwt="jwt-secret",
                            created_at_ms=now_ms - 1000,
                            expires_at_ms=now_ms + 3600_000,
                        ),
                    ),
                    next_cursor="c-w-1",
                )

            def reply_request(
                self,
                mailbox_id: str,
                request_id: str,
                *,
                decision: str,
                reply_ciphertext: str | None = None,
                error_code: str | None = None,
                retry_after_ms: int | None = None,
                timeout: float | None = None,
            ) -> Any:
                replies.append(
                    {
                        "requestId": request_id,
                        "decision": decision,
                        "replyCiphertext": reply_ciphertext,
                    }
                )
                return None

            def close_mailbox(self, mailbox_id: str, *, timeout: float | None = None) -> Any:
                raise AssertionError("not called")

        class _StaticVerifier:
            def verify_request(
                self, item: MailboxRequestItem, *, expected_issuer: str, expected_mailbox_id: str, now_ms: int
            ) -> VerifiedMailboxRequest:
                return VerifiedMailboxRequest(
                    request_id=item.request_id,
                    mailbox_id=expected_mailbox_id,
                    issuer=expected_issuer,
                    sub=CAROL_SUB,
                    preferred_username=CAROL_USER,
                    device_public_key=CAROL_PUB,
                    iat_ms=now_ms - 1000,
                    exp_ms=now_ms + 3600_000,
                )

        class _AllowPrecheck:
            def precheck_admission(
                self, *, org: str, space_id: str, tailnet_id: str, owner: str, verified_sub: str
            ) -> str:
                assert owner == CAROL_USER and verified_sub == CAROL_SUB
                return ""

        worker_ports = RequestMailboxPorts(
            mailbox=_WorkerMailbox(),
            verifier=_StaticVerifier(),
            issuer=issuer,
            precheck=_AllowPrecheck(),
            deployed_issuer=lambda: ISSUER,
        )
        summary = process_org_mailbox_once(
            home=owner_home,
            fs=owner_rt.facade,
            org=ORG,
            space_id=space_id,
            tailnet_id=space_id,
            ports=worker_ports,
            now_ms=now_ms,
        )
        assert summary == {"approved": 1, "rejected": 0, "deferred": 0, "skipped": 0}
        assert len(replies) == 1 and replies[0]["decision"] == "approve"
        _, worker_payload = sidecar.mailbox_open(
            ciphertext=replies[0]["replyCiphertext"],
            request_id="req-w-1",
            mailbox_id="mbx-w",
            org=space_id,
            uid=CAROL_SUB,
            owner=CAROL_USER,
            device_public_key=CAROL_PUB,
        )
        worker_link = decode_invite(worker_payload)
        assert worker_link.tailnet is not None
        worker_row = sidecar.server_rows[worker_link.tailnet["inviteId"]]
        assert worker_row["boundOwner"] == CAROL_USER
        assert worker_row["boundSubject"] == CAROL_SUB
        assert worker_row["boundClientPublic"] == CAROL_PUB

        class _OversizedSealSidecar(_FakeSidecarMailbox):
            def mailbox_seal(self, *, binding: dict[str, Any], payload: str, timeout: float | None = None, cancel: Any = None) -> dict[str, str]:
                return {"authorityServerPublic": self.server_public, "ciphertext": "A" * 32769}

        oversized_sidecar = _OversizedSealSidecar(authority_member=authority.local)
        with pytest.raises(OrgNetworkError) as oversized_err:
            OrgCredentialIssuer(
                service_factory=lambda: make_svc(mailbox=oversized_sidecar),
                sidecar_mailbox=oversized_sidecar,
            ).issue_and_encrypt(
                operation_id="op-oversized",
                org=ORG,
                space_id=space_id,
                tailnet_id=space_id,
                mailbox_id="mbx-1",
                verified_sub=BOB_SUB,
                preferred_username=BOB_USER,
                device_public_key=BOB_PUB,
                request_id="req-oversized",
            )
        assert oversized_err.value.code == "AUTHORITY_UNREACHABLE"

        owner_rt.facade.write_text(space_id, ORG_META_DOC, json.dumps({"state": "deleted"}))
        deleted_sidecar = _FakeSidecarMailbox(authority_member=authority.local)
        with pytest.raises(OrgNetworkError) as del_err:
            OrgCredentialIssuer(
                service_factory=lambda: make_svc(mailbox=deleted_sidecar),
                sidecar_mailbox=deleted_sidecar,
            ).issue_and_encrypt(
                operation_id="op-deleted",
                org=ORG,
                space_id=space_id,
                tailnet_id=space_id,
                mailbox_id="mbx-1",
                verified_sub=BOB_SUB,
                preferred_username=BOB_USER,
                device_public_key=BOB_PUB,
                request_id="req-deleted",
            )
        assert del_err.value.code == "ORG_ALREADY_DELETED"
        assert deleted_sidecar.create_calls == []

        serialized_logs = json.dumps(logs)
        assert decoded.token not in serialized_logs
        assert "mobe-invite:v3:" not in serialized_logs
        assert reply.reply_ciphertext not in serialized_logs
        assert authority.local["address"] not in serialized_logs
    finally:
        network.forget("node-owner")
        owner_rt.close()
        actor_hosts.shutdown(5.0)
