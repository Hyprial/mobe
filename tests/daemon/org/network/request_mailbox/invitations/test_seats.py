"""A fresh invitation grants a device only after checking the original member and ACL."""

from dataclasses import replace
import json
import time

import pytest

from mobe.core.domain.cells.kinds.org.network.request import OrgAddressV2, process_org_mailbox_once
from mobe.core.domain.cells.kinds.org.network.request.invitations import AccountInvitation, register_invitation
from mobe.core.domain.cells.kinds.org.network.request.store import mailbox_space_lock
from mobe.identity import ORG_META_DOC
from tests.daemon.org.request_binding.test_worker_same_account import (
    ALICE_OWNER, ALICE_UID, CAROL_UID, _close_app, _prepare,
)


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
