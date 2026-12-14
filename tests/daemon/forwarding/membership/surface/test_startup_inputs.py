"""Completed membership and inherited directories are never import inputs."""

import json
from types import SimpleNamespace

import pytest

from tests.daemon.forwarding.membership.hardening.support import (
    LegacyHome,
    LOCAL_DEVICE,
    OWNER,
    legacy_row,
)


@pytest.mark.parametrize("source", ["receipt", "store"])
def test_initialized_space_never_reads_directory_rows(tmp_path, source):
    from mobe.core.app.composition.tailnet import prepare_startup_spaces
    from mobe.core.edge.services.tailnet import receipt_path

    node = LegacyHome(tmp_path)
    try:
        space = node.seed_org("group-existing", [legacy_row(OWNER, LOCAL_DEVICE)])
        if source == "receipt":
            path = receipt_path(node.home, space)
            data = {"state": "complete", "params": {"tailnetId": space}}
        else:
            path = node.home / "tailnet" / "membership.json"
            data = {"schemaVersion": 1, "tailnets": {space: {}}, "operations": {}}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
        app = node.app()
        facade = SimpleNamespace(spaces=node.fs.spaces)
        app._require_orgfs_runtime = lambda: SimpleNamespace(facade=facade)
        assert prepare_startup_spaces(app, local_owner=OWNER) == ()
    finally:
        node.close()


@pytest.mark.parametrize(
    "metadata",
    [
        {"parent": "group-root"},
        {"parentSpaceId": "space-root"},
        {"tailnetId": "space-root"},
        {"parent": "group-root", "parentSpaceId": "space-root", "tailnetId": ""},
    ],
)
def test_incomplete_inherited_metadata_is_never_a_root_import(tmp_path, metadata):
    from mobe.core.app.composition.tailnet import start_before_transport
    from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore

    node = LegacyHome(tmp_path)
    try:
        space = node.seed_org("group-child", [legacy_row(OWNER, LOCAL_DEVICE)])
        OrgFsDirectoryStore(node.fs).put_org_meta(
            "group-child", {"state": "active", **metadata}
        )
        start_before_transport(node.app(), listen=(), connect=())
        assert space not in node.sidecar.tailnets
        assert all(op != "membership-init" for op, _ in node.sidecar.calls)
    finally:
        node.close()


@pytest.mark.parametrize("state", ["active", "deleted", "left", "inherited", "missing"])
def test_startup_replays_pending_create_only_for_active_root(tmp_path, state):
    from mobe.core.domain.cells.kinds.org.network.directory import OrgFsDirectoryStore
    from mobe.core.domain.cells.kinds.org.network.state import left_orgs_path
    from mobe.core.app.composition.tailnet import start_before_transport
    from mobe.core.runtime.ports import AuthoritySeed, Op, Scope, TailnetError
    from mobe.core.edge.services.tailnet import receipt_path

    node = LegacyHome(tmp_path)
    try:
        space = "missing" if state == "missing" else node.seed_org("group-pending", [])
        if state == "deleted":
            OrgFsDirectoryStore(node.fs).put_org_meta(
                "group-pending", {"state": "deleted"}
            )
        if state == "inherited":
            OrgFsDirectoryStore(node.fs).put_org_meta(
                "group-pending",
                {
                    "state": "active",
                    "parent": "group-root",
                    "parentSpaceId": "root",
                    "tailnetId": "root",
                },
            )
        if state == "left":
            path = left_orgs_path(node.home)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(["group-pending"]))
        service = node.app()._tailnet_service
        node.sidecar.failures["membership-init"] = "AUTHORITY_UNREACHABLE"
        with pytest.raises(TailnetError, match=".+") as stopped:
            service.create(
                service.bind(Scope(local_scope_id=space)), AuthoritySeed(), Op("create-" + space)
            )
        assert stopped.value.code == "AUTHORITY_UNREACHABLE"
        pending = json.loads(receipt_path(node.home, space).read_text())
        del node.sidecar.failures["membership-init"]
        start_before_transport(node.app(), listen=(), connect=())
        completed = json.loads(receipt_path(node.home, space).read_text())
        if state != "active":
            assert space not in node.sidecar.tailnets
            assert (
                len([op for op, _ in node.sidecar.calls if op == "membership-init"])
                == 1
            )
            return
        assert completed["state"] == "complete"
        assert completed["params"] == pending["params"]
        assert list(node.sidecar.tailnets) == [space]
        assert [p for op, p in node.sidecar.calls if op == "membership-init"] == [
            pending["params"]
        ] * 2
    finally:
        node.close()


@pytest.mark.parametrize("failure", ["skipped", "missing-owner"])
def test_invalid_create_seed_or_receipt_cannot_announce_success(tmp_path, failure):
    from mobe.core.edge.services.tailnet import receipt_path
    from mobe.core.runtime.ports import AuthoritySeed, Op, Scope, TailnetError

    node = LegacyHome(tmp_path)
    try:
        service = node.app()._tailnet_service
        seed = AuthoritySeed()
        if failure == "skipped":
            path = receipt_path(node.home, "root")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"state": "skipped", "params": {"tailnetId": "root"}})
            )
            code = "MEMBERSHIP_NOT_INITIALIZED"
        else:
            seed = AuthoritySeed(
                roster={
                    "other": {
                        "username": "other",
                        "devices": [
                            {
                                "deviceUid": "other-device",
                                "masterPublic": "client",
                                "serverPublic": "server",
                            },
                        ],
                    }
                }
            )
            code = "MEMBER_CONFLICT"
        with pytest.raises(TailnetError) as exc:
            service.create(service.bind(Scope(local_scope_id="root")), seed, Op("create-root"))
        assert exc.value.code == code
        assert all(op == "membership-status" for op, _ in node.sidecar.calls)
    finally:
        node.close()


def test_prepared_input_is_detached_from_mutable_directory_data():
    from mobe.core.runtime.ports import AuthoritySeed, PreparedSpaceImport

    device = {"deviceUid": "dev-a", "clientPublicByServer": {"server": "key-a"}}
    roster = {"owner": {"devices": [device]}}
    diagnostics = {"accepted": ["dev-a"]}
    seed = AuthoritySeed(roster=roster)
    space = PreparedSpaceImport(
        "directory", "group-org", "owner", members=(device,), diagnostics=diagnostics
    )
    device["deviceUid"] = "changed"
    diagnostics["accepted"].clear()
    assert seed.roster["owner"]["devices"][0]["deviceUid"] == "dev-a"
    assert space.members[0]["deviceUid"] == "dev-a"
    assert tuple(space.diagnostics["accepted"]) == ("dev-a",)
    with pytest.raises(TypeError):
        space.members[0]["clientPublicByServer"]["server"] = "changed"
    with pytest.raises(TypeError):
        seed.roster["owner"]["devices"][0]["deviceUid"] = "changed"


@pytest.mark.parametrize(
    "row", [None, {}, {"tailnetId": 17}, {"tailnetId": "a", "members": [None]}]
)
def test_malformed_status_is_not_a_successful_empty_roster(tmp_path, row):
    from mobe.core.edge.services.tailnet import TailnetService
    from mobe.core.runtime.ports import AllLocal, TailnetError

    service = TailnetService(home=tmp_path, rpc=lambda op, params: {"tailnets": [row]})
    with pytest.raises(TailnetError) as exc:
        service.status(AllLocal())
    assert exc.value.code == "INVALID_STATUS"


def test_pending_create_with_committed_table_replays_on_restart(tmp_path, monkeypatch):
    from mobe.core.app.composition.tailnet import start_before_transport
    from mobe.core.edge.services.forwarding.policy import ForwardingSidecarError
    from mobe.core.edge.services.tailnet import receipt_path
    from mobe.core.runtime.ports import AuthoritySeed, Op, Scope, TailnetError

    node = LegacyHome(tmp_path)
    try:
        space = node.seed_org("group-committed", [])
        request = node.sidecar.membership_request
        attempts = []

        def lose_first_reply(op, params, *, timeout=None):
            result = request(op, params, timeout=timeout)
            if op == "membership-init":
                attempts.append(params)
                if len(attempts) == 1:
                    raise ForwardingSidecarError(
                        "Lost reply", code="AUTHORITY_UNREACHABLE"
                    )
            return result

        monkeypatch.setattr(node.sidecar, "membership_request", lose_first_reply)
        service = node.app()._tailnet_service
        with pytest.raises(TailnetError) as lost:
            service.create(
                service.bind(Scope(local_scope_id=space)), AuthoritySeed(), Op("create-" + space)
            )
        assert lost.value.code == "AUTHORITY_UNREACHABLE"
        path = receipt_path(node.home, space)
        assert json.loads(path.read_text())["state"] == "pending"
        store = node.home / "tailnet" / "membership.json"
        store.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "tailnets": node.sidecar.tailnets,
                    "operations": {},
                }
            )
        )
        app = node.app()
        app._require_orgfs_runtime = lambda: SimpleNamespace(
            facade=SimpleNamespace(spaces=node.fs.spaces)
        )
        start_before_transport(app, listen=(), connect=())
        assert json.loads(path.read_text())["state"] == "complete"
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        assert list(node.sidecar.tailnets) == [space]
    finally:
        node.close()
