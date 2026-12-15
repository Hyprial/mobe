from __future__ import annotations

import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.cell_actor.actor import OrgCellActor
from mobe.core.domain.cells.kinds.org.network.ipc import (
    claim_and_create_default_org,
    ipc_org_create,
    ipc_org_list,
)
from mobe.core.domain.cells.kinds.org.network.state import org_create_intent
from mobe.identity import ORG_META_DOC
from mobe.kernel import DaemonRequestError, ipc_errors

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
