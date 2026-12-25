# Decisions:
# - Phase D T1: ``test_member_written_directory_document_binding_is_ignored``
#   runs on ``OrgFsRuntime`` (``state_apps``) whatever the rehearsal
#   switch says.  A member's write of the org meta record is refused locally
#   with ``protected-path`` (design §3.4), not ``not-a-member``; the reader
#   must still ignore the binding.
"""Org IPC acceptance for ACL-space membership and policy custody."""

from __future__ import annotations

from mobe.core.app.actor_custody import ActorHostCustody, standalone_actor_host_registry
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from functools import partial
import json
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from tests.daemon.cells.runtime.cell_runtime_support import uid_for
from tests.daemon.org.cell_actor.replica_support import _redemption_pair as _linked_redemption_pair
from tests.daemon.org.cell_actor.test_org_cell_actor import (
    ALICE_DEVICE_UID,
    BOB_DEVICE_UID,
    _OrgApp,
)
from tests.support.org_keys.service import OrgNetworkApp
from tests.support.tailnet_membership import confirm_ipc_removal

from mobe.core.domain.cells.kinds.org.network.ipc import (
    ipc_org_create, ipc_org_delete, ipc_org_invite, ipc_org_join,
    ipc_org_leave, ipc_org_network, ipc_org_remove,
)
from mobe.core.domain.cells.kinds.org.network.policy import ACL_POLICY_DOC
from mobe.core.domain.cells.kinds.user.device import DeviceRecord, address_path, write_device_record
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.identity import ORG_META_DOC, decode_invite, default_role_grants_document
from mobe.kernel import DaemonRequestError, ipc_errors

from tests.support.tailnet_membership import FakeMembershipSidecar, key
from tests.support.org_keys import create_params, org_key

OWNER = "owner@example"
BOB = "bob@example"
CAROL = "carol@example"
_redemption_pair = partial(
    _linked_redemption_pair,
    app_type=_OrgApp,
    owner=OWNER,
    owner_uid=uid_for(f"user:{OWNER}"),
    owner_device_uid=ALICE_DEVICE_UID,
    member_owner=BOB,
    member_uid=uid_for(f"user:{BOB}"),
    member_device_uid=BOB_DEVICE_UID,
)


class _App(OrgNetworkApp):

    def current_cell_runtime(self):
        return getattr(self, "_cell_runtime", None)
    def __init__(self, runtime: OrgFsRuntime, home: Path, owner: str = OWNER) -> None:
        self._runtime = runtime
        self.mobe_home = home
        self.node_id = "node-a"
        self.owner = owner
        if not hasattr(runtime, "membership_sidecar"):
            runtime.membership_sidecar = FakeMembershipSidecar(now_ms=None)
        self._forwarding_supervisor = runtime.membership_sidecar
        from mobe.core.app.composition.tailnet import build_tailnet_service

        self._tailnet_service = build_tailnet_service(self)
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def _require_orgfs_runtime(self) -> OrgFsRuntime:
        return self._runtime

    def _start_forwarding_supervisor(self) -> None:
        return None

    def _reconcile_forwarding_endpoints(self) -> None:
        return None

    def _await_forwarding_reconcile(self, reason: str, *, timeout: float, **fields: Any) -> None:
        self._reconcile_forwarding_endpoints()

    def _request_forwarding_reconcile(self, reason: str, **fields: Any) -> bool:
        return True

    def _forwarding_status_json(self) -> dict[str, Any]:
        return {"policy": "auto", "peers": []}

    def _log(self, level: str, domain: str, event: str, **fields: Any) -> None:
        self.events.append((level, f"{domain}.{event}", fields))


@pytest.fixture
def apps(tmp_path: Path):
    yield from _apps(tmp_path, OrgFsRuntime)


@pytest.fixture
def state_apps(tmp_path: Path):
    yield from _apps(tmp_path, OrgFsRuntime)


def _apps(tmp_path: Path, runtime_class: Any):
    runtime = runtime_class(
        tmp_path / "state",
        node_id="node-a",
        author=f"user:{OWNER}",
        actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry),
    )
    write_device_record(
        tmp_path,
        DeviceRecord(
            device_id="node-a",
            owner=OWNER,
            server_public=key("server-node-a"),
            client_public=key("client-node-a"),
        ),
    )
    address_path(tmp_path).write_text("tcp://10.0.0.9:7447#ipc-psk")
    yield _App(runtime, tmp_path), _App(runtime, tmp_path, BOB)
    runtime.close()


def _space_id(app: _App, name: str) -> str:
    return next(
        space.space_id
        for space in app._runtime.facade.spaces()
        if space.name == name
    )


def _member_modes(app: _App, name: str) -> dict[str, str]:
    return {
        member.user: member.mode
        for member in app._runtime.facade.members(_space_id(app, name))
    }


def _space_member_row(fs, space_id, user):
    return next(row for row in fs.members(space_id) if row.user == user)


def _seed_member(app: _App, created: dict[str, Any], user: str) -> None:
    """Seed an existing historical member into the directory (rw) and ACL (ro) spaces."""
    fs = app._runtime.facade
    principal = f"user:{user}"
    fs.invite(created["spaceId"], principal, "rw")
    fs.invite(created["aclSpaceId"], principal, "ro")


def test_invite_and_remove_sync_acl_membership_through_org_ipc(tmp_path: Path) -> None:
    with _redemption_pair(tmp_path) as (owner, bob):
        ipc_org_create(owner, create_params(org_key("acme")))

        invite = ipc_org_invite(owner, {"org": org_key("acme")})
        assert f"user:{BOB}" not in _member_modes(owner, org_key("acme"))
        assert f"user:{BOB}" not in _member_modes(owner, org_key("acme") + "-acl")

        ipc_org_join(bob, {"link": invite["link"]})

        assert _member_modes(owner, org_key("acme"))[f"user:{BOB}"] == "rw"
        assert _member_modes(owner, org_key("acme") + "-acl")[f"user:{BOB}"] == "ro"

        removed = confirm_ipc_removal(ipc_org_remove, owner, {"org": org_key("acme"), "user": f"user:{BOB}"})
        assert removed["phase"] == "complete"

        assert f"user:{BOB}" not in _member_modes(owner, org_key("acme"))
        assert f"user:{BOB}" not in _member_modes(owner, org_key("acme") + "-acl")


def test_org_invite_refuses_success_when_the_acl_write_fails(tmp_path: Path, monkeypatch) -> None:
    with _redemption_pair(tmp_path) as (owner, bob):
        created = ipc_org_create(owner, create_params(org_key("acme")))
        invite = ipc_org_invite(owner, {"org": org_key("acme")})
        parsed = decode_invite(invite["link"])
        member = f"user:{BOB}"
        fs = owner._runtime.facade
        real_invite = fs.invite_if_member_row
        writes: list[str] = []

        def invite_with_acl_failure(space_id, user, mode, *, expected, added_at):
            writes.append(space_id)
            if space_id == created["aclSpaceId"]:
                assert _member_modes(owner, org_key("acme"))[member] == "rw"
                raise OrgFsError("store-failed")
            return real_invite(space_id, user, mode, expected=expected, added_at=added_at)

        with monkeypatch.context() as patch:
            patch.setattr(fs, "invite_if_member_row", invite_with_acl_failure)
            with pytest.raises(DaemonRequestError) as failed:
                ipc_org_join(bob, {"link": invite["link"]})
            assert failed.value.code == "not-a-member"

        assert writes == [created["spaceId"], created["aclSpaceId"]]
        table = owner._forwarding_supervisor.tailnets[created["spaceId"]]
        item = table["invites"][parsed.tailnet["inviteId"]]
        assert (
            item["decision"]["generation"], item["decision"]["state"], item["deviceId"]
        ) == (item["generation"], "redeemed", "node-b")
        assert _member_modes(owner, org_key("acme"))[member] == "rw"
        assert member not in _member_modes(owner, org_key("acme") + "-acl")
        assert {space.space_id for space in bob._runtime.facade.spaces()} == {
            created["spaceId"]
        }

        first_directory_row = _space_member_row(fs, created["spaceId"], member)
        bob._await_forwarding_reconcile("org-join", timeout=1.0)
        assert _member_modes(owner, org_key("acme") + "-acl")[member] == "ro"
        assert _space_member_row(fs, created["spaceId"], member) == first_directory_row

        joined = ipc_org_join(bob, {"link": invite["link"]})
        assert joined["spaceId"] == created["spaceId"]
        assert (_member_modes(bob, org_key("acme"))[member], _member_modes(bob, org_key("acme") + "-acl")[member]) == ("rw", "ro")
        assert _space_member_row(fs, created["spaceId"], member) == first_directory_row


def test_permission_decision_comes_from_acl_document_and_fails_closed(apps) -> None:
    owner, bob = apps
    created = ipc_org_create(owner, create_params(org_key("acme")))
    _seed_member(owner, created, BOB)
    _seed_member(owner, created, CAROL)

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_remove(bob, {"org": org_key("acme"), "user": f"user:{CAROL}"})
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"

    document = default_role_grants_document()
    grants = document["grants"]
    assert isinstance(grants, list)
    grants.append(
        {"role": "member", "resource": "org:members", "action": "remove"}
    )
    owner._runtime.facade.write_text(
        created["aclSpaceId"],
        ACL_POLICY_DOC,
        json.dumps(document, sort_keys=True, separators=(",", ":")),
    )

    removed = confirm_ipc_removal(ipc_org_remove,
        bob, {"org": org_key("acme"), "user": f"user:{CAROL}"}
    )
    assert removed["user"] == f"user:{CAROL}"
    assert removed["phase"] == "complete"
    assert f"user:{CAROL}" not in _member_modes(owner, org_key("acme"))
    assert f"user:{CAROL}" not in _member_modes(owner, org_key("acme") + "-acl")

    _seed_member(owner, created, CAROL)
    owner._runtime.facade.remove(created["aclSpaceId"], ACL_POLICY_DOC)
    with pytest.raises(DaemonRequestError) as fail_closed:
        ipc_org_remove(bob, {"org": org_key("acme"), "user": f"user:{CAROL}"})
    assert fail_closed.value.code == "ORG_ACTION_NOT_AUTHORIZED"

    # Both actions are granted by the generated default table. They must still
    # fail when the document is unavailable, proving there is no fallback.
    with pytest.raises(DaemonRequestError) as leave_denied:
        ipc_org_leave(bob, {"org": org_key("acme")})
    assert leave_denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert ipc_org_network(bob, {})["unavailableOrgs"] == [
        {"org": org_key("acme"), "available": False, "reason": "policy-denied"}
    ]
    with pytest.raises(DaemonRequestError) as read_denied:
        ipc_org_network(bob, {"org": org_key("acme")})
    assert read_denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert any(
        event == "org.policy.grants-unavailable"
        for _level, event, _fields in bob.events
    )


def test_creator_retry_resumes_after_directory_space_creation_crash(
    apps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.org.network import service

    owner, _bob = apps
    facade = owner._runtime.facade
    original_update = service.update_org_create

    def interrupted_update(home, org, **values):
        if values.get("directory_space_id") is not None:
            raise RuntimeError("crash after directory space creation")
        return original_update(home, org, **values)

    monkeypatch.setattr(service, "update_org_create", interrupted_update)
    with pytest.raises(ipc_errors.SubmitOutcomeUnknownError, match=r"was saved.*\(RuntimeError\)"):
        ipc_org_create(owner, create_params(org_key("acme")))
    monkeypatch.setattr(service, "update_org_create", original_update)

    created = ipc_org_create(owner, create_params(org_key("acme")))

    spaces = facade.spaces()
    assert [space.name for space in spaces].count(org_key("acme")) == 1
    assert [space.name for space in spaces].count(org_key("acme") + "-acl") == 1
    assert facade.space_meta(created["spaceId"])["aclSpaceId"] == created["aclSpaceId"]
    lifecycle, _version = facade.read_text(created["spaceId"], ORG_META_DOC)
    assert json.loads(lifecycle)["state"] == "active"


def test_creator_retry_reuses_acl_space_when_intent_update_crashes(
    apps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.org.network.create import recovery

    owner, _bob = apps
    facade = owner._runtime.facade
    original_update = recovery.update_org_create

    def interrupted_update(home, org, **values):
        if values.get("acl_space_id") is not None:
            raise RuntimeError("crash after ACL space creation")
        return original_update(home, org, **values)

    monkeypatch.setattr(recovery, "update_org_create", interrupted_update)
    with pytest.raises(ipc_errors.SubmitOutcomeUnknownError, match=r"was saved.*\(RuntimeError\)"):
        ipc_org_create(owner, create_params(org_key("acme")))
    monkeypatch.setattr(recovery, "update_org_create", original_update)

    created = ipc_org_create(owner, create_params(org_key("acme")))

    spaces = facade.spaces()
    assert [space.name for space in spaces].count(org_key("acme")) == 1
    assert [space.name for space in spaces].count(org_key("acme") + "-acl") == 1
    assert facade.space_meta(created["spaceId"])["aclSpaceId"] == created["aclSpaceId"]


def test_creator_retry_finishes_directory_entry_after_acl_binding_crash(
    apps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore

    owner, _bob = apps
    facade = owner._runtime.facade
    original_put = OrgFsDirectoryStore.put_org_meta

    def interrupted_put(self, org, record):
        raise RuntimeError("crash before directory lifecycle entry")

    monkeypatch.setattr(OrgFsDirectoryStore, "put_org_meta", interrupted_put)
    with pytest.raises(ipc_errors.SubmitOutcomeUnknownError, match=r"was saved.*\(RuntimeError\)"):
        ipc_org_create(owner, create_params(org_key("acme")))
    monkeypatch.setattr(OrgFsDirectoryStore, "put_org_meta", original_put)

    created = ipc_org_create(owner, create_params(org_key("acme")))

    lifecycle, _version = facade.read_text(created["spaceId"], ORG_META_DOC)
    assert json.loads(lifecycle)["state"] == "active"
    assert [space.name for space in facade.spaces()].count(org_key("acme")) == 1
    assert [space.name for space in facade.spaces()].count(org_key("acme") + "-acl") == 1


def test_repair_recovers_bound_space_missing_grant_and_directory_entry(apps) -> None:
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_repair

    owner, _bob = apps
    facade = owner._runtime.facade
    directory = facade.create_space("group-acme")
    acl = facade.create_space("group-acme-acl")
    facade.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})

    preview = ipc_org_repair(owner, {})
    assert preview["candidates"] == [
        {
            "org": "group-acme",
            "spaceId": directory.space_id,
            "reason": "missing-acl-policy",
            "repairable": True,
        }
    ]

    applied = ipc_org_repair(owner, {"apply": True})

    assert applied["repaired"][0]["spaceId"] == directory.space_id
    assert applied["repaired"][0]["aclSpaceId"] == acl.space_id
    lifecycle, _version = facade.read_text(directory.space_id, ORG_META_DOC)
    assert json.loads(lifecycle)["state"] == "active"
    grants, _version = facade.read_text(acl.space_id, ACL_POLICY_DOC)
    assert json.loads(grants) == default_role_grants_document()


def test_repair_of_missing_directory_entry_preserves_existing_grants(apps) -> None:
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_repair

    owner, _bob = apps
    facade = owner._runtime.facade
    directory = facade.create_space("group-acme")
    acl = facade.create_space("group-acme-acl")
    facade.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
    facade.mkdir(acl.space_id, "policy")
    custom_grants = default_role_grants_document()
    custom_grants["grants"] = custom_grants["grants"][:-1]
    encoded = json.dumps(custom_grants, sort_keys=True, separators=(",", ":"))
    facade.write_text(acl.space_id, ACL_POLICY_DOC, encoded)

    preview = ipc_org_repair(owner, {})
    assert preview["candidates"][0]["reason"] == "missing-directory-entry"
    ipc_org_repair(owner, {"apply": True})

    repaired_grants, _version = facade.read_text(acl.space_id, ACL_POLICY_DOC)
    assert repaired_grants == encoded


def test_timed_out_create_is_visible_as_creating_and_retry_reuses_spaces(
    apps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_list

    owner, _bob = apps
    facade = owner._runtime.facade
    original_create = facade.create_space
    acl_create_entered = Event()
    release_create = Event()

    def delayed_create(name: str, *, space_id: str | None = None):
        if name == org_key("acme") + "-acl":
            acl_create_entered.set()
            assert release_create.wait(2)
        return original_create(name, space_id=space_id)

    monkeypatch.setattr(facade, "create_space", delayed_create)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ipc_org_create, owner, create_params(org_key("acme")))
        assert acl_create_entered.wait(2)
        visible = ipc_org_list(owner, {})["orgs"]
        network = ipc_org_network(owner, {})
        retry = pool.submit(ipc_org_create, owner, create_params(org_key("acme")))
        release_create.set()
        first_result = first.result(timeout=2)
        retry_result = retry.result(timeout=2)

    assert visible[0]["state"] == "creating"
    assert network["unavailableOrgs"] == [
        {"org": org_key("acme"), "available": False, "reason": "creating"}
    ]
    assert first_result["spaceId"] == retry_result["spaceId"]
    assert [space.name for space in facade.spaces()].count(org_key("acme")) == 1
    assert [space.name for space in facade.spaces()].count(org_key("acme") + "-acl") == 1


def _bound_legacy_org(owner: _App, org: str) -> tuple[str, str]:
    facade = owner._runtime.facade
    directory = facade.create_space(org)
    acl = facade.create_space(f"{org}-acl")
    facade.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
    facade.mkdir(acl.space_id, "policy")
    facade.write_text(
        acl.space_id,
        ACL_POLICY_DOC,
        json.dumps(default_role_grants_document(), sort_keys=True),
    )
    return directory.space_id, acl.space_id


def test_unmarked_org_state_distinguishes_partial_from_legacy_active(apps) -> None:
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_list

    owner, _bob = apps
    facade = owner._runtime.facade
    partial = facade.create_space("group-partial")
    legacy = facade.create_space("group-legacy")
    acl = facade.create_space("group-legacy-acl")
    facade.update_space_meta(legacy.space_id, {"aclSpaceId": acl.space_id})
    facade.mkdir(acl.space_id, "policy")
    facade.write_text(
        acl.space_id,
        ACL_POLICY_DOC,
        json.dumps(default_role_grants_document(), sort_keys=True),
    )

    listed = {row["org"]: row["state"] for row in ipc_org_list(owner, {})["orgs"]}
    network = ipc_org_network(owner, {})

    assert listed == {
        "group-legacy": "legacy-active",
        "group-partial": "partial",
    }
    assert network["unavailableOrgs"] == [
        {"org": "group-partial", "available": False, "reason": "partial"}
    ]
    assert network["directory"]["group-partial"] == []
    assert partial.space_id != legacy.space_id


def test_marker_without_state_uses_bound_legacy_classification(apps) -> None:
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_list

    owner, _bob = apps
    directory_id, _acl_id = _bound_legacy_org(owner, "group-legacy")
    owner._runtime.facade.mkdir(directory_id, "directory")
    owner._runtime.facade.write_text(
        directory_id, ORG_META_DOC, json.dumps({"aclSpaceId": "ignored"})
    )

    listed = ipc_org_list(owner, {})["orgs"]
    network = ipc_org_network(owner, {"org": "group-legacy"})

    assert listed[0]["state"] == "legacy-active"
    assert network["unavailableOrgs"] == []
    assert network["dataProblems"] == [
        {
            "org": "group-legacy",
            "path": ORG_META_DOC,
            "reason": "missing-state",
        }
    ]


def test_lifecycle_data_problem_reasons_match_contract_fixture(apps) -> None:
    owner, _bob = apps
    markers = {
        "invalid-json": "{broken",
        "invalid-object": "[]",
        "invalid-state": json.dumps({"state": ""}),
        "missing-state": "{}",
        "unknown-state": json.dumps({"state": "paused"}),
    }
    for reason, marker in markers.items():
        directory_id, _acl_id = _bound_legacy_org(owner, f"group-{reason}")
        owner._runtime.facade.mkdir(directory_id, "directory")
        owner._runtime.facade.write_text(directory_id, ORG_META_DOC, marker)

    contract_path = (
        Path(__file__).parents[4]
        / "contract"
        / "org-network"
        / "data-problem-reasons.json"
    )
    contracted = json.loads(contract_path.read_text(encoding="utf-8"))
    network = ipc_org_network(owner, {})
    actual = {
        problem["reason"]
        for problem in network["dataProblems"]
        if problem["path"] == ORG_META_DOC
    }

    assert actual == set(contracted["lifecycleMarker"]) == set(markers)


def test_corrupt_marker_uses_bound_legacy_classification_and_reports_problem(
    apps,
) -> None:
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_list

    owner, _bob = apps
    directory_id, _acl_id = _bound_legacy_org(owner, "group-legacy")
    owner._runtime.facade.mkdir(directory_id, "directory")
    owner._runtime.facade.write_text(directory_id, ORG_META_DOC, "{broken")

    listed = ipc_org_list(owner, {})["orgs"]
    network = ipc_org_network(owner, {})

    assert listed[0]["state"] == "legacy-active"
    assert network["unavailableOrgs"] == []
    assert network["dataProblems"] == [
        {
            "org": "group-legacy",
            "path": ORG_META_DOC,
            "reason": "invalid-json",
        }
    ]
    assert any(
        level == "warn"
        and event == "org.state.data-problem"
        and fields.get("reason") == "invalid-json"
        for level, event, fields in owner.events
    )


@pytest.mark.parametrize("state", ["creating", "partial"])
def test_explicit_incomplete_marker_is_refused(apps, state: str) -> None:
    owner, _bob = apps
    directory_id, _acl_id = _bound_legacy_org(owner, "group-acme")
    owner._runtime.facade.mkdir(directory_id, "directory")
    owner._runtime.facade.write_text(
        directory_id, ORG_META_DOC, json.dumps({"state": state})
    )

    aggregate = ipc_org_network(owner, {})
    with pytest.raises(DaemonRequestError) as explicit:
        ipc_org_network(owner, {"org": "group-acme"})

    assert aggregate["unavailableOrgs"] == [
        {"org": "group-acme", "available": False, "reason": state}
    ]
    assert aggregate["dataProblems"] == []
    assert explicit.value.code == "ORG_ACTION_NOT_AUTHORIZED"


def test_unknown_marker_state_is_refused_and_reports_value(apps) -> None:
    owner, _bob = apps
    directory_id, _acl_id = _bound_legacy_org(owner, "group-acme")
    owner._runtime.facade.mkdir(directory_id, "directory")
    owner._runtime.facade.write_text(
        directory_id, ORG_META_DOC, json.dumps({"state": "paused"})
    )

    network = ipc_org_network(owner, {})
    with pytest.raises(DaemonRequestError) as explicit:
        ipc_org_network(owner, {"org": "group-acme"})

    assert network["unavailableOrgs"] == [
        {"org": "group-acme", "available": False, "reason": "partial"}
    ]
    assert network["dataProblems"] == [
        {
            "org": "group-acme",
            "path": ORG_META_DOC,
            "reason": "unknown-state",
            "value": "paused",
        }
    ]
    assert explicit.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert any(
        level == "warn"
        and event == "org.state.data-problem"
        and fields.get("value") == "paused"
        for level, event, fields in owner.events
    )


def test_repair_does_not_apply_another_nodes_intent(
    apps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mobe.core.domain.cells.kinds.org.network import service
    from mobe.core.domain.cells.kinds.org.network.ipc import ipc_org_repair

    owner, _bob = apps
    original_update = service.update_org_create

    def interrupted_update(home, org, **values):
        if values.get("directory_space_id") is not None:
            raise RuntimeError("crash after directory space creation")
        return original_update(home, org, **values)

    monkeypatch.setattr(service, "update_org_create", interrupted_update)
    with pytest.raises(ipc_errors.SubmitOutcomeUnknownError, match=r"was saved.*\(RuntimeError\)"):
        ipc_org_create(owner, create_params(org_key("acme")))
    monkeypatch.setattr(service, "update_org_create", original_update)
    owner.node_id = "node-b"

    preview = ipc_org_repair(owner, {})
    assert preview["candidates"][0]["repairable"] is False
    assert ipc_org_repair(owner, {"apply": True})["repaired"] == []


def test_non_creator_cannot_resume_interrupted_create(
    apps, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, bob = apps
    facade = owner._runtime.facade
    original_create_space = facade.create_space

    def interrupted_create_space(name: str, *, space_id: str | None = None):
        if name == org_key("acme") + "-acl":
            raise RuntimeError("crash after directory space creation")
        return original_create_space(name, space_id=space_id)

    monkeypatch.setattr(facade, "create_space", interrupted_create_space)
    with pytest.raises(ipc_errors.SubmitOutcomeUnknownError, match=r"was saved.*\(RuntimeError\)"):
        ipc_org_create(owner, create_params(org_key("acme")))
    monkeypatch.setattr(facade, "create_space", original_create_space)

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_create(bob, create_params(org_key("acme")))
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert [space.name for space in facade.spaces()].count(org_key("acme")) == 1
    assert not any(space.name == org_key("acme") + "-acl" for space in facade.spaces())


def test_org_repair_is_dry_run_by_default_and_repairs_when_applied(apps) -> None:
    owner, _bob = apps
    facade = owner._runtime.facade
    directory = facade.create_space("group-acme")
    repair = getattr(__import__(
        "mobe.core.domain.cells.kinds.org.network.ipc", fromlist=["ipc_org_repair"]
    ), "ipc_org_repair")

    preview = repair(owner, {})
    assert preview == {
        "apply": False,
        "candidates": [
            {
                "org": "group-acme",
                "spaceId": directory.space_id,
                "reason": "missing-acl-binding",
                "repairable": True,
            }
        ],
        "repaired": [],
    }
    assert [space.name for space in facade.spaces()] == ["group-acme"]

    applied = repair(owner, {"apply": True})
    assert [row["org"] for row in applied["repaired"]] == ["group-acme"]
    assert [space.name for space in facade.spaces()].count("group-acme") == 1
    assert [space.name for space in facade.spaces()].count("group-acme-acl") == 1


def test_create_binds_acl_by_id_and_ignores_foreign_name_squats(apps) -> None:
    owner, _bob = apps
    state = owner.mobe_home / "state"
    owner._runtime.close()

    foreign_runtime = OrgFsRuntime(
        state, node_id="node-b", author=f"user:{BOB}", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    preexisting = foreign_runtime.facade.create_space(org_key("acme") + "-acl")
    foreign_runtime.facade.mkdir(preexisting.space_id, "policy")
    document = default_role_grants_document()
    grants = document["grants"]
    assert isinstance(grants, list)
    grants.append(
        {"role": "member", "resource": "org:members", "action": "remove"}
    )
    foreign_runtime.facade.write_text(
        preexisting.space_id,
        ACL_POLICY_DOC,
        json.dumps(document, sort_keys=True, separators=(",", ":")),
    )
    foreign_runtime.close()

    reopened = OrgFsRuntime(
        state, node_id="node-a", author=f"user:{OWNER}", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        owner = _App(reopened, owner.mobe_home)
        created = ipc_org_create(owner, create_params(org_key("acme")))
        assert created["aclSpaceId"] != preexisting.space_id
        assert (
            reopened.facade.space_meta(created["spaceId"])["aclSpaceId"]
            == created["aclSpaceId"]
        )
        lifecycle, _version = reopened.facade.read_text(
            created["spaceId"], ORG_META_DOC
        )
        assert "aclSpaceId" not in json.loads(lifecycle)

        _seed_member(owner, created, BOB)
        _seed_member(owner, created, CAROL)
        post_restart = reopened.facade.create_space(org_key("acme") + "-acl")
        reopened.facade.mkdir(post_restart.space_id, "policy")
        reopened.facade.write_text(
            post_restart.space_id,
            ACL_POLICY_DOC,
            json.dumps(document, sort_keys=True, separators=(",", ":")),
        )
    finally:
        reopened.close()

    after_restart = OrgFsRuntime(
        state, node_id="node-a", author=f"user:{OWNER}", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        bob_after_restart = _App(after_restart, owner.mobe_home, BOB)
        with pytest.raises(DaemonRequestError) as denied:
            ipc_org_remove(
                bob_after_restart,
                {"org": org_key("acme"), "user": f"user:{CAROL}"},
            )
        assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    finally:
        after_restart.close()


def test_member_written_directory_document_binding_is_ignored(state_apps) -> None:
    owner, _bob = state_apps
    created = ipc_org_create(owner, create_params(org_key("acme")))
    _seed_member(owner, created, BOB)
    _seed_member(owner, created, CAROL)

    decoy = owner._runtime.facade.create_space("member-policy-decoy")
    owner._runtime.facade.mkdir(decoy.space_id, "policy")
    document = default_role_grants_document()
    grants = document["grants"]
    assert isinstance(grants, list)
    grants.append(
        {"role": "member", "resource": "org:members", "action": "remove"}
    )
    owner._runtime.facade.write_text(
        decoy.space_id,
        ACL_POLICY_DOC,
        json.dumps(document, sort_keys=True, separators=(",", ":")),
    )

    state = owner.mobe_home / "state"
    owner._runtime.close()
    member_runtime = OrgFsRuntime(
        state, node_id="node-b", author=f"user:{BOB}", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        with pytest.raises(OrgFsError) as refused:
            member_runtime.facade.write_text(
                created["spaceId"],
                ORG_META_DOC,
                json.dumps(
                    {"state": "active", "aclSpaceId": decoy.space_id},
                    sort_keys=True,
                    separators=(",", ":"),
                ),
            )
        assert refused.value.code == "protected-path"
    finally:
        member_runtime.close()

    reopened = OrgFsRuntime(
        state, node_id="node-a", author=f"user:{OWNER}", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        assert (
            reopened.facade.space_meta(created["spaceId"])["aclSpaceId"]
            == created["aclSpaceId"]
        )
        bob = _App(reopened, owner.mobe_home, BOB)
        with pytest.raises(DaemonRequestError) as denied:
            ipc_org_remove(bob, {"org": org_key("acme"), "user": f"user:{CAROL}"})
        assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    finally:
        reopened.close()


def test_acl_binding_owner_mismatch_denies_through_org_ipc(apps) -> None:
    owner, _bob = apps
    created = ipc_org_create(owner, create_params(org_key("acme")))
    state = owner.mobe_home / "state"
    owner._runtime.close()

    foreign_runtime = OrgFsRuntime(
        state, node_id="node-b", author=f"user:{BOB}", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    foreign = foreign_runtime.facade.create_space("unrelated-policy")
    foreign_runtime.close()

    reopened = OrgFsRuntime(
        state, node_id="node-a", author=f"user:{OWNER}", 
    actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=standalone_actor_host_registry))
    try:
        reopened.facade.update_space_meta(
            created["spaceId"], {"aclSpaceId": foreign.space_id}
        )
        app = _App(reopened, owner.mobe_home)
        with pytest.raises(DaemonRequestError) as denied:
            ipc_org_network(app, {"org": org_key("acme")})
        assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert any(
            event == "org.policy.grants-unavailable"
            and fields.get("reason") == "acl-owner-mismatch"
            for _level, event, fields in app.events
        )
    finally:
        reopened.close()


def test_duplicate_directory_path_cannot_redirect_delete_preview(apps) -> None:
    owner, _bob = apps
    created = ipc_org_create(owner, create_params(org_key("acme")))
    duplicate = owner._runtime.facade.create_space(org_key("acme"))
    preview = ipc_org_delete(owner, {"org": org_key("acme")})
    assert preview["spaceId"] == created["spaceId"] != duplicate.space_id
    assert not preview["confirmed"]


def test_missing_acl_binding_denies_default_grants_through_org_ipc(apps) -> None:
    owner, bob = apps
    directory = owner._runtime.facade.create_space("group-acme")
    acl = owner._runtime.facade.create_space("group-acme-acl")
    owner._runtime.facade.invite(directory.space_id, f"user:{BOB}", "rw")
    owner._runtime.facade.invite(acl.space_id, f"user:{BOB}", "ro")

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_leave(bob, {"org": "group-acme"})
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert any(
        event == "org.policy.grants-unavailable"
        and fields.get("reason") == "missing-acl-binding"
        for _level, event, fields in bob.events
    )


def test_unknown_acl_binding_id_denies_through_org_ipc(apps) -> None:
    owner, _bob = apps
    created = ipc_org_create(owner, create_params(org_key("acme")))
    owner._runtime.facade.update_space_meta(
        created["spaceId"], {"aclSpaceId": "unknown-space-id"}
    )

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_network(owner, {"org": org_key("acme")})
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert any(
        event == "org.policy.grants-unavailable"
        and fields.get("reason") == "unknown-acl-space-id"
        for _level, event, fields in owner.events
    )


def test_network_keeps_healthy_org_when_an_unbound_org_is_unavailable(apps) -> None:
    owner, _bob = apps
    ipc_org_create(owner, create_params(org_key("acme")))
    owner._runtime.facade.create_space(org_key("junk"), space_id=org_key("junk").removeprefix("group-"))

    result = ipc_org_network(owner, {})

    assert result["orgs"] == [org_key("acme"), org_key("junk")]
    assert [row["deviceId"] for row in result["directory"][org_key("acme")]] == [
        "node-a"
    ]
    assert result["directory"][org_key("junk")] == []
    assert result["unavailableOrgs"] == [
        {"org": org_key("junk"), "available": False, "reason": "partial"}
    ]
    assert not any(
        event == "org.policy.grants-unavailable"
        and fields.get("org") == org_key("junk")
        for _level, event, fields in owner.events
    )

    with pytest.raises(DaemonRequestError) as explicit:
        ipc_org_network(owner, {"org": org_key("junk")})
    assert explicit.value.code == "ORG_ACTION_NOT_AUTHORIZED"


def test_owner_cannot_delete_an_unbound_org_via_fallback(apps) -> None:
    owner, _bob = apps
    space = owner._runtime.facade.create_space("group-junk")
    before_meta = owner._runtime.facade.space_meta(space.space_id)
    before_nodes = deepcopy(owner._runtime.facade._space(space.space_id).nodes)
    before_members = _member_modes(owner, "group-junk")

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_delete(owner, {"org": "group-junk"})
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert not any(event.endswith("org.delete.unbound-owner-fallback")
                   for _level, event, _fields in owner.events)
    assert _space_id(owner, "group-junk") == space.space_id
    assert owner._runtime.facade.space_meta(space.space_id) == before_meta
    assert owner._runtime.facade._space(space.space_id).nodes == before_nodes
    assert _member_modes(owner, "group-junk") == before_members


def test_owner_cannot_delete_an_unbound_org_that_still_has_members(apps) -> None:
    # Missing policy cannot authorize a destructive operation or partial deletion.
    owner, _bob = apps
    space = owner._runtime.facade.create_space("group-legacy")
    owner._runtime.facade.invite(space.space_id, "user:carol", "rw")
    before_meta = owner._runtime.facade.space_meta(space.space_id)
    before_nodes = deepcopy(owner._runtime.facade._space(space.space_id).nodes)

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_delete(owner, {"org": "group-legacy"})
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert {member.user for member in owner._runtime.facade.members(space.space_id)} == {
        space.owner, "user:carol",
    }
    assert owner._runtime.facade.space_meta(space.space_id) == before_meta
    assert owner._runtime.facade._space(space.space_id).nodes == before_nodes


def test_member_cannot_delete_an_unbound_org(apps) -> None:
    owner, member = apps
    owner._runtime.facade.create_space("group-junk")

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_delete(member, {"org": "group-junk"})
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"


def test_valid_acl_binding_keeps_delete_policy_authoritative(apps) -> None:
    owner, _bob = apps
    created = ipc_org_create(owner, create_params(org_key("acme")))
    document = default_role_grants_document()
    grants = document["grants"]
    assert isinstance(grants, list)
    document["grants"] = [grant for grant in grants if grant.get("role") != "owner"]
    owner._runtime.facade.write_text(
        created["aclSpaceId"],
        ACL_POLICY_DOC,
        json.dumps(document, sort_keys=True, separators=(",", ":")),
    )

    with pytest.raises(DaemonRequestError) as denied:
        ipc_org_delete(owner, {"org": org_key("acme")})
    assert denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
    assert not any(
        event.endswith("org.delete.unbound-owner-fallback")
        for _level, event, _fields in owner.events
    )
