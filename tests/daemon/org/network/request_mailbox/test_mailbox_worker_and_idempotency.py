"""Red-green tests for BetterAuth mailbox processing, 24h offline lifetime, idempotency, close race, and account generation."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody
from tests.support.actor_hosts import module_actor_host_registry
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

from mobe.core.app.application.netendpoints.org_admission import precheck_org_member_admission
from mobe.core.app.composition.cells import cell_runtime, close_cell_runtime
from mobe.core.domain.cells.kinds.org.cell_actor import (
    ensure_owner_org_cell,
    retire_owner_org_cell,
)
from mobe.core.domain.cells.model import CellMember
from mobe.core.domain.cells.kinds.org.network.create.recovery import write_default_acl_policy
from mobe.core.domain.cells.kinds.org.network.request import (
    IssuedCredentialReply,
    MailboxClosed,
    MailboxCreated,
    MailboxReplyReceipt,
    MailboxReplyTerminal,
    MailboxRequestInvalid,
    MailboxRequestItem,
    MailboxRequestPage,
    MailboxVerifierUnavailable,
    OrgRequestMailboxWorker,
    RequestMailboxPorts,
    VerifiedMailboxRequest,
    execute_mailbox_close,
    notify_org_request_policy_changed_for_app,
    prepare_request_policy_set,
    process_org_mailbox_once,
    read_request_record,
    start_org_request_mailbox_worker_for_app,
    stop_org_request_mailbox_worker_for_app,
    write_private_mailbox,
)
from mobe.core.domain.cells.kinds.org.network.request.worker import (
    _poll_space_for_app,
    _terminal_reply_code,
)
from mobe.core.edge.adapters.storage.replicated_spaces import LocalOrgFs
from mobe.identity import ORG_META_DOC
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    _OrgApp,
)
from tests.support.tailnet_membership import key

ISSUER = "https://accounts.example.test"
BOB_SUB = uid_for("bob-mailbox")
CAROL_SUB = uid_for("carol-mailbox")
DAVE_SUB = "ba_user_dave_9zKq3mX7"
ERIN_SUB = uid_for("erin-mailbox")
BOB_USER = "Jane Doe"
CAROL_USER = "carol.smith+1"
DAVE_USER = "dave-team_01"
ERIN_USER = "erin"
BOB_PUB = key("device-bob")
CAROL_PUB = key("device-carol")
DAVE_PUB = key("device-dave")
ERIN_PUB = key("device-erin")
NOW_MS = 1_791_028_800_000
HOUR_MS = 3_600_000


def _make_org_app(tmp_path: Path) -> _OrgApp:
    runtime = SimpleNamespace(facade=LocalOrgFs(author=f"user:{ALICE_OWNER}", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
    app = _OrgApp(
        tmp_path,
        owner=ALICE_OWNER,
        user_id=ALICE_UID,
        node_id="node-a",
        device_uid=ALICE_DEVICE_UID,
        runtime=runtime,
    )
    app.network_isolated = True
    app._orgfs_runtime = runtime
    app._require_orgfs_runtime = lambda: runtime
    return app


def _close_org_app(app: _OrgApp) -> None:
    close_cell_runtime(app)
    app._actor_hosts.shutdown()


def _create_org(
    app: _OrgApp,
    org: str,
    *,
    accept: bool = True,
    mailbox_id: str = "mbx-1",
    parent: str | None = None,
    parent_space_id: str | None = None,
    tailnet_id: str | None = None,
    bind_cell: bool = True,
) -> tuple[str, str]:
    fs = app._orgfs_runtime.facade
    dir_sp = fs.create_space(org)
    acl_sp = fs.create_space(f"{org}-acl")
    write_default_acl_policy(fs, acl_sp.space_id)
    fs.update_space_meta(dir_sp.space_id, {"aclSpaceId": acl_sp.space_id})
    fs.mkdir(dir_sp.space_id, "directory")
    meta: dict[str, Any] = {
        "state": "active",
        "acceptRequests": accept,
        "requestMailbox": {"issuer": ISSUER, "mailboxId": mailbox_id},
    }
    if parent is not None:
        meta.update({"parent": parent, "parentSpaceId": parent_space_id, "tailnetId": tailnet_id})
    fs.write_text(dir_sp.space_id, ORG_META_DOC, json.dumps(meta))
    if bind_cell:
        assert ensure_owner_org_cell(app, org=org, space_id=dir_sp.space_id) is not None
    write_private_mailbox(
        app.mobe_home,
        org=org,
        space_id=dir_sp.space_id,
        issuer=ISSUER,
        mailbox_id=mailbox_id,
        state="active",
        now_ms=NOW_MS,
    )
    return dir_sp.space_id, acl_sp.space_id


class _FakeMailboxPort:
    def __init__(self) -> None:
        self.pending: list[MailboxRequestItem] = []
        self.replies: list[dict[str, Any]] = []
        self.closed_mailboxes: list[str] = []
        self.fail_reply_once = False
        self.terminal_reply_error: Exception | None = None
        self.by_org_id: dict[str, MailboxCreated] = {}

    def create_mailbox(self, org_id: str, *, timeout: float | None = None) -> MailboxCreated:
        created = MailboxCreated(mailbox_id="mbx-created", issuer=ISSUER)
        self.by_org_id[org_id] = created
        return created

    def lookup_mailbox_for_org(self, org_id: str) -> MailboxCreated | None:
        return self.by_org_id.get(org_id)

    def list_requests(
        self, mailbox_id: str, *, cursor: str | None = None, limit: int | None = None, timeout: float | None = None
    ) -> MailboxRequestPage:
        return MailboxRequestPage(items=tuple(self.pending), next_cursor="c-1")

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
        if self.terminal_reply_error is not None:
            err = self.terminal_reply_error
            self.terminal_reply_error = None
            raise err
        if self.fail_reply_once:
            self.fail_reply_once = False
            raise RuntimeError("transient-reply-network-error")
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

    def close_mailbox(self, mailbox_id: str, *, timeout: float | None = None) -> MailboxClosed:
        self.closed_mailboxes.append(mailbox_id)
        return MailboxClosed(mailbox_id=mailbox_id, closed=True)


class _FakeVerifier:
    def __init__(self, mapping: dict[str, Any]) -> None:
        self.mapping = mapping

    def verify_request(
        self,
        item: MailboxRequestItem,
        *,
        expected_issuer: str,
        expected_mailbox_id: str,
        now_ms: int,
    ) -> VerifiedMailboxRequest:
        outcome = self.mapping[item.request_id]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _FakeIssuer:
    def __init__(self, *, grant_ttl_ms: int = HOUR_MS) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_once = False
        self.grant_ttl_ms = grant_ttl_ms
        self.on_issue_enter: Any = None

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
        if self.on_issue_enter is not None:
            self.on_issue_enter()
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
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("interrupted-during-issue")
        return IssuedCredentialReply(
            reply_ciphertext=f"sealed-{operation_id}",
            expires_at_ms=NOW_MS + self.grant_ttl_ms,
        )


class _AppPrecheck:
    def __init__(self, app: _OrgApp) -> None:
        self._app = app
        self.calls: list[dict[str, str]] = []

    def precheck_admission(
        self, *, org: str, space_id: str, tailnet_id: str, owner: str, verified_sub: str
    ) -> str:
        self.calls.append(
            {
                "org": org,
                "spaceId": space_id,
                "tailnetId": tailnet_id,
                "owner": owner,
                "verifiedSub": verified_sub,
            }
        )
        return precheck_org_member_admission(
            self._app,
            tailnet_id=tailnet_id,
            space_id=space_id,
            owner=owner,
            verified_sub=verified_sub,
        )


def _verified(
    request_id: str,
    *,
    mailbox_id: str = "mbx-1",
    issuer: str = ISSUER,
    sub: str = BOB_SUB,
    preferred_username: str = BOB_USER,
    device_public_key: str = BOB_PUB,
    iat_ms: int = NOW_MS - 60_000,
    exp_ms: int = NOW_MS + 240_000,
    nonce: str | None = "6C4x3t3oY0VprR2oFc1nAg",
) -> VerifiedMailboxRequest:
    return VerifiedMailboxRequest(
        request_id=request_id,
        mailbox_id=mailbox_id,
        issuer=issuer,
        sub=sub,
        preferred_username=preferred_username,
        device_public_key=device_public_key,
        iat_ms=iat_ms,
        exp_ms=exp_ms,
        nonce=nonce,
    )


def _item(
    request_id: str,
    *,
    mailbox_id: str = "mbx-1",
    status: str = "pending",
    request_jwt: str | None = "signed-jws-secret-token",
    expires_at_ms: int | None = NOW_MS + 6 * HOUR_MS,
    uid: str | None = None,
    nonce: str | None = "6C4x3t3oY0VprR2oFc1nAg",
) -> MailboxRequestItem:
    return MailboxRequestItem(
        mailbox_id=mailbox_id,
        request_id=request_id,
        status=status,
        request_jwt=request_jwt,
        created_at_ms=NOW_MS - 18 * HOUR_MS,
        expires_at_ms=expires_at_ms,
        uid=uid,
        nonce=nonce,
    )


def test_jwt_contract_24h_offline_lifetime_precheck_and_fail_closed_cell(tmp_path: Path) -> None:
    app = _make_org_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        root_dir, root_acl = _create_org(app, "group-req")
        sub_dir, _ = _create_org(
            app,
            "group-req-sub",
            mailbox_id="mbx-sub",
            parent="group-req",
            parent_space_id=root_dir,
            tailnet_id=root_dir,
        )
        fs.invite(root_dir, f"user:{CAROL_USER}", "rw")
        fs.invite(root_acl, f"user:{CAROL_USER}", "ro")
        root_cell = ensure_owner_org_cell(app, org="group-req", space_id=root_dir)
        assert root_cell is not None
        rt = cell_runtime(app)
        assert rt is not None
        rt.update(
            root_cell.cell_id,
            members=(*root_cell.members, CellMember(f"u.{ERIN_SUB}", "member")),
            params={
                **root_cell.params,
                "org.members": {
                    **dict(root_cell.param("org.members") or {}),
                    f"u.{ERIN_SUB}": {
                        "username": "erin-legacy-alias",
                        "joinedAtMs": 1000,
                        "invitedBy": f"u.{ALICE_UID}",
                        "devices": [],
                    },
                },
            },
            expect_revision=root_cell.revision,
        )

        mailbox_port = _FakeMailboxPort()
        issuer_port = _FakeIssuer()
        precheck_port = _AppPrecheck(app)
        verifier = _FakeVerifier(
            {
                "req-bad-iss": _verified("req-bad-iss", issuer="https://evil.example"),
                "req-bad-mbx": _verified("req-bad-mbx", mailbox_id="mbx-wrong"),
                "req-bad-sig": MailboxRequestInvalid("INVALID_REQUEST", "bad-signature"),
                "req-jwks-down": MailboxVerifierUnavailable("jwks-unreachable"),
                "req-missing-sub": _verified("req-missing-sub", sub=""),
                "req-missing-user": _verified("req-missing-user", preferred_username=""),
                "req-bad-nonce": _verified("req-bad-nonce", nonce="different-nonce-value"),
                "req-proof-exp-exc": MailboxRequestInvalid("REQUEST_EXPIRED", "proof-expired"),
                "req-sig-exp": _verified("req-sig-exp", iat_ms=NOW_MS - 360_000, exp_ms=NOW_MS - 1),
                "req-item-exp": _verified("req-item-exp"),
                "req-skew": _verified("req-skew", iat_ms=NOW_MS + 45_000, exp_ms=NOW_MS + 345_000),
                "req-unrecorded-seat": _verified(
                    "req-unrecorded-seat",
                    sub=CAROL_SUB,
                    preferred_username=CAROL_USER,
                    device_public_key=CAROL_PUB,
                ),
                "req-conflict-sub": _verified(
                    "req-conflict-sub",
                    sub=ERIN_SUB,
                    preferred_username=ERIN_USER,
                    device_public_key=ERIN_PUB,
                ),
                "req-offline-18h": _verified(
                    "req-offline-18h",
                    sub=BOB_SUB,
                    preferred_username=BOB_USER,
                    device_public_key=BOB_PUB,
                    iat_ms=NOW_MS - 30_000,
                    exp_ms=NOW_MS + 270_000,
                ),
                "req-nanoid-sub": _verified(
                    "req-nanoid-sub",
                    sub=DAVE_SUB,
                    preferred_username=DAVE_USER,
                    device_public_key=DAVE_PUB,
                ),
                "req-sub-noparent": _verified(
                    "req-sub-noparent",
                    mailbox_id="mbx-sub",
                    sub=BOB_SUB,
                    preferred_username=BOB_USER,
                    device_public_key=BOB_PUB,
                ),
                "req-sub-parent-ok": _verified(
                    "req-sub-parent-ok",
                    mailbox_id="mbx-sub",
                    sub=CAROL_SUB,
                    preferred_username=CAROL_USER,
                    device_public_key=CAROL_PUB,
                ),
            }
        )
        ports = RequestMailboxPorts(
            mailbox=mailbox_port,
            verifier=verifier,
            issuer=issuer_port,
            precheck=precheck_port,
            deployed_issuer=lambda: ISSUER,
        )
        mailbox_port.pending = [
            _item("req-completed-skip", status="completed", request_jwt=None),
            _item("req-bad-iss"),
            _item("req-bad-mbx"),
            _item("req-bad-sig"),
            _item("req-jwks-down"),
            _item("req-missing-sub"),
            _item("req-missing-user"),
            _item("req-bad-nonce"),
            _item("req-proof-exp-exc"),
            _item("req-sig-exp"),
            _item("req-item-exp", expires_at_ms=NOW_MS - 10),
            _item("req-skew"),
            _item("req-unrecorded-seat"),
            _item("req-conflict-sub"),
            _item("req-offline-18h", uid=BOB_SUB),
            _item("req-nanoid-sub"),
        ]
        logs: list[tuple[str, str, str, dict[str, Any]]] = []
        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=fs,
            org="group-req",
            space_id=root_dir,
            tailnet_id=root_dir,
            ports=ports,
            now_ms=NOW_MS,
            logger=lambda lvl, area, ev, **fields: logs.append((lvl, area, ev, fields)),
        )
        assert summary["approved"] == 3
        assert summary["deferred"] == 4
        assert summary["skipped"] == 2
        assert len(issuer_port.calls) == 3
        assert issuer_port.calls[0]["sub"] == CAROL_SUB
        assert issuer_port.calls[0]["preferredUsername"] == CAROL_USER
        assert issuer_port.calls[1]["mailboxId"] == "mbx-1"
        assert issuer_port.calls[1]["sub"] == BOB_SUB
        assert issuer_port.calls[1]["preferredUsername"] == BOB_USER
        assert issuer_port.calls[1]["devicePublicKey"] == BOB_PUB
        assert issuer_port.calls[2]["sub"] == DAVE_SUB
        assert issuer_port.calls[2]["preferredUsername"] == DAVE_USER
        rec = read_request_record(app.mobe_home, root_dir, "mbx-1", "req-offline-18h")
        assert rec is not None and rec["sub"] == BOB_SUB and rec["preferredUsername"] == BOB_USER
        assert all(m.user != f"user:{BOB_USER}" for m in fs.members(root_dir))
        assert all(m.user != f"user:{BOB_USER}" for m in fs.members(root_acl))

        by_req = {row["requestId"]: row for row in mailbox_port.replies}
        assert "req-jwks-down" not in by_req
        assert "req-proof-exp-exc" not in by_req
        assert "req-sig-exp" not in by_req
        assert "req-skew" not in by_req
        assert "req-item-exp" not in by_req
        assert "req-completed-skip" not in by_req
        assert by_req["req-bad-iss"]["decision"] == "refuse"
        assert by_req["req-bad-mbx"]["decision"] == "refuse"
        assert by_req["req-bad-sig"]["decision"] == "refuse"
        assert by_req["req-missing-sub"]["errorCode"] == "invalid_request"
        assert by_req["req-missing-user"]["errorCode"] == "invalid_request"
        assert by_req["req-bad-nonce"]["errorCode"] == "invalid_request"
        assert by_req["req-unrecorded-seat"]["decision"] == "approve"
        assert by_req["req-conflict-sub"]["errorCode"] == "member_conflict"
        assert by_req["req-offline-18h"]["decision"] == "approve"
        assert by_req["req-offline-18h"]["replyCiphertext"].startswith("sealed-")
        assert by_req["req-nanoid-sub"]["decision"] == "approve"

        mailbox_port.pending = [
            _item("req-sub-noparent", mailbox_id="mbx-sub"),
            _item("req-sub-parent-ok", mailbox_id="mbx-sub"),
        ]
        mailbox_port.replies.clear()
        issuer_port.calls.clear()
        process_org_mailbox_once(
            home=app.mobe_home,
            fs=fs,
            org="group-req-sub",
            space_id=sub_dir,
            tailnet_id=root_dir,
            ports=ports,
            now_ms=NOW_MS,
        )
        sub_replies = {row["requestId"]: row for row in mailbox_port.replies}
        assert sub_replies["req-sub-noparent"]["decision"] == "refuse"
        assert sub_replies["req-sub-noparent"]["errorCode"] == "org_action_not_authorized"
        assert sub_replies["req-sub-parent-ok"]["decision"] == "approve"
        assert issuer_port.calls == [
            {
                "operationId": issuer_port.calls[0]["operationId"],
                "org": "group-req-sub",
                "spaceId": sub_dir,
                "tailnetId": root_dir,
                "mailboxId": "mbx-sub",
                "sub": CAROL_SUB,
                "preferredUsername": CAROL_USER,
                "devicePublicKey": CAROL_PUB,
                "requestId": "req-sub-parent-ok",
            }
        ]

        no_precheck_port = _FakeMailboxPort()
        no_precheck_issuer = _FakeIssuer()
        no_precheck_port.pending = [_item("req-no-precheck", mailbox_id="mbx-nopre")]
        nopre_dir, _ = _create_org(app, "group-nopre", mailbox_id="mbx-nopre")
        no_precheck_ports = RequestMailboxPorts(
            mailbox=no_precheck_port,
            verifier=_FakeVerifier(
                {"req-no-precheck": _verified("req-no-precheck", mailbox_id="mbx-nopre")}
            ),
            issuer=no_precheck_issuer,
            precheck=None,
            deployed_issuer=lambda: ISSUER,
        )
        nopre_summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=fs,
            org="group-nopre",
            space_id=nopre_dir,
            tailnet_id=nopre_dir,
            ports=no_precheck_ports,
            now_ms=NOW_MS,
        )
        assert nopre_summary == {"approved": 0, "rejected": 0, "deferred": 1, "skipped": 0}
        assert no_precheck_issuer.calls == []
        assert no_precheck_port.replies == []

        assert retire_owner_org_cell(app, org="group-req", space_id=root_dir) is True
        assert (
            precheck_org_member_admission(
                app, tailnet_id=root_dir, space_id=root_dir, owner=DAVE_USER, verified_sub=DAVE_SUB
            )
            == "AUTHORITY_UNREACHABLE"
        )
        serialized_logs = json.dumps(logs)
        assert "signed-jws-secret-token" not in serialized_logs
        assert "sealed-" not in serialized_logs
        assert BOB_PUB not in serialized_logs
    finally:
        _close_org_app(app)


def test_idempotency_expiry_reapply_24h_quota_close_race_and_account_generation(tmp_path: Path) -> None:
    app = _make_org_app(tmp_path)
    try:
        fs = app._orgfs_runtime.facade
        dir_id, _ = _create_org(app, "group-idem")
        mailbox_port = _FakeMailboxPort()
        issuer_port = _FakeIssuer(grant_ttl_ms=HOUR_MS)
        verifier = _FakeVerifier(
            {
                "req-1": _verified("req-1", sub=BOB_SUB, preferred_username=BOB_USER, device_public_key=BOB_PUB),
                "req-1-new": _verified(
                    "req-1-new", sub=BOB_SUB, preferred_username=BOB_USER, device_public_key=BOB_PUB
                ),
                "req-2": _verified(
                    "req-2",
                    sub=CAROL_SUB,
                    preferred_username=CAROL_USER,
                    device_public_key=CAROL_PUB,
                    iat_ms=NOW_MS - 1_000,
                    exp_ms=NOW_MS + 240_000,
                ),
                "req-3": _verified(
                    "req-3",
                    sub=DAVE_SUB,
                    preferred_username=DAVE_USER,
                    device_public_key=DAVE_PUB,
                    iat_ms=NOW_MS - 1_000,
                    exp_ms=NOW_MS + 240_000,
                ),
                "req-4": _verified(
                    "req-4",
                    sub=ERIN_SUB,
                    preferred_username=ERIN_USER,
                    device_public_key=ERIN_PUB,
                    iat_ms=NOW_MS - 1_000,
                    exp_ms=NOW_MS + 240_000,
                ),
            }
        )
        ports = RequestMailboxPorts(
            mailbox=mailbox_port,
            verifier=verifier,
            issuer=issuer_port,
            precheck=_AppPrecheck(app),
            deployed_issuer=lambda: ISSUER,
            max_approvals_per_24h=2,
        )

        issuer_port.fail_once = True
        mailbox_port.pending = [_item("req-1")]
        process_org_mailbox_once(
            home=app.mobe_home, fs=fs, org="group-idem", space_id=dir_id, tailnet_id=dir_id,
            ports=ports, now_ms=NOW_MS,
        )
        assert len(issuer_port.calls) == 1
        first_op_id = issuer_port.calls[0]["operationId"]
        assert mailbox_port.replies == []

        mailbox_port.fail_reply_once = True
        process_org_mailbox_once(
            home=app.mobe_home, fs=fs, org="group-idem", space_id=dir_id, tailnet_id=dir_id,
            ports=ports, now_ms=NOW_MS + 1_000,
        )
        assert len(issuer_port.calls) == 2
        assert issuer_port.calls[1]["operationId"] == first_op_id
        assert mailbox_port.replies == []

        class _CredMailboxError(Exception):
            def __init__(
                self, *, code: str, status_code: int, remote_error: str | None, remote_status: str | None = None
            ) -> None:
                super().__init__(code)
                self.code, self.status_code = code, status_code
                self.remote_error, self.remote_status = remote_error, remote_status

        for non_terminal in (
            _CredMailboxError(code="MAILBOX_CONFLICT", status_code=409, remote_error=None),
            _CredMailboxError(code="MAILBOX_CLOSED", status_code=410, remote_error=None),
        ):
            mailbox_port.terminal_reply_error = non_terminal
            non_term_pass = process_org_mailbox_once(
                home=app.mobe_home, fs=fs, org="group-idem", space_id=dir_id, tailnet_id=dir_id,
                ports=ports, now_ms=NOW_MS + 1_500,
            )
            assert non_term_pass["deferred"] == 1
            assert len(issuer_port.calls) == 2
            still_issued = read_request_record(app.mobe_home, dir_id, "mbx-1", "req-1")
            assert still_issued is not None and still_issued["state"] == "issued"

        process_org_mailbox_once(
            home=app.mobe_home, fs=fs, org="group-idem", space_id=dir_id, tailnet_id=dir_id,
            ports=ports, now_ms=NOW_MS + 2_000,
        )
        assert len(issuer_port.calls) == 2
        first_cipher = mailbox_port.replies[0]["replyCiphertext"]

        mailbox_port.pending = [_item("req-1"), _item("req-1-new"), _item("req-2")]
        process_org_mailbox_once(
            home=app.mobe_home, fs=fs, org="group-idem", space_id=dir_id, tailnet_id=dir_id,
            ports=ports, now_ms=NOW_MS + 3_000,
        )
        assert len(issuer_port.calls) == 3
        by_req = {row["requestId"]: row for row in mailbox_port.replies}
        assert by_req["req-1-new"]["decision"] == "approve"
        assert by_req["req-1-new"]["replyCiphertext"] != first_cipher
        assert by_req["req-2"]["decision"] == "refuse"
        assert by_req["req-2"]["errorCode"] == "rate_limited"

        for req_id, exc, expected_code in (
            ("req-3", _CredMailboxError(code="MAILBOX_CONFLICT", status_code=409, remote_error="request_not_pending", remote_status="completed"), "request_not_pending"),
            ("req-4", _CredMailboxError(code="MAILBOX_CLOSED", status_code=410, remote_error="request_expired"), "request_expired"),
        ):
            mailbox_port.terminal_reply_error = exc
            mailbox_port.pending = [_item(req_id)]
            process_org_mailbox_once(
                home=app.mobe_home, fs=fs, org="group-idem", space_id=dir_id, tailnet_id=dir_id,
                ports=ports, now_ms=NOW_MS + 4_000,
            )
            settled_rec = read_request_record(app.mobe_home, dir_id, "mbx-1", req_id)
            assert settled_rec is not None and settled_rec["state"] == "replied"
            assert settled_rec["terminalCode"] == expected_code
            next_pass = process_org_mailbox_once(
                home=app.mobe_home, fs=fs, org="group-idem", space_id=dir_id, tailnet_id=dir_id,
                ports=ports, now_ms=NOW_MS + 5_000,
            )
            assert next_pass["skipped"] == 1

        assert _terminal_reply_code(_CredMailboxError(code="MAILBOX_CLOSED", status_code=410, remote_error="mailbox_closed")) == "mailbox_closed"
        assert _terminal_reply_code(MailboxReplyTerminal("request_not_pending", status="completed")) == "request_not_pending"

        dir2, _ = _create_org(app, "group-race", mailbox_id="mbx-race")
        entered_issue = threading.Event()
        release_issue = threading.Event()
        race_port = _FakeMailboxPort()
        race_port.by_org_id[dir2] = MailboxCreated(mailbox_id="mbx-race", issuer=ISSUER)
        race_issuer = _FakeIssuer()

        def hold_issue() -> None:
            entered_issue.set()
            release_issue.wait(timeout=5.0)

        race_issuer.on_issue_enter = hold_issue
        race_verifier = _FakeVerifier(
            {
                "req-race": _verified(
                    "req-race",
                    mailbox_id="mbx-race",
                    sub=DAVE_SUB,
                    preferred_username=DAVE_USER,
                    device_public_key=DAVE_PUB,
                )
            }
        )
        race_ports = RequestMailboxPorts(
            mailbox=race_port,
            verifier=race_verifier,
            issuer=race_issuer,
            precheck=_AppPrecheck(app),
            deployed_issuer=lambda: ISSUER,
        )
        race_port.pending = [_item("req-race", mailbox_id="mbx-race")]

        poll_result: dict[str, Any] = {}

        def run_poll() -> None:
            poll_result["counts"] = process_org_mailbox_once(
                home=app.mobe_home, fs=fs, org="group-race", space_id=dir2, tailnet_id=dir2,
                ports=race_ports, now_ms=NOW_MS,
            )

        poll_thread = threading.Thread(target=run_poll, daemon=True)
        poll_thread.start()
        assert entered_issue.wait(timeout=3.0)

        stub_svc = SimpleNamespace(
            _fs=fs,
            _home=app.mobe_home,
            _owner=ALICE_OWNER,
            _request_mailbox_ports=race_ports,
            _deployed_issuer=lambda: ISSUER,
            _on_request_policy_changed=None,
            _org_cell_bound=None,
            _require_allows=lambda **_k: None,
            _require_space=lambda _org: SimpleNamespace(space_id=dir2),
            _require_acl_space=lambda _org: SimpleNamespace(space_id="acl"),
            _org_state=lambda _org: "active",
        )
        plan = prepare_request_policy_set(stub_svc, "group-race", False)
        execute_mailbox_close(stub_svc, plan)
        release_issue.set()
        poll_thread.join(timeout=3.0)
        assert race_port.closed_mailboxes == ["mbx-race"]
        assert race_port.replies == []

        gen = {"value": (ALICE_OWNER, ALICE_UID, ISSUER, 1)}
        polled = threading.Event()
        poll_count = {"n": 0}

        def poll_one(space_id: str) -> None:
            poll_count["n"] += 1
            polled.set()

        worker = OrgRequestMailboxWorker(
            poll_org=poll_one,
            poll_interval_seconds=0.02,
            account_generation=lambda: gen["value"],
        )
        worker.resume_org(dir_id)
        worker.start()
        try:
            assert polled.wait(2.0)
            gen["value"] = (ALICE_OWNER, ALICE_UID, ISSUER, 2)
            deadline = time.monotonic() + 2.0
            while worker.is_running() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert worker.cancelled_by_generation is True
            assert worker.is_running() is False
        finally:
            worker.stop(timeout=2.0)

        app_gen = {"value": (ALICE_OWNER, ALICE_UID, ISSUER, 1)}
        gen_mailbox = _FakeMailboxPort()
        gen_polls = {"n": 0}
        gen_polled_after_relogin = threading.Event()
        orig_list = gen_mailbox.list_requests

        def tracked_list(mailbox_id: str, **kwargs: Any) -> MailboxRequestPage:
            gen_polls["n"] += 1
            if app_gen["value"][3] == 2:
                gen_polled_after_relogin.set()
            return orig_list(mailbox_id, **kwargs)

        gen_mailbox.list_requests = tracked_list  # type: ignore[method-assign]
        app._request_mailbox_ports = RequestMailboxPorts(
            mailbox=gen_mailbox,
            verifier=verifier,
            issuer=issuer_port,
            precheck=_AppPrecheck(app),
            deployed_issuer=lambda: ISSUER,
            account_generation=lambda: app_gen["value"],
        )
        app.network_isolated = True
        assert start_org_request_mailbox_worker_for_app(app, poll_interval_seconds=0.02) is None
        notify_org_request_policy_changed_for_app(app, "group-idem", dir_id, True)
        assert getattr(app, "_org_request_mailbox_worker", None) is None
        _poll_space_for_app(app, dir_id)
        assert gen_polls["n"] == 0

        app.network_isolated = False
        for bad_supervisor in (
            None,
            SimpleNamespace(),
            SimpleNamespace(membership_request=lambda op, params, timeout=None: {"tailnets": []}),
            SimpleNamespace(membership_request=lambda op, params, timeout=None: {"tailnets": [{"tailnetId": dir_id, "closed": True, "role": "authority", "authorityDeviceId": app.node_id}]}),
            SimpleNamespace(membership_request=lambda op, params, timeout=None: {"tailnets": [{"tailnetId": dir_id, "closed": False, "role": "member", "authorityDeviceId": app.node_id}]}),
            SimpleNamespace(membership_request=lambda op, params, timeout=None: {"tailnets": [{"tailnetId": dir_id, "closed": False, "role": "authority", "authorityDeviceId": "node-other"}]}),
        ):
            app._forwarding_supervisor = bad_supervisor
            _poll_space_for_app(app, dir_id)
            assert gen_polls["n"] == 0

        member_rt = SimpleNamespace(facade=LocalOrgFs(author="user:member-other", actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry)))
        member_dir = member_rt.facade.create_space("group-replicated")
        member_rt.facade.mkdir(member_dir.space_id, "directory")
        member_rt.facade.write_text(
            member_dir.space_id,
            ORG_META_DOC,
            json.dumps(
                {
                    "state": "active",
                    "acceptRequests": True,
                    "requestMailbox": {"issuer": ISSUER, "mailboxId": "mbx-rep"},
                }
            ),
        )
        member_app = SimpleNamespace(
            mobe_home=tmp_path / "member-home",
            owner="member-other",
            user_id="uid-member",
            node_id="node-member",
            user_issuer=ISSUER,
            network_isolated=False,
            _orgfs_runtime=member_rt,
            _request_mailbox_ports=app._request_mailbox_ports,
        )
        _poll_space_for_app(member_app, member_dir.space_id)
        assert gen_polls["n"] == 0

        app._forwarding_supervisor = SimpleNamespace(
            membership_request=lambda op, params, timeout=None: {
                "tailnets": [{"tailnetId": dir_id, "closed": False, "role": "authority", "authorityDeviceId": app.node_id}]
            }
        )
        started = start_org_request_mailbox_worker_for_app(app, poll_interval_seconds=0.02)
        assert started is not None and started.is_running() is True
        try:
            deadline = time.monotonic() + 2.0
            while gen_polls["n"] == 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert gen_polls["n"] >= 1
            app_gen["value"] = (ALICE_OWNER, ALICE_UID, ISSUER, 2)
            assert gen_polled_after_relogin.wait(4.0)
            assert started.cancelled_by_generation is True
            assert started.generation_recoveries >= 1
            assert started.is_running() is True

            app_gen["value"] = ("other-owner", "uid-other", ISSUER, 3)
            deadline = time.monotonic() + 2.0
            while started.is_running() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert started.is_running() is False

            app_gen["value"] = (ALICE_OWNER, ALICE_UID, ISSUER, 4)
            notify_org_request_policy_changed_for_app(app, "group-idem", dir_id, True)
            restarted = app._org_request_mailbox_worker
            assert restarted is not None and restarted is not started and restarted.is_running() is True
        finally:
            stop_org_request_mailbox_worker_for_app(app, timeout=2.0)
        assert getattr(app, "_org_request_mailbox_worker", None) is None
        notify_org_request_policy_changed_for_app(app, "group-idem", dir_id, True)
        assert getattr(app, "_org_request_mailbox_worker", None) is None

        cancel_dir, _ = _create_org(app, "group-cancel", mailbox_id="mbx-cancel")
        cancel_ev = threading.Event()
        cancel_mailbox = _FakeMailboxPort()
        cancel_issuer = _FakeIssuer()
        verified_ids: list[str] = []

        class _CancelDuringFirstVerifier:
            def verify_request(
                self, item: MailboxRequestItem, *, expected_issuer: str, expected_mailbox_id: str, now_ms: int
            ) -> VerifiedMailboxRequest:
                verified_ids.append(item.request_id)
                cancel_ev.set()
                return _verified(
                    item.request_id,
                    mailbox_id=expected_mailbox_id,
                    sub=BOB_SUB,
                    preferred_username=BOB_USER,
                    device_public_key=BOB_PUB,
                )

        cancel_mailbox.pending = [
            _item("req-q1", mailbox_id="mbx-cancel"),
            _item("req-q2", mailbox_id="mbx-cancel"),
        ]
        cancel_ports = RequestMailboxPorts(
            mailbox=cancel_mailbox,
            verifier=_CancelDuringFirstVerifier(),
            issuer=cancel_issuer,
            precheck=_AppPrecheck(app),
            deployed_issuer=lambda: ISSUER,
        )
        cancel_res = process_org_mailbox_once(
            home=app.mobe_home,
            fs=fs,
            org="group-cancel",
            space_id=cancel_dir,
            tailnet_id=cancel_dir,
            ports=cancel_ports,
            now_ms=NOW_MS,
            cancel_event=cancel_ev,
        )
        assert verified_ids == ["req-q1"]
        assert cancel_issuer.calls == []
        assert cancel_mailbox.replies == []
        assert cancel_res["approved"] == 0

        logout_gen: dict[str, Any] = {"value": (ALICE_OWNER, ALICE_UID, ISSUER, 5)}
        logout_verified: list[str] = []
        logout_mailbox = _FakeMailboxPort()
        logout_issuer = _FakeIssuer()

        class _LogoutDuringFirstVerifier:
            def verify_request(
                self, item: MailboxRequestItem, *, expected_issuer: str, expected_mailbox_id: str, now_ms: int
            ) -> VerifiedMailboxRequest:
                logout_verified.append(item.request_id)
                logout_gen["value"] = (ALICE_OWNER, ALICE_UID, ISSUER, None)
                return _verified(
                    item.request_id,
                    mailbox_id=expected_mailbox_id,
                    sub=CAROL_SUB,
                    preferred_username=CAROL_USER,
                    device_public_key=CAROL_PUB,
                )

        logout_mailbox.pending = [
            _item("req-l1", mailbox_id="mbx-cancel"),
            _item("req-l2", mailbox_id="mbx-cancel"),
        ]
        logout_ports = RequestMailboxPorts(
            mailbox=logout_mailbox,
            verifier=_LogoutDuringFirstVerifier(),
            issuer=logout_issuer,
            precheck=_AppPrecheck(app),
            deployed_issuer=lambda: ISSUER,
            account_generation=lambda: logout_gen["value"],
        )
        logout_res = process_org_mailbox_once(
            home=app.mobe_home,
            fs=fs,
            org="group-cancel",
            space_id=cancel_dir,
            tailnet_id=cancel_dir,
            ports=logout_ports,
            now_ms=NOW_MS,
        )
        assert logout_verified == ["req-l1"]
        assert logout_issuer.calls == []
        assert logout_mailbox.replies == []
        assert logout_res["approved"] == 0
    finally:
        _close_org_app(app)
