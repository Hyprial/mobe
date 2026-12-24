"""The authority pulls committed decisions independently of the peer exchange."""

from __future__ import annotations

from contextlib import contextmanager
import json

import pytest

from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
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
    app = _make_app(tmp_path, store_dir=tmp_path / "orgfs-store")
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
                return {k: v for k, v in decision.items() if k != "boundSubject"} | {
                    "withdrawn": True,
                    "consumed": True,
                }
            return original(op, params, timeout=timeout)

        sidecar.membership_request = request
        app._tailnet_service._rpc.request = lambda op, params, *, deadline: (
            sidecar.membership_request(
                op,
                params,
                timeout=deadline,
            )
        )
        yield app, app._orgfs_runtime.facade, root, acl, decision
    finally:
        if not getattr(app, "_closed_for_restart", False):
            _close_app(app)


def reconcile(app):
    from mobe.core.app.application.netendpoints.reconciliation import (
        reconcile_invitations,
    )

    reconcile_invitations(app)


def _terminal_decision(template, invite_id):
    row = {
        **template,
        "inviteId": invite_id,
        "generation": f"terminal-{invite_id}",
        "state": "withdrawn",
        "owner": "other",
        "deviceId": "terminal-device",
        "peer": key("terminal-peer"),
        "masterPublic": key("terminal-master"),
        "serverPublic": key("terminal-server"),
    }
    row.pop("boundSubject", None)
    return row


def _issued_decision(template, invite_id, generation):
    return {
        **template,
        "inviteId": invite_id,
        "generation": generation,
        "state": "issued",
        "owner": "",
        "deviceId": "",
        "peer": "",
        "masterPublic": "",
        "serverPublic": "",
    }


def _page_request(rows, original, cursors=None):
    def request(op, params, *, timeout=None):
        if op != "invite-decisions":
            return original(op, params, timeout=timeout)
        if cursors is not None:
            cursors.append(params.get("after"))
        after = params.get("after") or ""
        available = sorted(
            (row for row in rows if row["inviteId"] > after),
            key=lambda row: row["inviteId"],
        )
        page = available[:64]
        next_cursor = page[63]["inviteId"] if len(available) > 64 else ""
        return {"decisions": [dict(row) for row in page], "next": next_cursor}

    return request


def _write_test_issuance(app, root, decision):
    write_issuance_state(
        app.mobe_home,
        {
            "spaceId": root,
            "tailnetId": root,
            "storedInviteId": decision["inviteId"],
            "operationId": decision["generation"],
            "sub": BOB_UID,
            "preferredUsername": "bob",
            "devicePublicKey": key("peer"),
            "inviteStored": True,
            "token": "fixture",
            "tokenDigest": "fixture",
            "expiresAtMs": 1,
        },
    )


def test_reconcile_wraps_past_issued_row_for_a_new_lower_invite(authority):
    app, fs, root, _, decision = authority
    sidecar = app._forwarding_supervisor
    original = sidecar.membership_request
    rows = [
        _terminal_decision(decision, "middle"),
        _issued_decision(decision, "z-issued", "issue-z"),
    ]
    sidecar.membership_request = _page_request(rows, original)
    reconcile(app)
    assert "user:bob" not in _active_modes(fs, root)

    lower = {**decision, "inviteId": "aaa", "generation": "issue-aaa"}
    _write_test_issuance(app, root, lower)
    rows.append(lower)
    reconcile(app)

    assert "user:bob" in _active_modes(fs, root)


def test_issued_row_is_revisited_after_a_bounded_page_wrap(authority):
    app, fs, root, acl, decision = authority
    sidecar = app._forwarding_supervisor
    original = sidecar.membership_request
    rows = [
        _terminal_decision(decision, "000"),
        _issued_decision(decision, "001", decision["generation"]),
        *(
            _issued_decision(decision, f"{invite_number:03d}", f"issue-{invite_number}")
            for invite_number in range(2, 65)
        ),
    ]
    cursors = []
    sidecar.membership_request = _page_request(rows, original, cursors)

    reconcile(app)
    assert app._invitation_cursors[root] == "063"
    assert "user:bob" not in _active_modes(fs, root)

    redeemed = {**decision, "inviteId": "001"}
    _write_test_issuance(app, root, redeemed)
    rows[1] = redeemed
    reconcile(app)
    assert "user:bob" not in _active_modes(fs, root)
    assert root not in app._invitation_cursors

    reconcile(app)
    assert cursors == [None, "063", None]
    assert "user:bob" in _active_modes(fs, root)
    assert "user:bob" in _active_modes(fs, acl)


def test_deferred_admission_write_retries_without_replacing_directory_seat(
    authority, monkeypatch
):
    app, fs, root, acl, decision = authority
    sidecar = app._forwarding_supervisor
    original_request = sidecar.membership_request
    rows = [_terminal_decision(decision, "aaa"), decision]
    sidecar.membership_request = _page_request(rows, original_request)
    original_write = fs.invite_if_member_row
    writes = []

    def fail_acl_once(space_id, principal, mode, *, expected, added_at):
        writes.append(space_id)
        if space_id == acl and writes.count(acl) == 1:
            raise OrgFsError("store-failed")
        return original_write(
            space_id, principal, mode, expected=expected, added_at=added_at
        )

    monkeypatch.setattr(fs, "invite_if_member_row", fail_acl_once)
    reconcile(app)
    assert writes == [root, acl]
    assert "user:bob" in _active_modes(fs, root)
    assert "user:bob" not in _active_modes(fs, acl)
    directory_row = _row(fs, root, "user:bob")

    reconcile(app)
    assert writes == [root, acl, acl]
    assert _row(fs, root, "user:bob") == directory_row
    assert "user:bob" in _active_modes(fs, acl)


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


def test_removal_finished_before_the_lock_leaves_no_seat(authority, monkeypatch):
    from mobe.core.app.application.netendpoints import reconciliation

    app, fs, root, acl, _ = authority
    bob = app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"]
    lock, waited = reconciliation.mailbox_space_lock, []

    @contextmanager
    def lock_after_removal(home, space_id):
        with lock(home, space_id):
            bob.update(state="tombstone", clientPublicByServer={}, address="")
        waited.append(space_id)
        with lock(home, space_id):
            yield

    monkeypatch.setattr(reconciliation, "mailbox_space_lock", lock_after_removal)
    reconcile(app)
    reconcile(app)

    assert waited == [root, root]
    assert all("user:bob" not in _active_modes(fs, space) for space in (root, acl))


def test_device_tombstone_preserves_completed_verified_seat_until_withdrawal(authority):
    app, fs, root, acl, decision = authority
    reconcile(app)
    original = tuple(_row(fs, space, "user:bob") for space in (root, acl))
    assert _active_modes(fs, root)["user:bob"] == "rw"
    assert _active_modes(fs, acl)["user:bob"] == "ro"
    app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"].update(
        state="tombstone", clientPublicByServer={}, address="",
    )

    reconcile(app)

    assert tuple(_row(fs, space, "user:bob") for space in (root, acl)) == original
    assert decision["state"] == "redeemed"
    decision["state"] = "withdrawn"
    reconcile(app)
    assert all("user:bob" not in _active_modes(fs, space) for space in (root, acl))


def test_device_tombstone_still_rolls_back_partial_admission(authority, monkeypatch):
    app, fs, root, acl, _ = authority
    invite = fs.invite_if_member_row

    def fail_acl(space, principal, mode, *, expected, added_at):
        if space == acl:
            raise OrgFsError("store-failed")
        return invite(space, principal, mode, expected=expected, added_at=added_at)

    monkeypatch.setattr(fs, "invite_if_member_row", fail_acl)
    reconcile(app)
    assert "user:bob" in _active_modes(fs, root)
    assert "user:bob" not in _active_modes(fs, acl)
    app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"].update(
        state="tombstone", clientPublicByServer={}, address="",
    )

    reconcile(app)

    assert all("user:bob" not in _active_modes(fs, space) for space in (root, acl))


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


def test_replacement_during_withdrawal_survives_the_conditional_remove(
    authority, monkeypatch
):
    app, fs, root, acl, decision = authority
    reconcile(app)
    old = _row(fs, root, "user:bob")
    remove = fs.remove_member
    observed = []

    def race(space, principal, *, expected):
        observed.append((space, expected))
        if space == root:
            remove(space, principal)
            fs.invite(space, principal, "rw")
        remove(space, principal, expected=expected)

    monkeypatch.setattr(fs, "remove_member", race)
    decision["state"] = "withdrawn"
    reconcile(app)
    assert [space for space, _ in observed] == [acl, root]
    assert observed[-1][1] == old
    replacement = _row(fs, root, "user:bob")
    assert replacement.added_at != old.added_at
    assert (
        app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"]["state"]
        == "active"
    )
    reconcile(app)
    assert _row(fs, root, "user:bob") == replacement
    assert "user:bob" not in _active_modes(fs, acl)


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


@pytest.mark.parametrize("space_kind", ["directory", "acl"])
def test_completed_decision_does_not_recreate_absent_seat(
    authority, monkeypatch, space_kind
):
    from dataclasses import replace
    from unittest.mock import Mock

    app, fs, root, acl, decision = authority
    reconcile(app)
    missing = root if space_kind == "directory" else acl
    assert _row(fs, missing, "user:bob") is not None
    read = fs.read_space_members
    observed = []

    def incomplete(space):
        snapshot = read(space)
        if space != missing:
            return snapshot
        observed.append(space)
        return replace(
            snapshot, rows=tuple(r for r in snapshot.rows if r.principal != "user:bob")
        )

    write = Mock(wraps=fs.invite_if_member_row)
    monkeypatch.setattr(fs, "read_space_members", incomplete)
    monkeypatch.setattr(fs, "invite_if_member_row", write)
    reconcile(app)
    assert observed and decision["state"] == "redeemed"
    write.assert_not_called()


@pytest.mark.parametrize("revision", [None, 0, -1])
def test_authority_needs_valid_revision_before_page_read(authority, revision):
    app, fs, root, acl, _ = authority
    sidecar = app._forwarding_supervisor
    sidecar.tailnets[root]["revision"] = revision
    request = sidecar.membership_request
    reads = []

    def capture(op, params, *, timeout):
        reads.append(op)
        return request(op, params, timeout=timeout)

    sidecar.membership_request = capture
    reconcile(app)
    assert reads == ["membership-status"]
    assert all("user:bob" not in _active_modes(fs, space) for space in (root, acl))


@pytest.mark.parametrize(
    "field",
    [
        "authorityDeviceId",
        "role",
        "closed",
        "memberReady",
        "authorityKey",
        "duplicate",
        "stale",
    ],
)
def test_authority_rechecked_after_page_before_writes(authority, field):
    app, fs, root, acl, _ = authority
    sidecar = app._forwarding_supervisor
    sidecar.tailnets[root]["revision"] = 2
    request = sidecar.membership_request
    reads = []

    def changed(op, params, *, timeout):
        reads.append(op)
        result = request(op, params, timeout=timeout)
        if op == "membership-status" and params.get("tailnetId") == root:
            table = result["tailnets"][0]
            if field == "duplicate":
                result["tailnets"].append(dict(table, role="member"))
            elif field == "stale":
                table["revision"] -= 1
            elif field == "authorityKey":
                for member_row in table["members"]:
                    if member_row["deviceId"] == table["authorityDeviceId"]:
                        member_row["serverPublic"] = key("new-authority")
                    else:
                        member_row["clientPublicByServer"][key("new-authority")] = key(
                            "peer"
                        )
            else:
                table[field] = {
                    "role": "member",
                    "closed": True,
                    "memberReady": False,
                }.get(field, "bob-dev")
        return result

    sidecar.membership_request = changed
    reconcile(app)
    assert reads == ["membership-status", "invite-decisions", "membership-status"]
    for space in (root, acl):
        assert "user:bob" not in _active_modes(fs, space)


def _unconsumed(decision, state):
    return dict(
        decision,
        state=state,
        owner="",
        deviceId="",
        peer="",
        masterPublic="",
        serverPublic="",
    )


def _snapshot(app, decision, *, prefix):
    sidecar = app._forwarding_supervisor
    request = sidecar.membership_request
    root = decision["tailnetId"]
    app._invitation_cursors = {root: "000"}
    cursors = []
    earlier = dict(
        _unconsumed(decision, "withdrawn"), inviteId="aaa", generation="prior"
    )
    other = member("charlie", "other-dev")
    other["clientPublicByServer"][sidecar.local["serverPublic"]] = key("other-peer")
    sidecar.tailnets[root]["members"][other["deviceId"]] = other
    later = dict(
        decision,
        inviteId="zzz",
        generation="ordinary",
        state="redeemed",
        peer=key("other-peer"),
    )
    later.pop("boundSubject")
    later.update(
        {k: other[k] for k in ("owner", "deviceId", "masterPublic", "serverPublic")}
    )
    rows = ([earlier] if prefix else []) + [decision, later]

    def paged(op, params, *, timeout):
        if op != "invite-decisions":
            return request(op, params, timeout=timeout)
        cursors.append(params.get("after"))
        page = [row for row in rows if row["inviteId"] > params.get("after", "")]
        return {"decisions": page, "next": "zzz" if page else ""}

    sidecar.membership_request = paged
    return cursors


@pytest.mark.parametrize("prefix", [False, True])
@pytest.mark.parametrize("terminal", ["redeemed", "expired"])
def test_issued_invite_is_revisited_on_next_scan(authority, prefix, terminal):
    app, fs, root, acl, decision = authority
    snapshot = _unconsumed(decision, "issued")
    cursors = _snapshot(app, snapshot, prefix=prefix)
    reconcile(app)
    assert _row(fs, root, "user:bob") is None
    assert _row(fs, acl, "user:bob") is None
    later = [_row(fs, space, "user:charlie") for space in (root, acl)]
    assert [row.mode for row in later] == ["rw", "ro"]
    first_cursor = app._invitation_cursors.get(root)
    snapshot.update(decision if terminal == "redeemed" else {"state": "expired"})
    reconcile(app)
    assert _row(fs, root, "user:bob") is None
    assert _row(fs, acl, "user:bob") is None
    assert root not in app._invitation_cursors
    reconcile(app)
    if terminal == "redeemed":
        assert _active_modes(fs, root).get("user:bob") == "rw"
        assert _active_modes(fs, acl).get("user:bob") == "ro"
    else:
        assert _row(fs, root, "user:bob") is None
        assert _row(fs, acl, "user:bob") is None
    assert [_row(fs, space, "user:charlie") for space in (root, acl)] == later
    assert first_cursor == "zzz"
    assert cursors == ["000", first_cursor, None]
    assert app._invitation_cursors == {root: "zzz"}


def test_expiry_unblocks_the_next_bounded_page(authority):
    app, fs, root, acl, decision = authority
    sidecar = app._forwarding_supervisor
    request = sidecar.membership_request
    rows = [
        dict(_unconsumed(decision, "issued"), inviteId=f"a{i:02}", generation=f"g{i}")
        for i in range(64)
    ] + [decision]
    cursors = []

    def paged(op, params, *, timeout):
        if op != "invite-decisions":
            return request(op, params, timeout=timeout)
        after = params.get("after", "")
        cursors.append(after)
        remaining = [row for row in rows if row["inviteId"] > after]
        return {
            "decisions": remaining[:64],
            "next": remaining[63]["inviteId"] if len(remaining) > 64 else "",
        }

    sidecar.membership_request = paged
    reconcile(app)
    assert cursors == [""] and app._invitation_cursors == {root: "a63"}
    for row in rows[:64]:
        row["state"] = "expired"
    reconcile(app)
    assert cursors == ["", "a63"] and app._invitation_cursors == {}
    assert _active_modes(fs, root)["user:bob"] == "rw"
    assert _active_modes(fs, acl)["user:bob"] == "ro"


@pytest.mark.parametrize("failure", ["exception", "deferred"])
@pytest.mark.parametrize("prefix", [False, True])
def test_failed_decision_retries_without_blocking_later_rows(
    authority, monkeypatch, failure, prefix
):
    from mobe.core.app.application.netendpoints import reconciliation

    app, fs, root, acl, decision = authority
    cursors = _snapshot(app, decision, prefix=prefix)
    admit = reconciliation.admit_org_member
    invite = fs.invite_if_member_row
    attempts = []

    def attempt(app, **kwargs):
        attempts.append(kwargs["invite_id"])
        if failure == "exception" and len(attempts) == 1:
            raise OSError("unavailable")
        return admit(app, **kwargs)

    def write(space, *args, **kwargs):
        if failure == "deferred" and space == acl and len(attempts) == 1:
            raise OrgFsError("unavailable", {})
        return invite(space, *args, **kwargs)

    monkeypatch.setattr(reconciliation, "admit_org_member", attempt)
    monkeypatch.setattr(fs, "invite_if_member_row", write)
    reconcile(app)
    assert attempts == ["abc", "zzz"]
    later = [_row(fs, space, "user:charlie") for space in (root, acl)]
    assert [row.mode for row in later] == ["rw", "ro"]
    assert app._invitation_cursors == {root: "zzz"}
    assert _row(fs, acl, "user:bob") is None
    first = _row(fs, root, "user:bob")
    assert (first is not None) == (failure == "deferred")
    reconcile(app)
    assert cursors == ["000", "zzz"]
    assert attempts == ["abc", "zzz"]
    assert app._invitation_cursors == {}
    reconcile(app)
    assert cursors == ["000", "zzz", None]
    assert attempts == ["abc", "zzz", "abc", "zzz"]
    assert [_row(fs, space, "user:charlie") for space in (root, acl)] == later
    assert app._invitation_cursors == {root: "zzz"}
    for user in ("user:bob", "user:charlie"):
        assert _active_modes(fs, root)[user] == "rw"
        assert _active_modes(fs, acl)[user] == "ro"
    if first:
        assert _row(fs, root, "user:bob") == first


def test_interrupted_acl_write_restarts_from_first_page(
    tmp_path, authority, monkeypatch
):
    app, fs, root, acl, decision = authority
    sidecar = app._forwarding_supervisor
    invite = fs.invite_if_member_row
    request = sidecar.membership_request
    cursors = []

    def paged(op, params, *, timeout):
        result = request(op, params, timeout=timeout)
        if op == "invite-decisions":
            cursors.append(params.get("after"))
            result["decisions"].insert(
                0,
                dict(
                    _unconsumed(decision, "withdrawn"),
                    inviteId="aaa",
                    generation="prior",
                ),
            )
            result["next"] = decision["inviteId"]
        return result

    def interrupted(space, *args, **kwargs):
        if space == acl:
            raise OrgFsError("unavailable", {})
        return invite(space, *args, **kwargs)

    monkeypatch.setattr(fs, "invite_if_member_row", interrupted)
    sidecar.membership_request = paged
    reconcile(app)
    first = _row(fs, root, "user:bob")
    assert first and first.mode == "rw" and _row(fs, acl, "user:bob") is None
    assert decision["state"] == "redeemed"
    assert app._invitation_cursors == {root: "abc"}
    _close_app(app)
    app._closed_for_restart = True
    restarted = _make_app(tmp_path, store_dir=tmp_path / "orgfs-store")
    try:
        restarted._forwarding_supervisor = sidecar
        restarted._tailnet_service._rpc.request = app._tailnet_service._rpc.request
        reopened = restarted._orgfs_runtime.facade
        reopened.load_space(root)
        reopened.load_space(acl)
        reconcile(restarted)
        assert cursors == [None, None]
        assert _row(reopened, root, "user:bob") == first
        assert _active_modes(reopened, acl)["user:bob"] == "ro"
    finally:
        _close_app(restarted)


def test_serving_callback_and_reconciliation_refuse_each_others_journal(authority):
    from mobe.core.app.application.netendpoints.org_admission import admit_org_member

    app, fs, root, _, decision = authority
    args = dict(
        tailnet_id=root,
        space_id=root,
        owner="bob",
        device_id="bob-dev",
        peer=decision["peer"],
    )
    assert admit_org_member(app, invite_id="legacy", **args) == ""
    journals = app.mobe_home / "state/org/member-admit"
    (legacy,) = journals.rglob("*.json")
    before = legacy.read_bytes()
    assert json.loads(before)["version"] == 1
    assert (
        admit_org_member(app, invite_id="legacy", generation="new", **args)
        == "AUTHORITY_UNREACHABLE"
    )
    assert legacy.read_bytes() == before
    assert admit_org_member(app, invite_id="legacy", **args) == ""
    args.update(owner="other", device_id="other-device", peer=key("other"))
    assert (
        admit_org_member(app, invite_id="next", generation="issue-next", **args) == ""
    )
    (staged,) = set(journals.rglob("*.json")) - {legacy}
    saved = staged.read_bytes()
    assert json.loads(saved)["version"] == 2
    assert admit_org_member(app, invite_id="next", **args) == "AUTHORITY_UNREACHABLE"
    assert staged.read_bytes() == saved


def test_maintenance_reads_one_page_per_unambiguous_authority(authority):
    from unittest.mock import Mock

    from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
    from mobe.kernel import MEMBERSHIP_BUDGETS

    app, fs, root, acl, decision = authority
    service = app._tailnet_service
    app._retry_degraded_redemption_throttled = Mock()
    app._publish_org_directory_if_address_changed = Mock()
    app._process_org_leave_requests_throttled = Mock()
    assert {"invite-decisions", "invite-withdraw"} <= MEMBERSHIP_BUDGETS.keys()
    sidecar = app._forwarding_supervisor
    assert sidecar.calls == []
    sidecar.seed("other")
    original = service._rpc.request
    pages = []

    def request(op, params, *, deadline):
        if op == "invite-decisions":
            pages.append((params["tailnetId"], params.get("after")))
            if params["tailnetId"] == "other":
                raise OSError("unavailable")
            return {"decisions": [decision], "next": decision["inviteId"]}
        result = original(op, params, deadline=deadline)
        if op == "membership-status" and not params:
            table = next(r for r in result["tailnets"] if r["tailnetId"] == root)
            result["tailnets"].append(dict(table))
        return result

    service._rpc.request = request
    _ForwardingOpsMixin._run_org_maintenance(app)
    assert pages == [("other", None)]
    assert app._invitation_cursors == {}
    assert all("user:bob" not in _active_modes(fs, space) for space in (root, acl))


def test_unrestricted_replay_and_withdrawal_require_matching_journal_generation(
    authority,
):
    app, fs, root, acl, decision = authority
    decision.pop("boundSubject")
    decision.update(inviteId="ordinary", generation="generation-a")
    reconcile(app)
    original = [_row(fs, space, "user:bob") for space in (root, acl)]
    assert all(row and row.removed_at is None for row in original)
    decision.update(state="withdrawn", generation="generation-b")
    reconcile(app)
    assert [_row(fs, space, "user:bob") for space in (root, acl)] == original
    assert (
        app._forwarding_supervisor.tailnets[root]["members"]["bob-dev"]["state"]
        == "active"
    )
    decision.update(generation="generation-a")
    reconcile(app)
    assert all("user:bob" not in _active_modes(fs, space) for space in (root, acl))

def test_checked_device_commits_directory_and_acl_once(authority):
    from time import time_ns

    from mobe.core.domain.cells.kinds.org.network.authorities import install_policy, read_policy
    from mobe.core.domain.cells.kinds.org.network.preview import publish

    app, fs, root, acl, row = authority
    sidecar = app._forwarding_supervisor
    local = sidecar.local
    install_policy(fs, acl, "ordinary", local["deviceId"])
    fs.update_space_meta(root, {"orgName": "Studio"})
    _, version = read_policy(fs, acl)
    stamp = [local[k] for k in ("deviceId", "owner", "masterPublic", "serverPublic")]
    deadline = time_ns() // 1_000_000 + 300_000
    row.pop("boundSubject")
    row.update(generation="device-only", revision=1, active=True)
    target = dict(name="Studio", aclSpaceId=acl, inviteDigest="a"*64)
    binding = {k: row[k] for k in ("inviteId", "generation", "tailnetId", "spaceId")}

    class Published:
        def project_invitation(self, params, *, invalidate):
            return dict(revision=1, active=True)

        def invitation_decisions(self, network, cursor):
            return [{**binding, "revision": 1, "active": True, "state": "issued"}], ""

    publish(app.mobe_home, Published(), binding, target, authority=[*stamp, version], expires_at=deadline)
    assert all("user:bob" not in _active_modes(fs, space) for space in (root, acl))
    row["confirmedV1"] = dict(revision=1, aclSpaceId=acl, inviteDigest="a"*64, expiresAtMs=deadline)
    reconcile(app)
    assert _active_modes(fs, root)["user:bob"] == "rw"
    assert _active_modes(fs, acl)["user:bob"] == "ro"
    first = [_row(fs, space, "user:bob") for space in (root, acl)]
    fs.update_space_meta(root, {"orgName": "Renamed"})
    reconcile(app)
    assert first == [_row(fs, space, "user:bob") for space in (root, acl)]
