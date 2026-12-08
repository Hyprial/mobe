"""Member self-departure through the org IPC.

A member leaving its own org completes locally even when the sidecar is
offline, stops, or the departure is interrupted; the best-effort departure
notice runs at most once and its failure does not undo the departure; a
zero-device self-leave keeps the seats for the admin's removal.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import MethodType

import pytest

from mobe.core.app.application.netendpoints.forwarding import _ForwardingOpsMixin
from mobe.core.engine import turn_observer
from mobe.core.domain.cells.kinds.org.network.ipc import (
    ipc_org_create,
    ipc_org_invite,
    ipc_org_join,
    ipc_org_leave,
    ipc_org_list,
    ipc_org_remove,
    process_leave_requests_for_app,
)
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.runtime import OrgFsRuntime
from mobe.core.edge.services.forwarding.membership.migration import receipt_path
from mobe.kernel import DaemonRequestError

from tests.daemon.org.cell_actor.replica_support import link_replicas
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    ALICE_OWNER,
    ALICE_UID,
    BOB_DEVICE_UID,
    BOB_OWNER,
    BOB_UID,
    _OrgApp,
)
from tests.support.tailnet_membership import confirm_ipc_removal


@pytest.mark.parametrize("case", ["active", "revoked", "local-sidecar-offline", "sidecar-stops", "interrupted"])
def test_ipc_self_leave_offline_completes_without_a_replicating_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    owner = _OrgApp(
        tmp_path, owner=ALICE_OWNER, user_id=ALICE_UID,
        node_id="node-a", device_uid=ALICE_DEVICE_UID,
    )
    member_state = tmp_path / "home-node-b" / "state"
    runtime = OrgFsRuntime(member_state, node_id="node-b", author=f"user:{BOB_OWNER}")
    bob = _OrgApp(
        tmp_path, owner=BOB_OWNER, user_id=BOB_UID,
        node_id="node-b", device_uid=BOB_DEVICE_UID, runtime=runtime,
        sidecar=owner._forwarding_supervisor.for_device(BOB_OWNER, "node-b"),
    )
    try:
        org = "group-acme"
        user = f"user:{BOB_OWNER}"
        created = ipc_org_create(owner, {"org": org})
        spaces = (created["spaceId"], created["aclSpaceId"])
        invite = ipc_org_invite(owner, {"org": org, "user": user})
        replicas = link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})
        other_id = ipc_org_create(bob, {"org": "group-other"})["spaceId"]
        settings = (bob.mobe_home / "settings.json").read_bytes()
        redemption = receipt_path(bob.mobe_home, spaces[0])
        assert json.loads(redemption.read_text())["redemption"]["invite"]["token"]
        if case == "revoked":
            revoked = confirm_ipc_removal(
                ipc_org_remove, owner, {"org": org, "user": user, "deviceIds": ["node-b"]}
            )
            assert revoked["phase"] == "complete"
            assert revoked["membershipAction"] == "preserved"

        fs = owner._require_orgfs_runtime().facade
        original_seats = [fs.members(space_id) for space_id in spaces]
        assert [next(row.mode for row in rows if row.user == user) for rows in original_seats] == [
            "rw", "ro",
        ]
        notices = []

        def notify(tailnet_id, space_id):
            notices.append((tailnet_id, space_id))
            path, = (bob.mobe_home / "state" / "org" / "member-leave").glob("*.json")
            assert json.loads(path.read_text())["receipt"]["phase"] == "orgfs-pending"
            assert {space.space_id for space in member_fs.spaces()}.issuperset(spaces)

        monkeypatch.setattr(bob, "_org_leave_notice", notify, raising=False)
        leave_path = f"directory/leaves/{BOB_OWNER}.json"
        member_fs = bob._require_orgfs_runtime().facade
        payload = b"one blob referenced by two local orgs"
        member_fs.write_bytes(spaces[0], "shared.bin", payload)
        member_fs.write_bytes(other_id, "shared.bin", payload)
        with pytest.raises(OrgFsError) as wrong_binding:
            runtime.discard_member_replicas(
                org, spaces[0], other_id, expected_owner=f"user:{ALICE_OWNER}", operation_id="wrong",
            )
        assert wrong_binding.value.code == "space-purge-refused"
        with monkeypatch.context() as outage:
            outage.setattr(replicas, "settle", lambda space_id: None)
            outage.setitem(bob._forwarding_supervisor.failures, "member-revoke", "AUTHORITY_UNREACHABLE")
            if case == "local-sidecar-offline":
                outage.setitem(bob._forwarding_supervisor.failures, "membership-status", "MEMBERSHIP_NOT_INITIALIZED")
            preview = ipc_org_leave(bob, {"org": org})
            assert preview["phase"] == "pending-confirmation"
            assert preview["deviceIds"] == ([] if case in {"revoked", "local-sidecar-offline"} else ["node-b"])
            if case == "sidecar-stops":
                outage.setitem(bob._forwarding_supervisor.failures, "membership-status", "MEMBERSHIP_NOT_INITIALIZED")
            confirm = {
                "org": org, "confirmed": True, "operationId": preview["operationId"],
                "deviceIds": preview["deviceIds"],
            }
            if case == "interrupted":
                discard = runtime._discard_member_replica

                def interrupt(space_id):
                    if space_id == spaces[1]:
                        raise OrgFsError("unavailable")
                    discard(space_id)

                with monkeypatch.context() as crash:
                    crash.setattr(runtime, "_discard_member_replica", interrupt)
                    with pytest.raises(DaemonRequestError) as failure:
                        ipc_org_leave(bob, confirm)
                    assert failure.value.code == "unavailable"
                assert {space.space_id for space in member_fs.spaces()} & set(spaces) == {spaces[1]}
                runtime.close()
                runtime = OrgFsRuntime(member_state, node_id="node-b", author=f"user:{BOB_OWNER}")
                bob._runtime = runtime
                member_fs = runtime.facade
            receipt = ipc_org_leave(bob, confirm)
            assert receipt["phase"] == "complete"
            assert ipc_org_leave(bob, confirm) == receipt
            assert notices == [(spaces[0], spaces[0])]
            assert org in ipc_org_list(bob, {})["leftOrgs"]
            remaining = {space.space_id for space in member_fs.spaces()}
            assert other_id in remaining
            assert member_fs.read_bytes(other_id, "shared.bin") == payload
            assert not remaining.intersection(spaces)
            assert (bob.mobe_home / "settings.json").read_bytes() == settings
            assert not redemption.exists()
            for space_id in spaces:
                assert not (member_state / "orgfs" / "spaces" / space_id).exists()
                assert not (member_state / "orgfs" / "replica" / space_id).exists()

        assert [fs.members(space_id) for space_id in spaces] == original_seats
        with pytest.raises(OrgFsError) as missing:
            fs.read_text(spaces[0], leave_path)
        assert missing.value.code == "unknown-doc"
        if case == "active":
            new_invite = ipc_org_invite(owner, {"org": org, "user": user})
            assert ipc_org_join(bob, {"link": new_invite["link"]})["spaceId"] == spaces[0]
            with pytest.raises(DaemonRequestError) as stale:
                ipc_org_leave(bob, confirm)
            assert stale.value.code == "REMOVAL_CONFIRMATION_STALE"
            assert org not in ipc_org_list(bob, {})["leftOrgs"]
            assert set(spaces).issubset({space.space_id for space in member_fs.spaces()})
    finally:
        bob.close()
        runtime.close()
        owner.close()


@pytest.mark.parametrize(
    ("code", "category"), [("AUTHORITY_UNREACHABLE", "unavailable"), ("MEMBER_REVOKED", "not-admitted")],
)
def test_ipc_self_leave_completes_once_when_the_departure_notice_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str, category: str,
) -> None:
    owner = _OrgApp(
        tmp_path, owner=ALICE_OWNER, user_id=ALICE_UID,
        node_id="node-a", device_uid=ALICE_DEVICE_UID,
    )
    runtime = OrgFsRuntime(tmp_path / "home-node-b" / "state", node_id="node-b", author=f"user:{BOB_OWNER}")
    bob = _OrgApp(
        tmp_path, owner=BOB_OWNER, user_id=BOB_UID,
        node_id="node-b", device_uid=BOB_DEVICE_UID, runtime=runtime,
        sidecar=owner._forwarding_supervisor.for_device(BOB_OWNER, "node-b"),
    )
    try:
        org = "group-acme"
        created = ipc_org_create(owner, {"org": org})
        spaces = (created["spaceId"], created["aclSpaceId"])
        invite = ipc_org_invite(owner, {"org": org, "user": f"user:{BOB_OWNER}"})
        replicas = link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})
        sidecar = bob._forwarding_supervisor
        monkeypatch.setattr(sidecar, "fields", {**sidecar.fields, "org-leave-notice": {"tailnetId", "spaceId"}})
        sidecar.failures["org-leave-notice"] = code
        monkeypatch.setattr(
            bob, "_org_leave_notice", MethodType(_ForwardingOpsMixin._org_leave_notice, bob), raising=False,
        )
        discarded = []
        discard = runtime.discard_member_replicas

        def recording_discard(org_name, *args, **kwargs):
            discarded.append(org_name)
            return discard(org_name, *args, **kwargs)

        monkeypatch.setattr(runtime, "discard_member_replicas", recording_discard)
        with monkeypatch.context() as outage:
            outage.setattr(replicas, "settle", lambda space_id: None)
            preview = ipc_org_leave(bob, {"org": org})
            confirm = {
                "org": org, "confirmed": True, "operationId": preview["operationId"],
                "deviceIds": preview["deviceIds"],
            }
            receipt = ipc_org_leave(bob, confirm)
            assert receipt["phase"] == "complete"
            assert ipc_org_leave(bob, confirm) == receipt

        notices = [call for call in sidecar.calls if call[0] == "org-leave-notice"]
        assert notices == [("org-leave-notice", {"tailnetId": spaces[0], "spaceId": spaces[0]})]
        assert [fields for _, event, fields in bob.events if event.endswith("leave.notice_skipped")] == [
            {"category": category},
        ]
        assert discarded == [org]
        assert org in ipc_org_list(bob, {})["leftOrgs"]
        assert not {space.space_id for space in runtime.facade.spaces()} & set(spaces)
        assert not [op for op, _ in sidecar.calls if op == "member-revoke"]
        assert not [previous for previous, _ in sidecar.receipts.values() if "org-leave-notice" in previous]
        operation, = (bob.mobe_home / "state" / "org" / "member-leave").glob("*.json")
        assert set(json.loads(operation.read_text(encoding="utf-8"))) == {"receipt", "binding"}
        assert not [path for path in bob.mobe_home.rglob("*") if "notice" in path.name]
        assert process_leave_requests_for_app(owner) == {"processed": [], "skipped": []}
        with pytest.raises(OrgFsError) as missing:
            owner._require_orgfs_runtime().facade.read_text(spaces[0], f"directory/leaves/{BOB_OWNER}.json")
        assert missing.value.code == "unknown-doc"
    finally:
        bob.close()
        runtime.close()
        owner.close()


def test_ipc_self_leave_sends_its_notice_and_discards_replicas_outside_the_org_cell_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = threading.local()
    turns = []
    observe = turn_observer.observe

    def marking_observe(name, handler):
        def turn(command):
            previous = getattr(local, "turn", None)
            local.turn = name
            turns.append(name)
            try:
                return handler(command)
            finally:
                local.turn = previous

        return observe(name, turn)

    monkeypatch.setattr(turn_observer, "observe", marking_observe)
    owner = _OrgApp(
        tmp_path, owner=ALICE_OWNER, user_id=ALICE_UID,
        node_id="node-a", device_uid=ALICE_DEVICE_UID,
    )
    runtime = OrgFsRuntime(tmp_path / "home-node-b" / "state", node_id="node-b", author=f"user:{BOB_OWNER}")
    bob = _OrgApp(
        tmp_path, owner=BOB_OWNER, user_id=BOB_UID,
        node_id="node-b", device_uid=BOB_DEVICE_UID, runtime=runtime,
        sidecar=owner._forwarding_supervisor.for_device(BOB_OWNER, "node-b"),
    )
    try:
        org = "group-acme"
        created = ipc_org_create(owner, {"org": org})
        spaces = (created["spaceId"], created["aclSpaceId"])
        invite = ipc_org_invite(owner, {"org": org, "user": f"user:{BOB_OWNER}"})
        replicas = link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})
        calls = []

        def notify(tailnet_id, space_id):
            calls.append(("notice", getattr(local, "turn", None)))

        discard = runtime.discard_member_replicas

        def recording_discard(*args, **kwargs):
            calls.append(("discard", getattr(local, "turn", None)))
            return discard(*args, **kwargs)

        monkeypatch.setattr(bob, "_org_leave_notice", notify, raising=False)
        monkeypatch.setattr(runtime, "discard_member_replicas", recording_discard)
        with monkeypatch.context() as outage:
            outage.setattr(replicas, "settle", lambda space_id: None)
            preview = ipc_org_leave(bob, {"org": org})
            confirm = {
                "org": org, "confirmed": True, "operationId": preview["operationId"],
                "deviceIds": preview["deviceIds"],
            }
            del turns[:]
            receipt = ipc_org_leave(bob, confirm)

        assert receipt["phase"] == "complete"
        assert f"org-cell-{org}" in turns
        assert calls == [("notice", None), ("discard", None)]
        assert org in ipc_org_list(bob, {})["leftOrgs"]
        assert not {space.space_id for space in runtime.facade.spaces()} & set(spaces)
    finally:
        bob.close()
        runtime.close()
        owner.close()

def test_ipc_zero_device_self_leave_preserves_seats_for_admin_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _OrgApp(
        tmp_path, owner=ALICE_OWNER, user_id=ALICE_UID,
        node_id="node-a", device_uid=ALICE_DEVICE_UID,
    )
    runtime = OrgFsRuntime(tmp_path / "home-node-b" / "state", node_id="node-b", author=f"user:{BOB_OWNER}")
    bob = _OrgApp(
        tmp_path, owner=BOB_OWNER, user_id=BOB_UID,
        node_id="node-b", device_uid=BOB_DEVICE_UID, runtime=runtime,
        sidecar=owner._forwarding_supervisor.for_device(BOB_OWNER, "node-b"),
    )
    try:
        org = "group-acme"
        user = f"user:{BOB_OWNER}"
        created = ipc_org_create(owner, {"org": org})
        invite = ipc_org_invite(owner, {"org": org, "user": user})
        link_replicas(owner, bob)
        ipc_org_join(bob, {"link": invite["link"]})
        revoked = confirm_ipc_removal(
            ipc_org_remove, owner, {"org": org, "user": user, "deviceIds": ["node-b"]}
        )
        assert revoked["phase"] == "complete"
        assert revoked["remainingDeviceIds"] == []
        fs = owner._require_orgfs_runtime().facade
        space_id = created["spaceId"]
        acl_id = created["aclSpaceId"]
        leave_path = f"directory/leaves/{BOB_OWNER}.json"
        authority = owner._forwarding_supervisor.tailnets[space_id]["authority"]
        with monkeypatch.context() as pinned:
            pinned.setitem(authority, "deviceId", "node-b")
            with pytest.raises(DaemonRequestError) as refused:
                ipc_org_leave(bob, {"org": org})
            assert refused.value.code == "LAST_AUTHORITY_REFUSED"
        settings_path = bob.mobe_home / "settings.json"
        original_settings = settings_path.read_text()
        settings = json.loads(original_settings)
        settings["forwarding"]["tailnet"]["authorities"][space_id]["deviceId"] = "node-b"
        try:
            settings_path.write_text(json.dumps(settings))
            with pytest.raises(DaemonRequestError) as pinned_local:
                ipc_org_leave(bob, {"org": org})
            assert pinned_local.value.code == "LAST_AUTHORITY_REFUSED"
        finally:
            settings_path.write_text(original_settings)
        preview = ipc_org_leave(bob, {"org": org})
        assert preview["phase"] == "pending-confirmation"
        assert preview["deviceIds"] == []
        with pytest.raises(OrgFsError) as missing:
            fs.read_text(space_id, leave_path)
        assert missing.value.code == "unknown-doc"
        assert ipc_org_list(bob, {})["leftOrgs"] == []

        submitted = ipc_org_leave(bob, {
            "org": org, "confirmed": True, "operationId": preview["operationId"],
            "deviceIds": [],
        })
        assert submitted["phase"] == "complete"
        assert submitted["tailnetUnchanged"] is True
        assert "result" not in submitted
        with pytest.raises(OrgFsError) as still_missing:
            fs.read_text(space_id, leave_path)
        assert still_missing.value.code == "unknown-doc"
        assert org in ipc_org_list(bob, {})["leftOrgs"]
        assert all(user in {row.user for row in fs.members(sid)} for sid in (space_id, acl_id))

        assert process_leave_requests_for_app(owner) == {"processed": [], "skipped": []}
        params = {"org": org, "user": user}
        pending = ipc_org_remove(owner, params)
        assert pending["phase"] == "pending-confirmation"
        assert pending["deviceIds"] == []
        assert all(user in {row.user for row in fs.members(sid)} for sid in (space_id, acl_id))
        applied = ipc_org_remove(owner, {
            **params, "confirmed": True, "operationId": pending["operationId"], "deviceIds": [],
        })
        assert applied["phase"] == "complete"
        assert applied["tailnetUnchanged"] is True
        assert all(user not in {row.user for row in fs.members(sid)} for sid in (space_id, acl_id))
        assert sum(op == "member-revoke" for op, _ in owner._forwarding_supervisor.calls) == 1
        assert all(op != "member-revoke" for op, _ in bob._forwarding_supervisor.calls)
    finally:
        bob.close()
        runtime.close()
        owner.close()
