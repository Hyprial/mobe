"""Full worker proof and admission flow for an existing seat's second device."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.application.netendpoints.reconciliation import reconcile_invitations
from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.domain.cells.kinds.org.network.request import (
    MailboxReplyReceipt,
    MailboxRequestItem,
    MailboxRequestPage,
    VerifiedMailboxRequest,
    deterministic_operation_id,
    process_org_mailbox_once,
    read_issuance_state,
    write_private_mailbox,
)
from mobe.identity import ORG_META_DOC
from tests.daemon.org.cell_actor.member_admit.test_member_admit_callback import (
    BOB_UID,
    CAROL_UID,
    _close_app,
    _create_bound_org,
    _make_app,
)
from tests.daemon.org.cell_actor.member_admit.test_same_account_second_device import (
    _decision,
    _record_issuance,
    _wire_sidecar,
)
from tests.daemon.org.cell_actor.test_org_cell_actor import ALICE_OWNER, ALICE_UID
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

NOW_MS = 1_791_028_800_000
MAILBOX_ID = "mbx-s1-worker"
NONCE = "6C4x3t3oY0VprR2oFc1nAg"


class _Mailbox:
    def __init__(self, item: MailboxRequestItem) -> None:
        self.item = item
        self.replies: list[dict[str, Any]] = []

    def list_requests(self, mailbox_id: str, **_: Any) -> MailboxRequestPage:
        return MailboxRequestPage(items=(self.item,), next_cursor=None)

    def reply_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        decision: str,
        reply_ciphertext: str | None = None,
        error_code: str | None = None,
        **_: Any,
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
        return MailboxReplyReceipt(mailbox_id, request_id, "replied")


class _Verifier:
    def __init__(self, verified: VerifiedMailboxRequest) -> None:
        self.verified = verified

    def verify_request(self, item: MailboxRequestItem, **_: Any) -> VerifiedMailboxRequest:
        assert item.request_id == self.verified.request_id
        return self.verified


def _verified(
    *,
    request_id: str,
    sub: str,
    preferred_username: str,
    device_public_key: str,
) -> VerifiedMailboxRequest:
    return VerifiedMailboxRequest(
        request_id=request_id,
        mailbox_id=MAILBOX_ID,
        issuer="https://login.example.com",
        sub=sub,
        preferred_username=preferred_username,
        device_public_key=device_public_key,
        iat_ms=NOW_MS - 1_000,
        exp_ms=NOW_MS + 240_000,
        nonce=NONCE,
    )


def _enable_requests(app: Any, org: str, directory: str) -> None:
    fs = app._orgfs_runtime.facade
    raw = fs.read_text(directory, ORG_META_DOC)
    meta = json.loads(raw[0] if isinstance(raw, tuple) else raw)
    meta.update(
        acceptRequests=True,
        requestMailbox={"issuer": app.user_issuer, "mailboxId": MAILBOX_ID},
    )
    fs.write_text(directory, ORG_META_DOC, json.dumps(meta, sort_keys=True))
    write_private_mailbox(
        app.mobe_home,
        org=org,
        space_id=directory,
        issuer=app.user_issuer,
        mailbox_id=MAILBOX_ID,
        state="active",
        now_ms=NOW_MS,
    )


def _prepare(
    tmp_path: Path,
    *,
    org_stem: str,
    member_case: str,
    scope: str,
) -> dict[str, Any]:
    app = _make_app(tmp_path)
    root_org = f"{org_stem}-{member_case}"
    root, root_acl = _create_bound_org(app, root_org)
    org, directory, acl = root_org, root, root_acl
    if scope == "child":
        org = root_org + "-child"
        directory, acl = _create_bound_org(
            app,
            org,
            parent=root_org,
            parent_space_id=root,
            tailnet_id=root,
        )
    _enable_requests(app, org, directory)
    fs = app._orgfs_runtime.facade
    sidecar = FakeMembershipSidecar(owner=ALICE_OWNER, device_id=app.node_id, now_ms=None)
    sidecar.optional_fields = {
        **sidecar.optional_fields,
        "invite-create": {"boundOwner", "boundSubject", "boundClientPublic", "existingMember"},
    }
    sub = {"owner": ALICE_UID, "member": BOB_UID, "new": CAROL_UID}[member_case]
    preferred_username = {"owner": ALICE_OWNER, "member": "bob", "new": "carol"}[member_case]
    first_peer = key(f"{member_case}-first-peer")
    second_peer = key(f"{member_case}-second-peer")
    members = [sidecar.local]
    if member_case == "member":
        first = member("bob", "bob-dev-1")
        first["clientPublicByServer"][sidecar.local["serverPublic"]] = first_peer
        members.append(first)
    sidecar.seed(root, members=members)
    app.network_isolated = False
    app._forwarding_supervisor = sidecar
    if member_case == "member":
        for target, target_acl, invite_id, generation in (
            (root, root_acl, "inv-s1-bob1-root", "gen-s1-bob1-root"),
            (directory, acl, "inv-s1-bob1-target", "gen-s1-bob1-target"),
        ):
            _record_issuance(
                app,
                root=root,
                space_id=target,
                invite_id=invite_id,
                generation=generation,
                sub=BOB_UID,
                owner="bob",
                peer=first_peer,
            )
        decisions = [
            _decision(
                root=root,
                space_id=root,
                invite_id="inv-s1-bob1-root",
                generation="gen-s1-bob1-root",
                owner="bob",
                device=members[-1],
                peer=first_peer,
                bound_subject=BOB_UID,
            ),
            _decision(
                root=root,
                space_id=directory,
                invite_id="inv-s1-bob1-target",
                generation="gen-s1-bob1-target",
                owner="bob",
                device=members[-1],
                peer=first_peer,
                bound_subject=BOB_UID,
            ),
        ]
        if scope == "root":
            decisions.pop()
        _wire_sidecar(app, sidecar, decisions, [])
        reconcile_invitations(app)
    request_id = f"req-s1-{member_case}-{scope}"
    verified = _verified(
        request_id=request_id,
        sub=sub,
        preferred_username=preferred_username,
        device_public_key=second_peer,
    )
    item = MailboxRequestItem(
        mailbox_id=MAILBOX_ID,
        request_id=request_id,
        status="pending",
        request_jwt="synthetic-signed-proof",
        expires_at_ms=NOW_MS + 3_600_000,
        uid=sub,
        device_public_key=second_peer,
        nonce=NONCE,
    )
    mailbox = _Mailbox(item)
    admission = OrgRequestAdmission(app, lambda *_: mailbox, _Verifier(verified))
    app.org_request_admission = admission
    app._request_mailbox_ports = admission.authority_ports
    sealed: list[dict[str, Any]] = []
    app._sidecar_mailbox = SimpleNamespace(
        mailbox_seal=lambda **fields: sealed.append(fields) or {"ciphertext": "sealed-ciphertext"},
    )
    invite_calls: list[dict[str, Any]] = []

    def request(op: str, params: dict[str, Any], *, deadline: float | None) -> dict[str, Any]:
        if op == "invite-create":
            invite_calls.append(dict(params))
        return sidecar.membership_request(op, params, timeout=deadline)

    app._tailnet_service._rpc.request = request
    return {
        "app": app,
        "root": root,
        "root_acl": root_acl,
        "directory": directory,
        "acl": acl,
        "org": org,
        "tailnet_id": root,
        "sub": sub,
        "peer": second_peer,
        "mailbox": mailbox,
        "ports": admission.authority_ports,
        "invite_calls": invite_calls,
        "sealed": sealed,
        "before": [fs.read_space_members(sid) for sid in (root, root_acl, directory, acl)],
    }


@pytest.mark.parametrize("org_stem", ["group-personal-s1", "group-s1-group"])
@pytest.mark.parametrize("member_case", ["owner", "member"])
@pytest.mark.parametrize("scope", ["root", "child"])
def test_worker_auto_approves_verified_existing_seat_second_device(
    tmp_path: Path,
    org_stem: str,
    member_case: str,
    scope: str,
) -> None:
    state = _prepare(tmp_path, org_stem=org_stem, member_case=member_case, scope=scope)
    app = state["app"]
    try:
        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=state["ports"],
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        assert summary == {"approved": 1, "rejected": 0, "deferred": 0, "skipped": 0}
        assert len(state["invite_calls"]) == 1
        invite = state["invite_calls"][0]
        assert invite["existingMember"] is True
        assert invite["boundSubject"] == state["sub"]
        assert invite["boundClientPublic"] == state["peer"]
        assert len(state["sealed"]) == 1
        assert state["mailbox"].replies[-1]["decision"] == "approve"
        fs = app._orgfs_runtime.facade
        after = [
            fs.read_space_members(sid)
            for sid in (state["root"], state["root_acl"], state["directory"], state["acl"])
        ]
        assert after == state["before"]

        replay = process_org_mailbox_once(
            home=app.mobe_home,
            fs=fs,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=state["ports"],
            now_ms=NOW_MS + 1_000,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        assert replay["skipped"] == 1
        assert len(state["invite_calls"]) == 1
        assert len(state["sealed"]) == 1
    finally:
        _close_app(app)


@pytest.mark.parametrize("control", ["claimed-uid", "device-proof", "wrong-verified-seat"])
def test_worker_refuses_identity_and_device_substitution_before_issuance(
    tmp_path: Path, control: str
) -> None:
    state = _prepare(
        tmp_path,
        org_stem="group-s1-control",
        member_case="owner",
        scope="root",
    )
    app = state["app"]
    try:
        item = state["mailbox"].item
        expected_error = "invalid_request"
        if control == "claimed-uid":
            item = replace(item, uid="claimed-by-mailbox-row")
        elif control == "device-proof":
            item = replace(item, device_public_key=key("substituted-device-proof"))
        else:
            state["ports"].verifier.verified = replace(
                state["ports"].verifier.verified,
                sub=CAROL_UID,
            )
            item = replace(item, uid=CAROL_UID)
            expected_error = "member_conflict"
        state["mailbox"].item = item

        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=state["ports"],
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )

        assert summary == {"approved": 0, "rejected": 1, "deferred": 0, "skipped": 0}
        assert state["invite_calls"] == []
        assert state["sealed"] == []
        assert state["mailbox"].replies[-1]["decision"] == "refuse"
        assert state["mailbox"].replies[-1]["errorCode"] == expected_error
        fs = app._orgfs_runtime.facade
        after = [
            fs.read_space_members(sid)
            for sid in (state["root"], state["root_acl"], state["directory"], state["acl"])
        ]
        assert after == state["before"]
    finally:
        _close_app(app)


def test_worker_missing_seat_preserves_ordinary_cross_account_invite_behavior(
    tmp_path: Path,
) -> None:
    state = _prepare(
        tmp_path,
        org_stem="group-s1-new-account",
        member_case="new",
        scope="root",
    )
    app = state["app"]
    try:
        summary = process_org_mailbox_once(
            home=app.mobe_home,
            fs=app._orgfs_runtime.facade,
            org=state["org"],
            space_id=state["directory"],
            tailnet_id=state["tailnet_id"],
            ports=state["ports"],
            now_ms=NOW_MS,
            account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )

        assert summary == {"approved": 1, "rejected": 0, "deferred": 0, "skipped": 0}
        assert len(state["invite_calls"]) == 1
        invite = state["invite_calls"][0]
        assert invite.get("existingMember", False) is False
        assert invite["boundSubject"] == CAROL_UID
        assert invite["boundClientPublic"] == state["peer"]
        assert state["mailbox"].replies[-1]["decision"] == "approve"
        assert len(state["sealed"]) == 1
        request_id = "req-s1-new-root"
        operation_id = deterministic_operation_id(
            state["directory"], MAILBOX_ID, request_id
        )
        issuance = read_issuance_state(app.mobe_home, state["directory"], operation_id)
        assert issuance is not None and issuance["seatVersion"] is None
        fs = app._orgfs_runtime.facade
        after = [
            fs.read_space_members(sid)
            for sid in (state["root"], state["root_acl"], state["directory"], state["acl"])
        ]
        assert after == state["before"]
    finally:
        _close_app(app)
