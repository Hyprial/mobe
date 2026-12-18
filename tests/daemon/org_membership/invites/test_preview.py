"""Exercise the checked invitation wire and local preview binding."""
from __future__ import annotations

import pytest

from mobe.core.edge.services.forwarding import policy
from mobe.core.edge.services.forwarding.membership import wire
from mobe.core.edge.services.tailnet.lifecycle.service import _page


def test_preview_commands_have_separate_budgets():
    for op in ("invite-preview-v1", "invite-confirm-v1", "invite-project-v1", "invite-invalidate-v1"):
        assert op in wire.OPERATIONS
        assert op in policy.MEMBERSHIP_BUDGETS[op].legs


def test_decision_preserves_checked_binding():
    row = dict(tailnetId="root", spaceId="root", generation="issue", inviteId="one",
               state="redeemed", owner="member", deviceId="device", peer="peer",
               masterPublic="master", serverPublic="server", revision=1, active=True,
               confirmedV1=dict(revision=1, inviteDigest="a"*64, aclSpaceId="acl", expiresAtMs=12))
    assert _page({"decisions": [row], "next": ""}, "root", "") == ([row], "")
    for change in ({"active": 1}, {"revision": True}, {"confirmedV1": {}}, {"revision": 2}):
        with pytest.raises(ValueError):
            _page({"decisions": [{**row, **change}], "next": ""}, "root", "")

def test_pending_authority_projection_blocks_stale_consumption(tmp_path):
    from mobe.core.domain.cells.kinds.org.network.preview import invalidate, publish, read

    calls = []

    class Port:
        def project_invitation(self, params, *, invalidate):
            calls.append((params["expectedRevision"], invalidate))
            if len(calls) == 2:
                raise TimeoutError
            return {"revision": params["expectedRevision"] + 1, "active": not invalidate}

    port = Port()
    key = dict(tailnetId="root", spaceId="root", generation="issue", inviteId="one")
    publish(tmp_path, port, key, dict(name="Studio", inviteDigest="a"*64, aclSpaceId="acl"),
            authority=["device"], expires_at=123)
    assert read(tmp_path, "root")["issue"]["phase"] == "active"
    with pytest.raises(TimeoutError):
        invalidate(tmp_path, port, "root")
    assert read(tmp_path, "root")["issue"]["phase"] == "closing"
    invalidate(tmp_path, port, "root")
    assert calls == [(0, False), (1, True), (1, True)]
    assert read(tmp_path, "root")["issue"]["phase"] == "closed"

@pytest.mark.parametrize("expiry_at", [1, 2])
def test_recheck_each_membership_write(monkeypatch, tmp_path, expiry_at):
    from mobe.core.app.application.netendpoints import org_admission as admission

    calls = []
    checks = []

    def guard():
        checks.append(1)
        return len(checks) < expiry_at

    def apply(fs, space_id, principal, mode, *, expected, added_at):
        calls.append(space_id)

    monkeypatch.setattr(admission, "_cas_invite", apply)
    with pytest.raises(admission._AdmitFailure, match="INVITE_BINDING_CHANGED"):
        admission._apply_redemption_writes(
            object(), tmp_path / "pending", {"version": 2, "state": "pending"},
            principal="member", guard=guard,
            targets=tuple((space, "rw", "owner", None, False, None, "then") for space in ("root", "acl")),
        )
    assert calls == ["root"][:expiry_at-1]
    assert len(checks) == expiry_at
