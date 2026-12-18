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
