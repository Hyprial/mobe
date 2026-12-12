"""The authority pulls committed decisions independently of the peer exchange."""

from __future__ import annotations

import pytest

from mobe.core.domain.cells.kinds.org.network.request.store import write_issuance_state
from tests.support.tailnet_membership import FakeMembershipSidecar, key, member

from .test_member_admit_callback import (
    ALICE_OWNER,
    BOB_UID,
    _active_modes,
    _close_app,
    _create_bound_org,
    _make_app,
    _row,
)


@pytest.fixture
def authority(tmp_path):
    app = _make_app(tmp_path)
    try:
        root, acl = _create_bound_org(app, "group-authority")
        sidecar = FakeMembershipSidecar(owner=ALICE_OWNER)
        app._forwarding_supervisor = sidecar
        bob = member("bob", "bob-dev")
        bob["clientPublicByServer"][sidecar.local["serverPublic"]] = key("peer")
        sidecar.seed(root, members=[sidecar.local, bob])
        decision = {
            "inviteId": "abc",
            "generation": "issue-1",
            "tailnetId": root,
            "spaceId": root,
            "state": "redeemed",
            "owner": "bob",
            "boundSubject": BOB_UID,
            "deviceId": "bob-dev",
            "peer": key("peer"),
            "masterPublic": bob["masterPublic"],
            "serverPublic": bob["serverPublic"],
        }
        write_issuance_state(
            app.mobe_home,
            {
                "spaceId": root,
                "tailnetId": root,
                "storedInviteId": "abc",
                "operationId": "issue-1",
                "sub": BOB_UID,
                "preferredUsername": "bob",
                "devicePublicKey": key("peer"),
                "inviteStored": True,
                "token": "fixture",
                "tokenDigest": "fixture",
                "expiresAtMs": 1,
            },
        )
        original = sidecar.membership_request

        def request(op, params, *, timeout=None):
            if op == "invite-decisions":
                return {"decisions": [dict(decision)], "next": ""}
            if op == "invite-withdraw":
                sidecar.calls.append((op, dict(params)))
                assert all(
                    decision[k] == params[k]
                    for k in ("tailnetId", "inviteId", "generation")
                )
                decision["state"] = "withdrawn"
                return {**decision, "withdrawn": True, "consumed": True}
            return original(op, params, timeout=timeout)

        sidecar.membership_request = request
        yield app, app._orgfs_runtime.facade, root, acl, decision
    finally:
        _close_app(app)


def reconcile(app):
    from mobe.core.app.application.netendpoints.reconciliation import (
        reconcile_invitations,
    )

    reconcile_invitations(app)


def test_replay_and_removed_members_are_not_recreated(authority):
    app, fs, root, acl, decision = authority
    reconcile(app)
    assert _active_modes(fs, root)["user:bob"] == "rw"
    assert _active_modes(fs, acl)["user:bob"] == "ro"
    assert f"user:{BOB_UID}" not in _active_modes(fs, root)
    before = _row(fs, root, "user:bob")
    reconcile(app)
    assert _row(fs, root, "user:bob") == before
    fs.remove_member(root, "user:bob")
    reconcile(app)
    assert "user:bob" not in _active_modes(fs, root)
    assert decision["state"] == "withdrawn"
    reconcile(app)
    assert "user:bob" not in _active_modes(fs, acl)
    assert (
        app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"]["state"]
        == "tombstone"
    )


@pytest.mark.parametrize(
    "field",
    [
        "peer",
        "masterPublic",
        "serverPublic",
        "deviceId",
        "owner",
        "tailnetId",
        "boundSubject",
        "generation",
    ],
)
def test_mismatched_roster_cannot_grant_access(authority, field):
    app, fs, root, acl, decision = authority
    decision[field] = key("other")
    reconcile(app)
    for space in (root, acl):
        assert "user:bob" not in _active_modes(fs, space)


def test_suborg_withdrawal_preserves_newer_generation_and_root(authority):
    app, fs, root, _, decision = authority
    reconcile(app)
    department, acl = _create_bound_org(
        app,
        "group-dept",
        parent="group-authority",
        parent_space_id=root,
        tailnet_id=root,
    )
    decision.pop("boundSubject")
    decision.update(spaceId=department, inviteId="def", generation="issue-2")
    reconcile(app)
    assert "user:bob" in _active_modes(fs, department)
    fs.remove_member(department, "user:bob")
    fs.invite(department, "user:bob", "rw")
    decision["state"] = "withdrawn"
    reconcile(app)
    assert "user:bob" in _active_modes(fs, department)
    assert "user:bob" not in _active_modes(fs, acl)
    assert "user:bob" in _active_modes(fs, root)
    assert (
        app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"]["state"]
        == "active"
    )


def test_conflicting_seat_withdraws_only_the_new_admission(authority):
    app, fs, root, acl, decision = authority
    fs.invite(root, "user:bob", "rw")
    original = _row(fs, root, "user:bob")
    reconcile(app)
    assert decision["state"] == "withdrawn"
    reconcile(app)
    assert _row(fs, root, "user:bob") == original
    assert "user:bob" not in _active_modes(fs, acl)
    assert (
        app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"]["state"]
        == "tombstone"
    )


def test_parent_removal_does_not_prune_child_membership(authority):
    app, fs, root, _, decision = authority
    reconcile(app)
    department, acl = _create_bound_org(
        app,
        "group-dept",
        parent="group-authority",
        parent_space_id=root,
        tailnet_id=root,
    )
    decision.pop("boundSubject")
    decision.update(spaceId=department, inviteId="def", generation="issue-2")
    reconcile(app)
    app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"].update(
        state="tombstone",
        clientPublicByServer={},
        address="",
    )
    reconcile(app)
    for space in (department, acl):
        assert "user:bob" in _active_modes(fs, space)


def test_removal_checks_generation_at_write_time(authority):
    from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError

    app, fs, root, _, _ = authority
    reconcile(app)
    old = _row(fs, root, "user:bob")
    fs.remove_member(root, "user:bob")
    fs.invite(root, "user:bob", "rw")
    current = _row(fs, root, "user:bob")
    assert current.added_at != old.added_at
    with pytest.raises(OrgFsError) as stale:
        fs.remove_member(root, "user:bob", expected=old)
    assert stale.value.code == "stale-write"
    assert _row(fs, root, "user:bob") == current


def test_decision_cursor_restarts_and_rejects_malformed_pages(authority):
    app, fs, root, _, decision = authority
    sidecar = app._forwarding_supervisor
    original = sidecar.membership_request
    cursors = []

    def request(op, params, *, timeout=None):
        if op != "invite-decisions":
            return original(op, params, timeout=timeout)
        cursors.append(params.get("after"))
        if len(cursors) == 1:
            return {"decisions": [decision], "next": "unrelated"}
        if len(cursors) == 2:
            return {
                "decisions": [{**decision, "inviteId": "aaa", "owner": "other"}],
                "next": "aaa",
            }
        if len(cursors) == 3:
            return {"decisions": [decision, decision], "next": ""}
        return {"decisions": [decision], "next": ""}

    sidecar.membership_request = request
    for _ in range(3):
        reconcile(app)
        assert "user:bob" not in _active_modes(fs, root)
    reconcile(app)
    assert cursors == [None, None, "aaa", None]
    assert "user:bob" in _active_modes(fs, root)


def test_withdrawal_must_match_original_generation_and_subject(authority):
    app, fs, root, acl, decision = authority
    reconcile(app)
    decision.update(state="withdrawn", generation="different")
    reconcile(app)
    decision.update(generation="issue-1", boundSubject="other")
    reconcile(app)
    for space in (root, acl):
        assert "user:bob" in _active_modes(fs, space)
    assert (
        app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"]["state"]
        == "active"
    )
