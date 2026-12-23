"""Agent organization listing requests through the validated daemon dispatcher."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.cell_actor import close_org_cell_actors
from mobe.core.app.application.wiring.services import _WiringServicesMixin
from mobe.core.domain.cells.kinds.org.network import ipc, member_agents
from mobe.core.domain.cells.kinds.org.network.member_agents import listing as listing_service
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import (
    TRANSFER_EXCLUSIONS_RELPATH,
    OrgAgentExclusionStore,
)
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from mobe.kernel import DaemonRequestError
from tests.daemon.org_membership.reads.test_agent_org_labels import (
    AGENT_A,
    AGENT_B,
    OWNER,
    USER_AGENT_ID,
    _agent_obj,
    _app_for_orgs,
    _DirectoryFacade,
)


@pytest.fixture
def listing(tmp_path, monkeypatch):
    user_id = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
    facade = _DirectoryFacade(owner=f"u.{user_id}")
    rows = []
    worker = _agent_obj(AGENT_A, "worker")
    user = _agent_obj(USER_AGENT_ID, USER_AGENT_NAME, user_agent=True)
    app = _app_for_orgs(tmp_path, facade, (worker, user))
    app.user_id = user_id
    app.resolve_cell_runtime = app.current_cell_runtime
    app.agent_org_listing = _WiringServicesMixin.agent_org_listing.__get__(app)
    app._request_org_inventory_refresh = lambda: None
    app.agents.get = lambda name: next(
        (item for item in app.agents.list() if name in (item.actor, item.agent_id, item.uri)), None
    )
    app._agent_cell_registrar = SimpleNamespace(exclusions_changed=lambda _agent_id: None)
    monkeypatch.setattr(ipc, "ipc_org_list", lambda _app, _params: {"orgs": rows})

    def join(space_id, name, *, state="active"):
        org = f"group-{space_id}"
        facade.create_space(org, space_id=space_id)
        facade.update_space_meta(space_id, {"org": org, "kind": "work"})
        facade.mkdir(space_id, "directory")
        facade.write_text(space_id, "directory/org.json", f'{{"state":"{state}"}}')
        rows.append({"org": org, "spaceId": space_id, "name": name, "state": state, "role": "owner"})
        return space_id

    def call(action, name="worker", org=None, *, origin="ipc"):
        params = {"name": name}
        if org is not None:
            params["org"] = org
        return METHOD_REGISTRY.invoke(app, f"agent.org.{action}", params, trusted_message_origin=origin)

    try:
        yield app, join, call, OrgAgentExclusionStore(app.mobe_home)
    finally:
        close_org_cell_actors(app)
        assert app._actor_hosts.shutdown()


ALPHA = "e5de378b-5154-46bf-8ba8-28e20775e1e1"
BETA = "e5de378b-5154-46bf-8ba8-28e20775e1e2"


@pytest.mark.parametrize(("name", "agent_id"), [("worker", AGENT_A), (USER_AGENT_NAME, USER_AGENT_ID)])
def test_list_remove_and_add_are_per_org_and_idempotent(listing, name, agent_id):
    _, join, call, store = listing
    assert call("list", name) == {"agentId": agent_id, "orgs": []}
    join(ALPHA, "Alpha")
    assert call("list", name)["orgs"] == [{"org": "Alpha", "spaceId": ALPHA, "listed": True}]
    removed = call("remove", name, "Alpha")
    assert removed == {"agentId": agent_id, "org": "Alpha", "spaceId": ALPHA, "listed": False, "changed": True}
    assert store.excluded_spaces(agent_id) == {ALPHA}
    saved = store.path.read_bytes()
    assert call("remove", name, ALPHA) == {**removed, "changed": False}
    assert store.path.read_bytes() == saved
    join(BETA, "Beta")
    assert call("list", name)["orgs"] == [
        {"org": "Alpha", "spaceId": ALPHA, "listed": False},
        {"org": "Beta", "spaceId": BETA, "listed": True},
    ]
    added = call("add", name, ALPHA)
    assert added == {**removed, "listed": True}
    assert store.excluded_spaces(agent_id) == set()
    saved = store.path.read_bytes()
    assert call("add", name, "Alpha") == {**added, "changed": False}
    assert store.path.read_bytes() == saved


@pytest.mark.parametrize("action", ["list", "remove", "add"])
@pytest.mark.parametrize(
    ("case", "code", "data"),
    [
        ("missing", "AGENT_NOT_FOUND", None),
        ("remote", "AGENT_NOT_ON_THIS_DEVICE", {"deviceId": "other-device"}),
        ("remote-multiple", "AGENT_NOT_ON_THIS_DEVICE", None),
        ("corrupt", "SERVICE_UNAVAILABLE", {"retryable": True}),
        ("carried", "SERVICE_UNAVAILABLE", {"retryable": True}),
    ],
)
def test_refusals_leave_settings_unchanged(listing, monkeypatch, action, case, code, data):
    app, join, call, store = listing
    join(ALPHA, "Alpha")
    store.exclude(AGENT_B, ALPHA)
    name = "worker"
    if case == "missing":
        name = "missing"
    elif case in ("remote", "remote-multiple"):
        name = "remote"
        targets = [{"targetUri": f"agent:{OWNER}:other-device:{AGENT_B}", "agentId": AGENT_B, "displayName": name}]
        if case == "remote-multiple":
            targets.append({"targetUri": f"agent:{OWNER}:second-device:{AGENT_A}", "agentId": AGENT_A, "displayName": name})
        monkeypatch.setattr(listing_service, "chat_directory_for_app", lambda _app: {"targets": targets})
    elif case == "corrupt":
        store.path.write_bytes(b"invalid settings")
    elif case == "carried":
        carried = Path(app.mobe_home) / "agents" / name / TRANSFER_EXCLUSIONS_RELPATH
        carried.parent.mkdir(parents=True)
        carried.write_text("[]", encoding="utf-8")
    saved = store.path.read_bytes()
    with pytest.raises(DaemonRequestError) as refused:
        call(action, name, None if action == "list" else ALPHA)
    assert (refused.value.code, refused.value.data) == (code, data)
    if case == "remote":
        assert "on device 'other-device'" in str(refused.value)
    if case == "remote-multiple":
        assert "other-device" not in str(refused.value)
        assert "second-device" not in str(refused.value)
    assert store.path.read_bytes() == saved


@pytest.mark.parametrize("action", ["remove", "add"])
def test_unjoined_or_ambiguous_org_is_refused_without_writes(listing, action):
    _, join, call, store = listing
    join(ALPHA, "Team")
    join(BETA, "Team")
    store.exclude(AGENT_B, ALPHA)
    saved = store.path.read_bytes()
    with pytest.raises(DaemonRequestError) as ambiguous:
        call(action, org="Team")
    assert ambiguous.value.code == "INVALID_ARGUMENT"
    assert ambiguous.value.data["candidates"] == [ALPHA, BETA]
    assert store.path.read_bytes() == saved
    with pytest.raises(DaemonRequestError) as unjoined:
        call(action, org="Missing")
    assert unjoined.value.code == "ORG_SPACE_NOT_JOINED"
    assert store.path.read_bytes() == saved
    assert call(action, org=ALPHA)["spaceId"] == ALPHA


def test_nameless_organization_uses_its_displayed_slug_as_a_selector(listing):
    _, join, call, store = listing
    slug = f"group-{ALPHA}"
    join(ALPHA, None)
    assert call("list")["orgs"] == [{"org": slug, "spaceId": ALPHA, "listed": True}]
    assert call("remove", org=slug)["spaceId"] == ALPHA
    assert store.excluded_spaces(AGENT_A) == {ALPHA}
    assert call("add", org=slug)["changed"] is True

    join(BETA, slug)
    saved = store.path.read_bytes()
    with pytest.raises(DaemonRequestError) as ambiguous:
        call("remove", org=slug)
    assert (ambiguous.value.code, ambiguous.value.data) == ("INVALID_ARGUMENT", {"candidates": [ALPHA, BETA]})
    assert store.path.read_bytes() == saved
    assert call("remove", org=ALPHA)["spaceId"] == ALPHA


@pytest.mark.parametrize("action", ["list", "remove", "add"])
@pytest.mark.parametrize("failure", ["runtime", "membership", "unavailable", "oserror"])
def test_missing_local_agent_reports_directory_failure_without_leaking_details(listing, monkeypatch, action, failure):
    app, join, call, store = listing
    join(ALPHA, "Alpha")
    store.exclude(AGENT_B, ALPHA)
    saved = store.path.read_bytes()
    if failure == "runtime":
        def unavailable_runtime():
            raise OrgFsError("unavailable", {"message": "private owner and device"})

        monkeypatch.setattr(app, "_require_orgfs_runtime", unavailable_runtime)
    elif failure == "membership":
        def unavailable_membership(_app, _params):
            raise DaemonRequestError("SERVICE_UNAVAILABLE", "private owner and device")

        monkeypatch.setattr(ipc, "ipc_org_list", unavailable_membership)
    elif failure == "unavailable":
        monkeypatch.setattr(listing_service, "chat_directory_for_app", lambda _app: {
            "targets": [], "orgDirectoryStatus": {f"group-{ALPHA}": "unavailable"},
        })
    else:
        def unreadable_directory(_app):
            raise OSError("private owner and device")

        monkeypatch.setattr(listing_service, "chat_directory_for_app", unreadable_directory)
    with pytest.raises(DaemonRequestError) as refused:
        call(action, "missing", None if action == "list" else ALPHA)
    assert (refused.value.code, refused.value.data) == ("SERVICE_UNAVAILABLE", {"retryable": True})
    assert "private owner and device" not in str(refused.value)
    assert store.path.read_bytes() == saved


def test_missing_local_agent_without_memberships_does_not_require_a_directory(listing, monkeypatch):
    app, _, call, _ = listing

    def unexpected_directory_read():
        pytest.fail("no joined organizations need a directory read")

    monkeypatch.setattr(app, "_require_orgfs_runtime", unexpected_directory_read)
    with pytest.raises(DaemonRequestError) as refused:
        call("list", "missing")
    assert (refused.value.code, refused.value.data) == ("AGENT_NOT_FOUND", None)


def test_remote_agent_match_survives_another_organizations_io_error(listing, monkeypatch):
    app, join, call, _ = listing
    join(ALPHA, "Alpha")
    join(BETA, "Beta")
    runtime = app._require_orgfs_runtime()
    facade = runtime.facade
    facade.active_users.add(OWNER)
    remote = f"agent:{OWNER}:other-device:{AGENT_B}"
    monkeypatch.setattr(member_agents, "devices_for_app", lambda _app, _org: [
        SimpleNamespace(owner=OWNER, device_id="other-device"),
    ])

    def inventories(_directory, space, _members):
        if space.space_id == ALPHA:
            raise OSError("the first organization cannot be read")
        return {(OWNER, "other-device"): [{
            "agentId": AGENT_B, "agent": remote, "name": "remote", "owner": OWNER, "deviceId": "other-device",
        }]}, False

    monkeypatch.setattr(member_agents.MemberAgentDirectory, "_inventories", inventories)
    with pytest.raises(DaemonRequestError) as found:
        call("list", "remote")
    assert (found.value.code, found.value.data) == ("AGENT_NOT_ON_THIS_DEVICE", {"deviceId": "other-device"})
    with pytest.raises(OSError):
        member_agents.chat_directory_for_app(app)


def test_local_agent_wins_over_a_remote_namesake(listing, monkeypatch):
    _, join, call, store = listing
    join(ALPHA, "Alpha")
    monkeypatch.setattr(listing_service, "chat_directory_for_app", lambda _app: {
        "targets": [{"targetUri": f"agent:{OWNER}:other-device:{AGENT_B}", "agentId": AGENT_B, "displayName": "worker"}],
    })
    store.exclude(AGENT_B, ALPHA)
    assert call("list")["agentId"] == AGENT_A
    for action, listed in (("remove", False), ("add", True)):
        result = call(action, org=ALPHA)
        assert (result["agentId"], result["listed"], result["changed"]) == (AGENT_A, listed, True)
        assert store.excluded_spaces(AGENT_A) == (set() if listed else {ALPHA})
        assert store.excluded_spaces(AGENT_B) == {ALPHA}


def test_changed_listing_requests_refresh_only_after_save(listing, monkeypatch):
    app, join, call, store = listing
    join(ALPHA, "Alpha")
    refreshes = []

    def fail_to_submit():
        refreshes.append(store.excluded_spaces(AGENT_A))
        raise RuntimeError("publication queue unavailable")

    monkeypatch.setattr(app, "_request_org_inventory_refresh", fail_to_submit)
    assert call("remove", org=ALPHA)["changed"] is True
    assert call("remove", org=ALPHA)["changed"] is False
    assert call("add", org=ALPHA)["changed"] is True
    assert call("add", org=ALPHA)["changed"] is False
    assert refreshes == [{ALPHA}, set()]


@pytest.mark.parametrize("action", ["list", "remove", "add"])
def test_listing_is_local_and_excludes_inactive_memberships(listing, action):
    _, join, call, store = listing
    join(ALPHA, "Dormant", state="deleted")
    store.exclude(AGENT_B, ALPHA)
    saved = store.path.read_bytes()
    selector = None if action == "list" else ALPHA
    with pytest.raises(DaemonRequestError) as refused:
        call(action, org=selector, origin="message")
    assert refused.value.code == "LOCAL_OPERATOR_REQUIRED"
    assert store.path.read_bytes() == saved
    if action == "list":
        assert call(action) == {"agentId": AGENT_A, "orgs": []}
    else:
        with pytest.raises(DaemonRequestError) as inactive:
            call(action, org=selector)
        assert inactive.value.code == "ORG_SPACE_NOT_JOINED"
    assert store.path.read_bytes() == saved
