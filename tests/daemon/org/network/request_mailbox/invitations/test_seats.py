"""A fresh invitation grants a device only after checking the original member and ACL."""

from dataclasses import replace
import json
import time

import pytest

from mobe.core.domain.cells.kinds.org.network.request import OrgAddressV2, process_org_mailbox_once
from mobe.core.domain.cells.kinds.org.network.request.invitations import AccountInvitation, invitation_box, register_invitation
from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock
from mobe.core.domain.cells.kinds.org.network.directory import LEAVES_DIR
from mobe.identity import ORG_META_DOC
from tests.daemon.org.request_binding.test_worker_same_account import (
    ALICE_OWNER, ALICE_UID, CAROL_UID, _close_app, _prepare,
)


@pytest.mark.parametrize(
    ("removal", "invite_case"),
    [(action, case) for action in ("device", "account", "seat-only", "pending-leave", "leave", "child", "child-leave")
     for case in ("existing", "replacement", "other-account")]
    + [("sibling", "existing"), ("retry", "existing"), ("retry", "replacement"), ("retry-empty", "replacement"),
       ("after-reserve", "existing"), ("after-issuance", "existing")],
)
def test_verified_invitation_after_removal(tmp_path, monkeypatch, removal, invite_case):
    from mobe.core.domain.cells.kinds.org.network.ipc import _request_service
    from tests.support.tailnet_membership import member

    scope = "child" if removal.startswith("child") else "root"
    state = _prepare(tmp_path, org_stem="group-invites", member_case="member", scope=scope)
    app, sid, mailbox, ports = state["app"], state["directory"], state["mailbox"], state["ports"]
    try:
        fs = app._orgfs_runtime.facade
        raw = fs.read_text(sid, ORG_META_DOC)
        meta = json.loads(raw[0] if isinstance(raw, tuple) else raw)
        meta.pop("requestMailbox")
        meta.update(acceptRequests=False)
        fs.write_text(sid, ORG_META_DOC, json.dumps(meta))
        sidecar = app._forwarding_supervisor
        root, org = state["tailnet_id"], state["org"]
        table = sidecar.tailnets[root]
        address = OrgAddressV2(sid, app.user_issuer, "private-verified", sidecar.local["serverPublic"])
        now = int(time.time() * 1000)
        service = _request_service(app)

        def register():
            ticket = AccountInvitation.create(address, now + 180_000)
            with mailbox_space_lock(app.mobe_home, sid):
                register_invitation(app.mobe_home, ticket, tailnet_id=root, now_ms=now)
            return ticket

        def confirm(preview):
            return service.remove(org, "user:bob", confirmed=True,
                                  operation_id=preview["operationId"], device_ids=preview["deviceIds"])

        def remove(devices=None):
            assert confirm(service.remove(org, "user:bob", device_ids=devices))["phase"] == "complete"

        invitation = None if removal == "retry-empty" else register()
        if removal == "sibling":
            table["members"]["bob-dev-2"] = member("bob", "bob-dev-2")
        if removal in {"seat-only", "pending-leave", "leave", "after-issuance"}:
            table["revision"] += 1
            table["members"]["bob-dev-1"].update(
                state="tombstone", revision=table["revision"], address="", clientPublicByServer={},
            )
        if removal in {"pending-leave", "leave", "child-leave"}:
            service._store._ensure_directory(sid, LEAVES_DIR)
            added_at = next(row.added_at for row in fs.members(sid) if row.user == "user:bob")
            with monkeypatch.context() as patch:
                patch.setattr(fs, "author", "user:bob")
                service._store.put_leave_request(
                    org, "bob", dict(org=org, user="bob", requestedAt="t1", memberAddedAt=added_at),
                )
        if removal in {"leave", "child-leave"}:
            assert len(service.process_leave_requests(org)["processed"]) == 1
        elif removal.startswith("retry"):
            def interrupted(*args):
                raise InterruptedError("stop after recording invitation closure")

            preview = service.remove(org, "user:bob")
            with monkeypatch.context() as patch:
                patch.setattr(service, "_remove_orgfs_member", interrupted)
                with pytest.raises(InterruptedError):
                    confirm(preview)
            newer = register()
            assert confirm(preview)["phase"] == "complete"
            if invite_case == "replacement":
                invitation = newer
        elif removal not in {"after-issuance", "after-reserve"}:
            remove(["bob-dev-1"] if removal in {"device", "sibling"} else None)
        if invite_case == "replacement" and not removal.startswith("retry"):
            invitation = register()
        if scope == "child":
            assert table["members"]["bob-dev-1"]["state"] == "active"
            assert invitation_box(app.mobe_home, root) is None
        if removal in {"after-issuance", "after-reserve"}:
            rpc = sidecar.membership_request

            def withdraw_new_approval(op, params, *, timeout):
                if op == "invite-withdraw" and params["inviteId"] in table["invites"]:
                    return sidecar._invite_withdraw(params)
                return rpc(op, params, timeout=timeout)

            monkeypatch.setattr(sidecar, "membership_request", withdraw_new_approval)
        if removal == "after-reserve":
            issue = ports.issuer.issue_and_encrypt

            def remove_before_issuing(**kwargs):
                remove(["bob-dev-1"])
                return issue(**kwargs)

            monkeypatch.setattr(ports.issuer, "issue_and_encrypt", remove_before_issuing)
        assert invitation is not None
        signed = ports.verifier.verified
        if invite_case == "other-account":
            sub, username = (ALICE_UID, ALICE_OWNER) if scope == "child" else (CAROL_UID, "carol")
            signed = replace(signed, sub=sub, preferred_username=username)
        nonce = invitation.nonce(signed.sub, signed.preferred_username, signed.device_public_key)
        mailbox.item = replace(
            mailbox.item, mailbox_id=address.mailbox_id, nonce=nonce, uid=signed.sub, expires_at_ms=now + 240_000,
        )
        ports.verifier.verified = replace(
            signed, mailbox_id=address.mailbox_id, nonce=nonce, iat_ms=now - 1_000, exp_ms=now + 240_000,
        )
        counts = process_org_mailbox_once(
            home=app.mobe_home, fs=fs, org=org, space_id=sid, tailnet_id=root,
            ports=ports, now_ms=now, account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        if invite_case == "existing" and removal not in {"sibling", "after-issuance"}:
            assert not state["sealed"]
            assert counts["rejected"] == 1
            assert mailbox.replies[-1]["errorCode"] == "invite_withdrawn"
        else:
            assert counts["approved"] == 1
            assert len(state["sealed"]) == 1
        if removal == "after-issuance":
            remove()
            assert all(row["state"] == "tombstone" for row in table["members"].values() if row["owner"] == "bob")
            assert not any(row.user == "user:bob" for row in fs.members(sid))
        if removal in {"after-reserve", "after-issuance"}:
            [approval] = table["invites"].values()
            assert approval["withdrawn"] is True
    finally:
        _close_app(app)


@pytest.mark.parametrize("case", ["owner", "member", "different-subject", "device-mismatch"])
@pytest.mark.parametrize("scope", ["root", "child"])
def test_verified_invite_for_existing_member_with_public_requests_closed(tmp_path, scope, case):
    member_case = "owner" if case == "owner" else "member"
    state = _prepare(tmp_path, org_stem="group-invites", member_case=member_case, scope=scope)
    app, sid, mailbox, ports = state["app"], state["directory"], state["mailbox"], state["ports"]
    try:
        fs = app._orgfs_runtime.facade
        raw = fs.read_text(sid, ORG_META_DOC)
        meta = json.loads(raw[0] if isinstance(raw, tuple) else raw)
        meta.pop("requestMailbox")
        meta.update(acceptRequests=False)
        fs.write_text(sid, ORG_META_DOC, json.dumps(meta))
        pin = app._forwarding_supervisor.local["serverPublic"]
        address = OrgAddressV2(sid, app.user_issuer, "private-verified", pin)
        now = int(time.time() * 1000)
        invitation = AccountInvitation.create(address, now + 180_000)
        with mailbox_space_lock(app.mobe_home, sid):
            register_invitation(app.mobe_home, invitation, tailnet_id=state["tailnet_id"], now_ms=now)
        signed = ports.verifier.verified
        subject = CAROL_UID if case == "different-subject" else signed.sub
        proof_key = pin if case == "device-mismatch" else signed.device_public_key
        nonce = invitation.nonce(subject, signed.preferred_username, proof_key)
        mailbox.item = replace(
            mailbox.item, mailbox_id=address.mailbox_id, uid=subject, nonce=nonce,
            created_at_ms=now - 1_000, expires_at_ms=now + 240_000,
        )
        ports.verifier.verified = replace(
            signed, mailbox_id=address.mailbox_id, sub=subject, nonce=nonce,
            iat_ms=now - 1_000, exp_ms=now + 240_000,
        )
        counts = process_org_mailbox_once(
            home=app.mobe_home, fs=fs, org=state["org"], space_id=sid, tailnet_id=state["tailnet_id"],
            ports=ports, now_ms=now, account_generation=lambda: (ALICE_OWNER, ALICE_UID, app.user_issuer, 1),
        )
        if case in {"member", "owner"}:
            assert counts["approved"] == 1
            [grant] = state["invite_calls"]
            assert grant["existingMember"] is True
            assert grant["boundSubject"] == state["sub"]
            assert grant["boundClientPublic"] == state["peer"]
            assert grant["expiresAtMs"] == invitation.expires_at_ms
            assert len(state["sealed"]) == 1
        else:
            assert counts["rejected"] == 1 and not state["invite_calls"] and not state["sealed"]
            expected = "member_conflict" if case == "different-subject" else "invite_invalid"
            assert mailbox.replies[-1]["errorCode"] == expected
        assert [fs.read_space_members(k) for k in (state["root"], state["root_acl"], sid, state["acl"])] == state["before"]
    finally:
        _close_app(app)
