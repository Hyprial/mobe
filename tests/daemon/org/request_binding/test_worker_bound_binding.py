# Decision record (tailnet slice 2 verified 3-field device binding, 2026-12-12):
# - Covers authority worker enforcement of existing signed JWT identity and
#   per-authority derived X25519 key (sub, preferred_username, devicePublicKey)
#   without approval-time masterPublic pinning.
# - Verifies missing/invalid/zero input refusal, raw item vs verified JWT
#   cross-check mismatches, durable retry-state drift refusal across issuing
#   and issued records, and terminal issuer conflict refusal using synthetic
#   fixtures only.
"""Focused worker tests for signed UID and derived devicePublicKey binding."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import base64
import json
from pathlib import Path
from typing import Any

from mobe.core.domain.cells.kinds.org.network.request import (
    IssuedCredentialReply,
    MailboxReplyReceipt,
    MailboxRequestItem,
    MailboxRequestPage,
    RequestMailboxPorts,
    VerifiedMailboxRequest,
    process_org_mailbox_once,
    read_request_record,
    write_private_mailbox,
    write_request_record,
)
from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkError
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.identity import ORG_META_DOC

ISSUER = "https://accounts.example.test"
ORG = "group-bound"
MAILBOX_ID = "mbx-bound-1"
BOB_SUB = "ba_user_bob_bound_01"
CAROL_SUB = "ba_user_carol_bound_02"
BOB_USER = "Bob Display"
CAROL_USER = "Carol Display"
DEV_KEY_A = "nodekey:" + "11" * 32
DEV_KEY_B = "nodekey:" + "22" * 32
ZERO_KEY = "nodekey:" + "00" * 32
NONCE = "6C4x3t3oY0VprR2oFc1nAg"
NOW_MS = 1_791_028_800_000


def _wire_b64url(nodekey: str) -> str:
    raw = bytes.fromhex(nodekey.removeprefix("nodekey:"))
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _create_space(fs: LocalOrgFs, home: Path, org: str, *, mailbox_id: str = MAILBOX_ID) -> str:
    dir_sp = fs.create_space(org)
    acl_sp = fs.create_space(f"{org}-acl")
    fs.update_space_meta(dir_sp.space_id, {"aclSpaceId": acl_sp.space_id})
    fs.mkdir(dir_sp.space_id, "directory")
    fs.write_text(
        dir_sp.space_id,
        ORG_META_DOC,
        json.dumps(
            {
                "state": "active",
                "acceptRequests": True,
                "requestMailbox": {"issuer": ISSUER, "mailboxId": mailbox_id},
            }
        ),
    )
    write_private_mailbox(
        home,
        org=org,
        space_id=dir_sp.space_id,
        issuer=ISSUER,
        mailbox_id=mailbox_id,
        state="active",
        now_ms=NOW_MS,
    )
    return dir_sp.space_id


class _FakeMailbox:
    def __init__(self, items: list[MailboxRequestItem]) -> None:
        self.items = items
        self.replies: list[dict[str, Any]] = []

    def create_mailbox(self, org_id: str, *, timeout: float | None = None) -> Any:
        raise AssertionError("not called")

    def lookup_mailbox_for_org(self, org_id: str) -> Any:
        return None

    def list_requests(
        self,
        mailbox_id: str,
        *,
        cursor: str | None = None,
        limit: int | None = None,
        timeout: float | None = None,
    ) -> MailboxRequestPage:
        return MailboxRequestPage(items=tuple(self.items), next_cursor="c-1")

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
    ) -> MailboxReplyReceipt:
        self.replies.append(
            {
                "mailboxId": mailbox_id,
                "requestId": request_id,
                "decision": decision,
                "replyCiphertext": reply_ciphertext,
                "errorCode": error_code,
            }
        )
        return MailboxReplyReceipt(
            mailbox_id=mailbox_id,
            request_id=request_id,
            status="replied" if decision == "approve" else "refused",
        )

    def close_mailbox(self, mailbox_id: str, *, timeout: float | None = None) -> Any:
        raise AssertionError("not called")


class _MapVerifier:
    def __init__(self, mapping: dict[str, VerifiedMailboxRequest]) -> None:
        self.mapping = mapping

    def verify_request(
        self,
        item: MailboxRequestItem,
        *,
        expected_issuer: str,
        expected_mailbox_id: str,
        now_ms: int,
    ) -> VerifiedMailboxRequest:
        return self.mapping[item.request_id]


class _AllowPrecheck:
    def precheck_admission(
        self, *, org: str, space_id: str, tailnet_id: str, owner: str, verified_sub: str
    ) -> str:
        return ""


class _RecordingIssuer:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_once: Exception | None = None

    def issue_and_encrypt(
        self,
        *,
        operation_id: str,
        org: str,
        space_id: str,
        tailnet_id: str,
        mailbox_id: str,
        verified_sub: str,
        preferred_username: str,
        device_public_key: str,
        request_id: str,
    ) -> IssuedCredentialReply:
        self.calls.append(
            {
                "operationId": operation_id,
                "org": org,
                "spaceId": space_id,
                "tailnetId": tailnet_id,
                "mailboxId": mailbox_id,
                "sub": verified_sub,
                "preferredUsername": preferred_username,
                "devicePublicKey": device_public_key,
                "requestId": request_id,
            }
        )
        if self.fail_once is not None:
            err = self.fail_once
            self.fail_once = None
            raise err
        return IssuedCredentialReply(
            reply_ciphertext=f"sealed-cipher-{operation_id}",
            expires_at_ms=NOW_MS + 3_600_000,
        )


def _item(
    request_id: str,
    *,
    uid: str | None = BOB_SUB,
    device_public_key: str | None = None,
    nonce: str | None = NONCE,
) -> MailboxRequestItem:
    return MailboxRequestItem(
        mailbox_id=MAILBOX_ID,
        request_id=request_id,
        status="pending",
        request_jwt="synthetic-jwt-payload",
        created_at_ms=NOW_MS - 10_000,
        expires_at_ms=NOW_MS + 3_600_000,
        uid=uid,
        device_public_key=device_public_key,
        nonce=nonce,
    )


def _verified(
    request_id: str,
    *,
    sub: str = BOB_SUB,
    preferred_username: str = BOB_USER,
    device_public_key: str = DEV_KEY_A,
    nonce: str | None = NONCE,
) -> VerifiedMailboxRequest:
    return VerifiedMailboxRequest(
        request_id=request_id,
        mailbox_id=MAILBOX_ID,
        issuer=ISSUER,
        sub=sub,
        preferred_username=preferred_username,
        device_public_key=device_public_key,
        iat_ms=NOW_MS - 1_000,
        exp_ms=NOW_MS + 240_000,
        nonce=nonce,
    )


def test_worker_refuses_missing_invalid_zero_or_mismatched_uid_and_derived_key(
    tmp_path: Path,
) -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    space_id = _create_space(fs, tmp_path, ORG)
    items = [
        _item("req-empty-sub", uid=None),
        _item("req-colon-sub", uid=None),
        _item("req-empty-owner"),
        _item("req-empty-dev"),
        _item("req-malformed-dev"),
        _item("req-zero-dev"),
        _item("req-uid-mismatch", uid=CAROL_SUB),
        _item("req-dev-mismatch-nodekey", device_public_key=DEV_KEY_B),
        _item("req-dev-mismatch-wire", device_public_key=_wire_b64url(DEV_KEY_B)),
        _item("req-dev-malformed-item", device_public_key="not-valid-base64url!"),
        _item("req-nonce-mismatch", nonce="other-nonce-value-1234"),
    ]
    verifier = _MapVerifier(
        {
            "req-empty-sub": _verified("req-empty-sub", sub=""),
            "req-colon-sub": _verified("req-colon-sub", sub="user:bob"),
            "req-empty-owner": _verified("req-empty-owner", preferred_username=""),
            "req-empty-dev": _verified("req-empty-dev", device_public_key=""),
            "req-malformed-dev": _verified("req-malformed-dev", device_public_key="nodekey:bad"),
            "req-zero-dev": _verified("req-zero-dev", device_public_key=ZERO_KEY),
            "req-uid-mismatch": _verified("req-uid-mismatch", sub=BOB_SUB),
            "req-dev-mismatch-nodekey": _verified("req-dev-mismatch-nodekey", device_public_key=DEV_KEY_A),
            "req-dev-mismatch-wire": _verified("req-dev-mismatch-wire", device_public_key=DEV_KEY_A),
            "req-dev-malformed-item": _verified("req-dev-malformed-item", device_public_key=DEV_KEY_A),
            "req-nonce-mismatch": _verified("req-nonce-mismatch", nonce=NONCE),
        }
    )
    mailbox = _FakeMailbox(items)
    issuer = _RecordingIssuer()
    ports = RequestMailboxPorts(
        mailbox=mailbox,
        verifier=verifier,
        issuer=issuer,
        precheck=_AllowPrecheck(),
        deployed_issuer=lambda: ISSUER,
    )
    summary = process_org_mailbox_once(
        home=tmp_path,
        fs=fs,
        org=ORG,
        space_id=space_id,
        tailnet_id=space_id,
        ports=ports,
        now_ms=NOW_MS,
    )
    assert summary == {"approved": 0, "rejected": len(items), "deferred": 0, "skipped": 0}
    assert issuer.calls == []
    assert all(
        row["decision"] == "refuse" and row["errorCode"] == "invalid_request"
        for row in mailbox.replies
    )


def test_worker_accepts_wire_and_nodekey_match_and_refuses_retry_binding_drift(
    tmp_path: Path,
) -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    space_id = _create_space(fs, tmp_path, ORG)
    for req_id, drift_kwargs in (
        ("req-drift-sub", {"sub": CAROL_SUB}),
        ("req-drift-owner", {"preferred_username": CAROL_USER}),
        ("req-drift-dev", {"device_public_key": DEV_KEY_B}),
    ):
        mailbox = _FakeMailbox(
            [_item(req_id, uid=BOB_SUB, device_public_key=_wire_b64url(DEV_KEY_A))]
        )
        issuer = _RecordingIssuer()
        issuer.fail_once = RuntimeError("transient-sidecar-error")
        ports = RequestMailboxPorts(
            mailbox=mailbox,
            verifier=_MapVerifier({req_id: _verified(req_id)}),
            issuer=issuer,
            precheck=_AllowPrecheck(),
            deployed_issuer=lambda: ISSUER,
        )
        first = process_org_mailbox_once(
            home=tmp_path, fs=fs, org=ORG, space_id=space_id, tailnet_id=space_id,
            ports=ports, now_ms=NOW_MS,
        )
        assert first == {"approved": 0, "rejected": 0, "deferred": 1, "skipped": 0}
        saved = read_request_record(tmp_path, space_id, MAILBOX_ID, req_id)
        assert saved is not None and saved["state"] == "issuing"
        assert (saved["sub"], saved["preferredUsername"], saved["devicePublicKey"]) == (
            BOB_SUB, BOB_USER, DEV_KEY_A,
        )

        drift_item = _item(
            req_id,
            uid=drift_kwargs.get("sub", BOB_SUB),
            device_public_key=drift_kwargs.get("device_public_key", DEV_KEY_A),
        )
        drift_mailbox = _FakeMailbox([drift_item])
        drift_ports = RequestMailboxPorts(
            mailbox=drift_mailbox,
            verifier=_MapVerifier({req_id: _verified(req_id, **drift_kwargs)}),
            issuer=issuer,
            precheck=_AllowPrecheck(),
            deployed_issuer=lambda: ISSUER,
        )
        drifted = process_org_mailbox_once(
            home=tmp_path, fs=fs, org=ORG, space_id=space_id, tailnet_id=space_id,
            ports=drift_ports, now_ms=NOW_MS + 1_000,
        )
        assert drifted == {"approved": 0, "rejected": 1, "deferred": 0, "skipped": 0}
        assert len(issuer.calls) == 1
        assert drift_mailbox.replies[-1]["decision"] == "refuse"
        assert drift_mailbox.replies[-1]["errorCode"] == "operation_conflict"

    ok_mailbox = _FakeMailbox(
        [_item("req-ok-retry", uid=BOB_SUB, device_public_key=_wire_b64url(DEV_KEY_A))]
    )
    ok_issuer = _RecordingIssuer()
    ok_issuer.fail_once = RuntimeError("transient-error")
    ok_ports = RequestMailboxPorts(
        mailbox=ok_mailbox,
        verifier=_MapVerifier({"req-ok-retry": _verified("req-ok-retry")}),
        issuer=ok_issuer,
        precheck=_AllowPrecheck(),
        deployed_issuer=lambda: ISSUER,
    )
    process_org_mailbox_once(
        home=tmp_path, fs=fs, org=ORG, space_id=space_id, tailnet_id=space_id,
        ports=ok_ports, now_ms=NOW_MS + 2_000,
    )
    second = process_org_mailbox_once(
        home=tmp_path, fs=fs, org=ORG, space_id=space_id, tailnet_id=space_id,
        ports=ok_ports, now_ms=NOW_MS + 3_000,
    )
    assert second == {"approved": 1, "rejected": 0, "deferred": 0, "skipped": 0}
    assert len(ok_issuer.calls) == 2
    assert ok_issuer.calls[0]["operationId"] == ok_issuer.calls[1]["operationId"]
    assert ok_issuer.calls[1]["sub"] == BOB_SUB
    assert ok_issuer.calls[1]["preferredUsername"] == BOB_USER
    assert ok_issuer.calls[1]["devicePublicKey"] == DEV_KEY_A
    assert ok_mailbox.replies[-1]["decision"] == "approve"


def test_name_bound_pending_reply_requires_a_fresh_request(tmp_path: Path) -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    space_id = _create_space(fs, tmp_path, ORG)
    mailbox = _FakeMailbox([_item("req-old")])
    issuer = _RecordingIssuer()
    ports = RequestMailboxPorts(
        mailbox=mailbox, verifier=_MapVerifier({}), issuer=issuer, deployed_issuer=lambda: ISSUER,
    )
    write_request_record(tmp_path, {
        "spaceId": space_id, "mailboxId": MAILBOX_ID, "requestId": "req-old",
        "state": "issued", "decision": "approve", "replyCiphertext": "name-bound-ciphertext",
        "sub": BOB_SUB, "preferredUsername": BOB_USER, "devicePublicKey": DEV_KEY_A,
    })

    result = process_org_mailbox_once(
        home=tmp_path, fs=fs, org=ORG, space_id=space_id, tailnet_id=space_id, ports=ports, now_ms=NOW_MS,
    )
    assert result["rejected"] == 1
    assert issuer.calls == []
    assert mailbox.replies == [{
        "mailboxId": MAILBOX_ID, "requestId": "req-old", "decision": "refuse",
        "replyCiphertext": None, "errorCode": "request_expired",
    }]


def test_worker_refuses_corrupt_persisted_records_and_terminal_issuer_errors(
    tmp_path: Path,
) -> None:
    fs = LocalOrgFs(author="user:alice", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry))
    space_id = _create_space(fs, tmp_path, ORG)
    write_request_record(
        tmp_path,
        {
            "spaceId": space_id,
            "mailboxId": MAILBOX_ID,
            "requestId": "req-corrupt-issuing",
            "replyBindingVersion": 2,
            "operationId": "mbxop-corrupt-1",
            "sub": BOB_SUB,
            "preferredUsername": BOB_USER,
            "devicePublicKey": "",
            "state": "issuing",
            "decision": "approve",
            "createdAtMs": NOW_MS - 1_000,
            "updatedAtMs": NOW_MS - 1_000,
        },
    )
    write_request_record(
        tmp_path,
        {
            "spaceId": space_id,
            "mailboxId": MAILBOX_ID,
            "requestId": "req-corrupt-issued",
            "replyBindingVersion": 2,
            "operationId": "mbxop-corrupt-2",
            "sub": BOB_SUB,
            "preferredUsername": BOB_USER,
            "devicePublicKey": ZERO_KEY,
            "state": "issued",
            "decision": "approve",
            "replyCiphertext": "sealed-corrupt-binding",
            "createdAtMs": NOW_MS - 1_000,
            "updatedAtMs": NOW_MS - 1_000,
        },
    )
    mailbox = _FakeMailbox(
        [
            _item("req-corrupt-issuing"),
            _item("req-corrupt-issued"),
            _item("req-issuer-conflict"),
            _item("req-issuer-operation-conflict"),
            _item("req-issuer-invalid"),
        ]
    )

    class _TerminalIssuer(_RecordingIssuer):
        def issue_and_encrypt(self, **kwargs: Any) -> IssuedCredentialReply:
            self.calls.append(dict(kwargs))
            if kwargs["request_id"] == "req-issuer-conflict":
                raise OrgNetworkError("MEMBER_CONFLICT", "membership changed after precheck")
            if kwargs["request_id"] == "req-issuer-operation-conflict":
                raise OrgNetworkError("OPERATION_CONFLICT", "binding drift")
            raise OrgNetworkError("INVITE_INVALID", "invalid binding")

    issuer = _TerminalIssuer()
    ports = RequestMailboxPorts(
        mailbox=mailbox,
        verifier=_MapVerifier(
            {
                "req-corrupt-issuing": _verified("req-corrupt-issuing"),
                "req-corrupt-issued": _verified("req-corrupt-issued"),
                "req-issuer-conflict": _verified("req-issuer-conflict"),
                "req-issuer-operation-conflict": _verified("req-issuer-operation-conflict"),
                "req-issuer-invalid": _verified("req-issuer-invalid"),
            }
        ),
        issuer=issuer,
        precheck=_AllowPrecheck(),
        deployed_issuer=lambda: ISSUER,
    )
    summary = process_org_mailbox_once(
        home=tmp_path,
        fs=fs,
        org=ORG,
        space_id=space_id,
        tailnet_id=space_id,
        ports=ports,
        now_ms=NOW_MS,
    )
    assert summary == {"approved": 0, "rejected": 5, "deferred": 0, "skipped": 0}
    assert len(issuer.calls) == 3
    by_req = {row["requestId"]: row for row in mailbox.replies}
    assert by_req["req-corrupt-issuing"]["errorCode"] == "operation_conflict"
    assert by_req["req-corrupt-issued"]["errorCode"] == "invalid_request"
    assert by_req["req-issuer-conflict"]["errorCode"] == "member_conflict"
    assert by_req["req-issuer-operation-conflict"]["errorCode"] == "operation_conflict"
    assert by_req["req-issuer-invalid"]["errorCode"] == "invite_invalid"
