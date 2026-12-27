from __future__ import annotations

import errno
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

from jsonschema import Draft202012Validator
import pytest

from mobe.core.app.actor_custody import ActorHostCustody
from mobe.core.domain.cells.kinds.org.cell_actor.actor import OrgCellActor
from mobe.core.domain.cells.kinds.org.network.ipc import (
    claim_and_create_default_org,
    ipc_org_create,
    ipc_org_list,
    ipc_org_repair,
)
from mobe.core.domain.cells.kinds.org.network.state import begin_org_create, org_create_intent, update_org_create
from mobe.core.edge.adapters.storage.replicated_spaces import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.core.edge.api.request_catalog.org.network_specs import ORG_REPAIR_SPEC
from mobe.identity import ORG_META_DOC
from mobe.kernel import DaemonRequestError, ipc_errors
from tests.support.actor_hosts import module_actor_host_registry

from .support import FakeOrgRegistryBackend, IsolatedOrgApp


SPACE_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SPACE_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def test_isolated_create_uses_requested_uuid_and_directory_application_name(
    tmp_path: Path,
) -> None:
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        created = ipc_org_create(
            app,
            {"name": "  星图 / group-acl  ", "spaceId": SPACE_A},
        )

        assert created["org"] == f"group-{SPACE_A}"
        assert created["spaceId"] == SPACE_A
        assert created["name"] == "星图 / group-acl"
        assert app._runtime.facade.space_meta(SPACE_A)["orgName"] == "星图 / group-acl"
        assert {space.name for space in app._runtime.facade.spaces()} == {
            f"group-{SPACE_A}",
            f"{f"group-{SPACE_A}"}-acl",
        }
        assert ipc_org_list(app, {})["orgs"][0]["name"] == "星图 / group-acl"
    finally:
        app.close()


def test_direct_service_create_reuses_uuid_from_canonical_directory_key(tmp_path: Path) -> None:
    from .test_org_uuid_claim import _direct_service

    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        service = _direct_service(app)
        created = service.create(f"group-{SPACE_A}", initial_name="星图")

        assert created["spaceId"] == SPACE_A
        assert created["org"] == f"group-{SPACE_A}"
        assert created["name"] == "星图"
    finally:
        app.close()


def test_same_display_name_with_different_ids_creates_distinct_orgs(tmp_path: Path) -> None:
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        first = ipc_org_create(app, {"name": "同名组织", "spaceId": SPACE_A})
        second = ipc_org_create(app, {"name": "同名组织", "spaceId": SPACE_B})

        assert first["org"] != second["org"]
        assert first["spaceId"] == SPACE_A
        assert second["spaceId"] == SPACE_B
        assert [(row["spaceId"], row["name"]) for row in ipc_org_list(app, {})["orgs"]] == [
            (SPACE_A, "同名组织"),
            (SPACE_B, "同名组织"),
        ]
    finally:
        app.close()


def test_retry_after_claim_response_loss_resumes_id_and_never_overwrites_renamed_meta(
    tmp_path: Path,
) -> None:
    registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError) as ambiguous:
            ipc_org_create(app, {"name": "初始名字", "spaceId": SPACE_A})
        assert ambiguous.value.code == "unavailable"
        intent = org_create_intent(app.mobe_home, f"group-{SPACE_A}")
        assert intent is not None
        assert intent["directorySpaceId"] == SPACE_A
        assert intent["initialName"] == "初始名字"

        resumed = ipc_org_create(app, {"name": "初始名字", "spaceId": SPACE_A})
        assert resumed["spaceId"] == SPACE_A
        assert resumed["name"] == "初始名字"
        app._runtime.facade.update_space_meta(SPACE_A, {"orgName": "改名后的组织"})

        replayed = ipc_org_create(app, {"name": "初始名字", "spaceId": SPACE_A})
        assert replayed["name"] == "改名后的组织"
        assert app._runtime.facade.space_meta(SPACE_A)["orgName"] == "改名后的组织"
        assert [call["org_id"] for call in registry.calls] == [SPACE_A, SPACE_A]
    finally:
        app.close()


def test_pending_intent_rejects_name_change_without_reclaim_or_allocation(tmp_path: Path) -> None:
    registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError):
            ipc_org_create(app, {"name": "初始名字", "spaceId": SPACE_A})
        with pytest.raises(DaemonRequestError) as changed:
            ipc_org_create(app, {"name": "另一个名字", "spaceId": SPACE_A})

        assert changed.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert len(registry.calls) == 1
        assert app.space_ids() == set()
        intent = org_create_intent(app.mobe_home, f"group-{SPACE_A}")
        assert intent is not None
        assert intent["initialName"] == "初始名字"
    finally:
        app.close()


def _restart_with_unreadable_space(app, monkeypatch, space_id):
    meta = None if space_id is None else app.state_dir / "orgfs" / "spaces" / space_id / "meta.delta"
    app._runtime.close()
    read_bytes = Path.read_bytes

    def fail_meta_read(path):
        if path == meta:
            raise OSError(errno.EIO, "injected space read failure", path)
        return read_bytes(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", fail_meta_read)
        app._runtime = OrgFsRuntime(
            app.state_dir, node_id=app.node_id, author=f"user:{app.owner}", logger=app._log,
            actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
        )


@pytest.mark.parametrize("mode", ["claimed", "unclaimed-fixture", "default", "direct-claim", "direct-default", "legacy"])
def test_new_org_create_with_an_unrelated_refused_space(tmp_path, monkeypatch, mode):
    from .test_org_uuid_claim import _direct_service

    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(
        tmp_path, node_id="node-a", registry_claim=registry if mode == "claimed" else None,
        isolated_unclaimed_fixture=mode == "unclaimed-fixture",
    )
    try:
        unrelated = app._runtime.facade.create_space("unrelated")
        root = app.state_dir / "orgfs" / "spaces"
        before = sorted(root.iterdir())
        _restart_with_unreadable_space(app, monkeypatch, unrelated.space_id)
        fs = app._runtime.facade
        assert fs.has_refused_space(unrelated.space_id)
        org = f"group-{SPACE_A}"
        if mode == "legacy":
            with pytest.raises(OrgFsError) as error:
                _direct_service(app).create("group-new", initial_name="new")
            assert error.value.code == "unavailable"
            assert sorted(root.iterdir()) == before
            assert org_create_intent(app.mobe_home, "group-new") is None
            return
        if mode == "default":
            outcome = claim_and_create_default_org(app, "new", registry_claim=registry)
            assert outcome.status == "created"
            created = outcome.created
        elif mode == "direct-claim":
            created = _direct_service(app, registry_claim=registry).create(org, initial_name="new")
        elif mode == "direct-default":
            from mobe.core.domain.cells.kinds.org.network.create.claim import create_default_org

            outcome = create_default_org(_direct_service(app), org, registry_claim=registry, initial_name="new")
            assert outcome.status == "created"
            created = outcome.created
        else:
            created = ipc_org_create(app, {"name": "new", "spaceId": SPACE_A})
        assert created is not None
        assert created["name"] == "new"
        directory_id, acl_id = created["spaceId"], created["aclSpaceId"]
        assert fs.space_meta(directory_id)["aclSpaceId"] == acl_id
        assert json.loads(fs.read_text(directory_id, ORG_META_DOC)[0])["state"] == "active"
        assert app.space_ids() == {directory_id, acl_id}
        assert {path.name for path in root.iterdir()} == {directory_id, acl_id, unrelated.space_id}
        assert org_create_intent(app.mobe_home, created["org"]) is None
        assert fs.has_refused_space(unrelated.space_id)
    finally:
        app.close()


@pytest.mark.parametrize("operation", ["create", "preview", "apply", "resume", "resume-known"])
def test_org_keeps_a_refused_acl_space(tmp_path, monkeypatch, operation):
    app = IsolatedOrgApp(
        tmp_path, node_id="node-a", registry_claim=FakeOrgRegistryBackend(), isolated_unclaimed_fixture=True,
    )
    try:
        params = {"name": "test org", "spaceId": SPACE_A}
        created = ipc_org_create(app, params)
        org, directory_id, acl_id = created["org"], created["spaceId"], created["aclSpaceId"]
        fs = app._runtime.facade
        root = app.state_dir / "orgfs" / "spaces"
        acl_path = root / acl_id / "meta.delta"
        expected_binding = acl_id
        if operation.startswith("resume"):
            expected_binding = ""
            fs.update_space_meta(directory_id, {"aclSpaceId": expected_binding})
            begin_org_create(
                app.mobe_home, org=org, node_id=app.node_id, owner=f"user:{app.owner}",
                started_at=fs.space_meta(acl_id)["createdAt"], directory_space_id=directory_id,
                claim_op="ordinary", initial_name=params["name"],
            )
            if operation == "resume-known":
                update_org_create(app.mobe_home, org, acl_space_id=acl_id)
        intent = org_create_intent(app.mobe_home, org)
        original = acl_path.read_bytes()
        directory_meta = fs.read_text(directory_id, ORG_META_DOC)
        paths = sorted(root.iterdir())
        _restart_with_unreadable_space(app, monkeypatch, acl_id)
        if operation in {"preview", "apply"}:
            with pytest.raises(DaemonRequestError) as error:
                ipc_org_repair(app, {"org": org, "apply": operation == "apply"})
            assert error.value.code == "unavailable"
            assert error.value.data["spaceId"] == acl_id
            assert str(root) not in str(error.value)
        else:
            with pytest.raises(DaemonRequestError) as error:
                ipc_org_create(app, params)
            if operation.startswith("resume"):
                assert error.value.code == ipc_errors.SUBMIT_OUTCOME_UNKNOWN
                assert error.value.data == {"commitState": "saved"}
                assert "was saved, but creation did not finish (unavailable: " in str(error.value)
            else:
                assert error.value.code == "unavailable"
                assert error.value.data["spaceId"] == acl_id
            assert str(root) not in str(error.value)
        assert sorted(root.iterdir()) == paths
        assert acl_path.read_bytes() == original
        assert app._runtime.facade.read_text(directory_id, ORG_META_DOC) == directory_meta
        assert app._runtime.facade.space_meta(directory_id)["aclSpaceId"] == expected_binding
        assert org_create_intent(app.mobe_home, org) == intent
    finally:
        app.close()


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
def test_global_repair_skips_a_refused_acl_and_continues(tmp_path, monkeypatch, apply):
    app = IsolatedOrgApp(tmp_path, node_id="node-a", isolated_unclaimed_fixture=True)
    try:
        refused = ipc_org_create(app, {"name": "refused org", "spaceId": SPACE_A})
        fs = app._runtime.facade
        directory = fs.create_space(f"group-{SPACE_B}", space_id=SPACE_B)
        acl = fs.create_space(f"group-{SPACE_B}-acl")
        fs.update_space_meta(directory.space_id, {"aclSpaceId": acl.space_id})
        unbound = fs.create_space("group-unbound")
        refused_meta = fs.read_text(SPACE_A, ORG_META_DOC)
        root = app.state_dir / "orgfs" / "spaces"
        refused_bytes = (root / refused["aclSpaceId"] / "meta.delta").read_bytes()
        _restart_with_unreadable_space(app, monkeypatch, refused["aclSpaceId"])

        result = ipc_org_repair(app, {"apply": apply})

        Draft202012Validator(ORG_REPAIR_SPEC.result_schema).validate(result)
        assert result["apply"] is apply
        assert result["candidates"] == [
            {"org": refused["org"], "spaceId": SPACE_A, "reason": "refused-acl-space", "repairable": False},
            {"org": directory.name, "spaceId": SPACE_B, "reason": "missing-acl-policy", "repairable": True},
            {"org": unbound.name, "spaceId": unbound.space_id, "reason": "acl-recovery-unavailable", "repairable": False},
        ]
        fs = app._runtime.facade
        if apply:
            assert [(row["spaceId"], row["aclSpaceId"]) for row in result["repaired"]] == [(SPACE_B, acl.space_id)]
            assert json.loads(fs.read_text(SPACE_B, ORG_META_DOC)[0])["state"] == "active"
        else:
            assert result["repaired"] == []
            with pytest.raises(OrgFsError) as missing:
                fs.read_text(SPACE_B, ORG_META_DOC)
            assert missing.value.code == "unknown-doc"
        assert fs.read_text(SPACE_A, ORG_META_DOC) == refused_meta
        assert fs.space_meta(SPACE_A)["aclSpaceId"] == refused["aclSpaceId"]
        assert (root / refused["aclSpaceId"] / "meta.delta").read_bytes() == refused_bytes
        assert {path.name for path in root.iterdir()} == {
            SPACE_A, SPACE_B, refused["aclSpaceId"], acl.space_id, unbound.space_id,
        }
        assert org_create_intent(app.mobe_home, unbound.name) is None
    finally:
        app.close()


@pytest.mark.parametrize("default", [False, True], ids=["ordinary", "default"])
def test_retry_after_registry_outage_ignores_an_unrelated_refusal(tmp_path, monkeypatch, default):
    registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        unrelated = app._runtime.facade.create_space("unrelated")
        root = app.state_dir / "orgfs" / "spaces"
        before = set(root.iterdir())
        _restart_with_unreadable_space(app, monkeypatch, unrelated.space_id)

        def create():
            if default:
                return claim_and_create_default_org(app, "new").created
            return ipc_org_create(app, {"name": "new", "spaceId": SPACE_A})

        with pytest.raises(DaemonRequestError):
            create()
        assert set(root.iterdir()) == before
        result = create()
        assert result is not None
        directory_id, acl_id = result["spaceId"], result["aclSpaceId"]
        assert app.space_ids() == {directory_id, acl_id}
        assert app._runtime.facade.space_meta(directory_id)["aclSpaceId"] == acl_id
        assert {path.name for path in root.iterdir()} == {unrelated.space_id, directory_id, acl_id}
        assert org_create_intent(app.mobe_home, result["org"]) is None
    finally:
        app.close()


@pytest.mark.parametrize("apply", [False, True])
def test_named_and_global_repair_skip_an_unbound_directory_without_writing_an_intent(tmp_path, monkeypatch, apply):
    app = IsolatedOrgApp(tmp_path, node_id="node-a", isolated_unclaimed_fixture=True)
    try:
        fs = app._runtime.facade
        directory = fs.create_space(f"group-{SPACE_A}", space_id=SPACE_A)
        acl = fs.create_space(f"group-{SPACE_A}-acl")
        _restart_with_unreadable_space(app, monkeypatch, acl.space_id)
        root = app.state_dir / "orgfs" / "spaces"
        before = set(root.iterdir())
        expected = [{"org": directory.name, "spaceId": SPACE_A, "reason": "acl-recovery-unavailable", "repairable": False}]
        try:
            named = ipc_org_repair(app, {"org": directory.name, "apply": apply})
            global_result = ipc_org_repair(app, {"apply": apply})
            assert named["candidates"] == global_result["candidates"] == expected
            assert named["repaired"] == global_result["repaired"] == []
        finally:
            assert org_create_intent(app.mobe_home, directory.name) is None
            assert set(root.iterdir()) == before
    finally:
        app.close()


def test_sub_org_create_and_repair_identify_a_refused_parent(tmp_path, monkeypatch):
    app = IsolatedOrgApp(tmp_path, node_id="node-a", isolated_unclaimed_fixture=True)
    try:
        parent = ipc_org_create(app, {"name": "parent", "spaceId": SPACE_A})
        params = {"name": "child", "spaceId": SPACE_B, "parent": parent["org"]}
        child = ipc_org_create(app, params)
        app._runtime.facade.remove(child["aclSpaceId"], "policy/role-grants.json")
        _restart_with_unreadable_space(app, monkeypatch, SPACE_A)
        candidate, = ipc_org_repair(app, {"org": child["org"]})["candidates"]
        assert candidate["repairable"] is False
        assert "unavailable" in candidate["error"]
        assert " is missing" not in candidate["error"]
        with pytest.raises(DaemonRequestError, match="unavailable"):
            ipc_org_create(app, {**params, "spaceId": "cccccccc-cccc-4ccc-8ccc-cccccccccccc"})
    finally:
        app.close()


def test_create_by_legacy_name_does_not_replace_a_refused_directory(tmp_path, monkeypatch):
    from .test_org_uuid_claim import _direct_service

    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=None, isolated_unclaimed_fixture=True)
    try:
        service = _direct_service(app)
        org = "group-test"
        created = service.create(org)
        root = app.state_dir / "orgfs" / "spaces"
        meta = root / created["spaceId"] / "meta.delta"
        paths = sorted(root.iterdir())
        app._runtime.close()
        read_bytes = Path.read_bytes

        def fail_directory_read(path):
            if path == meta:
                raise OSError(errno.EIO, "injected directory read failure", path)
            return read_bytes(path)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", fail_directory_read)
            app._runtime = OrgFsRuntime(
                app.state_dir, node_id=app.node_id, author=f"user:{app.owner}", logger=app._log,
                actor_host_factory=lambda: ActorHostCustody(owner="orgfs", fallback=module_actor_host_registry),
            )
        with pytest.raises(OrgFsError) as error:
            _direct_service(app).create(org)
        assert error.value.code == "unavailable"
        assert sorted(root.iterdir()) == paths
        assert org_create_intent(app.mobe_home, org) is None
    finally:
        app.close()


def test_requested_id_does_not_claim_unrelated_or_misbinding_spaces(tmp_path: Path) -> None:
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        unrelated = app._runtime.facade.create_space("ordinary-documents", space_id=SPACE_A)
        with pytest.raises(DaemonRequestError) as foreign:
            ipc_org_create(app, {"name": "星图", "spaceId": SPACE_A})
        assert foreign.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert app._runtime.facade.space_meta(SPACE_A).get("orgName") is None

        squatter_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        app._runtime.facade.create_space(f"group-{SPACE_B}", space_id=squatter_id)
        created = ipc_org_create(app, {"name": "星图", "spaceId": SPACE_B})

        assert created["spaceId"] == SPACE_B
        assert created["name"] == "星图"
        assert app._runtime.facade.space_meta(squatter_id).get("orgName") is None
        assert app._runtime.facade.space_meta(squatter_id).get("aclSpaceId") is None
        assert unrelated.space_id == SPACE_A
    finally:
        app.close()


def test_default_claim_response_loss_recovers_pending_id_and_original_name(
    tmp_path: Path,
) -> None:
    registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError):
            claim_and_create_default_org(app, "小星的个人组织")
        intents_path = app.mobe_home / "state/org/create-intents.json"
        intents = json.loads(intents_path.read_text(encoding="utf-8"))
        assert len(intents) == 1
        pending_org, pending = next(iter(intents.items()))
        reserved_id = pending["directorySpaceId"]

        recovered = claim_and_create_default_org(app, "改名后的用户名的个人组织")

        assert recovered.status == "created"
        assert recovered.org_id == reserved_id
        assert recovered.created is not None
        assert recovered.created["org"] == pending_org
        assert recovered.created["name"] == "小星的个人组织"
        assert [call["org_id"] for call in registry.calls] == [reserved_id, reserved_id]
    finally:
        app.close()


def test_list_uses_null_for_a_partial_row_without_application_name(tmp_path: Path) -> None:
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        created = ipc_org_create(app, {"name": "星图", "spaceId": SPACE_A})
        app._runtime.facade.update_space_meta(SPACE_A, {"orgName": None})
        row = ipc_org_list(app, {})["orgs"][0]
        assert row["spaceId"] == created["spaceId"]
        assert row["name"] is None
        assert json.loads(app._runtime.facade.read_text(SPACE_A, ORG_META_DOC)[0])["state"] == "active"
    finally:
        app.close()


@pytest.mark.parametrize(
    "params",
    [
        {"org": "group-legacy", "name": "星图", "spaceId": SPACE_A},
        {"name": "星图"},
        {"spaceId": SPACE_A},
        {"name": "", "spaceId": SPACE_A},
        {"name": "bad\nname", "spaceId": SPACE_A},
        {"name": "星图", "spaceId": "not-a-uuid"},
        {"name": "星图", "spaceId": SPACE_A, "parent": "not-an-id"},
    ],
)
def test_create_rejects_legacy_missing_and_invalid_params_before_writes(
    tmp_path: Path, params: dict[str, str]
) -> None:
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        with pytest.raises(DaemonRequestError) as raised:
            ipc_org_create(app, params)
        assert raised.value.code == "INVALID_ARGUMENT"
        assert app.space_ids() == set()
        assert not (app.mobe_home / "state/org/create-intents.json").exists()
    finally:
        app.close()


def test_org_rename_dispatches_inside_turn_after_writable_and_space_checks(monkeypatch) -> None:
    actor = OrgCellActor.__new__(OrgCellActor)
    actor._org = f"group-{SPACE_A}"
    events = []
    service = object()
    actor._service_factory = lambda: events.append("service") or service
    actor._require_writable = lambda *, target_space_id: events.append("writable") or SimpleNamespace(space_id=target_space_id)
    actor._dispatch = lambda operation: events.append("dispatch") or operation()

    module = ModuleType("mobe.core.domain.cells.kinds.org.network.rename")

    def rename_org(actual_service, actual_org, actual_space_id, actual_name):
        events.append(("rename", actual_service, actual_org, actual_space_id, actual_name))
        return {"spaceId": actual_space_id, "name": actual_name}

    module.rename_org = rename_org
    monkeypatch.setitem(sys.modules, module.__name__, module)

    assert actor.org_rename(SPACE_A, "新名字") == {"spaceId": SPACE_A, "name": "新名字"}
    assert events == [
        "dispatch",
        "writable",
        "service",
        ("rename", service, actor._org, SPACE_A, "新名字"),
    ]


def test_org_rename_rejects_a_snapshot_for_another_space_before_calling_rename(monkeypatch) -> None:
    actor = OrgCellActor.__new__(OrgCellActor)
    actor._org = f"group-{SPACE_A}"
    actor._service_factory = lambda: object()
    actor._require_writable = lambda *, target_space_id: SimpleNamespace(space_id=SPACE_B)
    actor._dispatch = lambda operation: operation()
    module = ModuleType("mobe.core.domain.cells.kinds.org.network.rename")
    module.rename_org = lambda *_args: (_ for _ in ()).throw(AssertionError("must not be called"))
    monkeypatch.setitem(sys.modules, module.__name__, module)

    try:
        actor.org_rename(SPACE_A, "新名字")
    except Exception as error:
        assert getattr(error, "code", None) == ipc_errors.INVALID_ARGUMENT
    else:
        raise AssertionError("mismatched snapshot space was accepted")
