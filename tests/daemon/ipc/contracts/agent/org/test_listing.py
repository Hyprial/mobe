"""Agent organization listing requests through the validated daemon dispatcher."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from mobe.core.domain.cells.kinds.org.cell_actor import close_org_cell_actors
from mobe.core.app.application.wiring.services import _WiringServicesMixin
from mobe.core.app.composition.views import AgentDirectoryFacade
from mobe.core.domain.cells.kinds.org.membership.context import for_app, settings
from mobe.core.domain.cells.kinds.org.membership.context.settings import write_current
from mobe.core.domain.cells.kinds.org.network import ipc, member_agents
from mobe.core.domain.cells.kinds.org.network.member_agents import exclusions
from mobe.core.domain.cells.kinds.org.network.member_agents import listing as listing_service
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
from mobe.core.domain.cells.kinds.org.network.member_agents.exclusions import (
    TRANSFER_EXCLUSIONS_RELPATH,
    OrgAgentExclusionStore,
)
from mobe.core.domain.cells.user_agent import USER_AGENT_NAME
from mobe.identity import AgentRegistry, DestroyPlan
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
    app.agents.find_destroy_plan = lambda _name: None
    app.agents.directory_registration = lambda key: nullcontext(app.agents.get(key))
    app._agent_cell_registrar = SimpleNamespace(exclusions_changed=lambda _agent_id: None)
    monkeypatch.setattr(ipc, "ipc_org_list", lambda _app, _params: {"orgs": rows})

    def join(space_id, name, *, state="active"):
        org = f"group-{space_id}"
        facade.create_space(org, space_id=space_id)
        facade.update_space_meta(space_id, {"org": org, "kind": "work"})
        facade.mkdir(space_id, "directory")
        facade.write_text(space_id, "directory/org.json", f'{{"state":"{state}"}}')
        rows.append({"org": org, "spaceId": space_id, "name": name, "state": state, "role": "owner", "devices": 1})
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


def selection_revision(app):
    result = METHOD_REGISTRY.invoke(app, "org.list", {"includeSelectionRevision": True}, trusted_message_origin="ipc")
    return result["selectionRevision"]


def managed_add(app, *, space_id=ALPHA, org_id=f"group-{ALPHA}", name=None, agent_id=AGENT_A, revision=None):
    params = {
        "name": app.agents.get("worker").uri if name is None else name,
        "org": space_id,
        "management": {
            "orgId": org_id, "agentId": agent_id,
            "selectionRevision": selection_revision(app) if revision is None else revision,
        },
    }
    return METHOD_REGISTRY.invoke(app, "agent.org.add", params, trusted_message_origin="ipc")


@pytest.mark.parametrize("phase", ["before_lookup", "before_write"])
def test_unreadable_selection_blocks_management_without_writing(listing, monkeypatch, phase):
    app, join, call, store = listing
    join(ALPHA, "Team")
    call("remove", org=ALPHA)
    saved = store.path.read_bytes()
    current = Path(app.mobe_home) / "state" / "org" / "current.json"
    current.parent.mkdir(parents=True, exist_ok=True)
    revision = selection_revision(app)
    if phase == "before_lookup":
        current.write_text("invalid", encoding="utf-8")
    else:
        read = OrgAgentExclusionStore._load_locked

        def fail_before_write(self):
            entries = read(self)
            current.write_text("invalid", encoding="utf-8")
            return entries

        monkeypatch.setattr(OrgAgentExclusionStore, "_load_locked", fail_before_write)
    with pytest.raises(DaemonRequestError) as refused:
        managed_add(app, revision=revision)
    assert refused.value.code == "SERVICE_UNAVAILABLE"
    assert refused.value.data == {"retryable": True}
    assert saved == store.path.read_bytes()


def test_owner_management_requires_original_space_and_local_registration(listing):
    app, join, call, store = listing
    join(ALPHA, "Team")
    join(BETA, "Team")
    call("remove", org=ALPHA)
    call("remove", org=BETA)
    assert managed_add(app) == {
        "org": "Team", "spaceId": ALPHA, "agentId": AGENT_A, "changed": True, "listed": True,
    }
    assert not managed_add(app)["changed"]
    assert store.excluded_spaces(AGENT_A) == {BETA}


@pytest.mark.parametrize("params", [
    {"space_id": "Team"}, {"space_id": BETA}, {"org_id": f"group-{BETA}"},
    {"name": "worker"}, {"agent_id": AGENT_B},
])
def test_management_rejects_mismatched_identifiers_even_for_an_owner(listing, params):
    app, join, call, store = listing
    join(ALPHA, "Team")
    join(BETA, "Other")
    call("remove", org=ALPHA)
    call("remove", org=BETA)
    saved = store.path.read_bytes()
    with pytest.raises(DaemonRequestError) as failure:
        managed_add(app, **params)
    assert failure.value.code == "CALLER_NOT_AUTHORIZED"
    assert saved == store.path.read_bytes()


def test_management_cannot_add_an_internal_identity_or_change_settings_by_removal(listing):
    app, join, call, store = listing
    join(ALPHA, "Team")
    call("remove", USER_AGENT_NAME, ALPHA)
    with pytest.raises(DaemonRequestError) as refused:
        managed_add(app, name=app.agents.get(USER_AGENT_NAME).uri, agent_id=USER_AGENT_ID)
    assert refused.value.code == "CALLER_NOT_AUTHORIZED"
    assert store.excluded_spaces(USER_AGENT_ID) == {ALPHA}
    with pytest.raises(DaemonRequestError) as invalid:
        METHOD_REGISTRY.invoke(app, "agent.org.remove", {
            "name": app.agents.get("worker").uri, "org": ALPHA,
            "management": {"orgId": f"group-{ALPHA}", "agentId": AGENT_A},
        }, trusted_message_origin="ipc")
    assert invalid.value.code == "INVALID_ARGUMENT"
    assert store.excluded_spaces(AGENT_A) == set()


def test_member_can_still_manage_their_own_listing_only_from_settings(listing):
    app, join, call, store = listing
    join(ALPHA, "Team")
    call("remove", org=ALPHA)
    listing_now = ipc.ipc_org_list(app, {})
    listing_now["orgs"][0]["role"] = "member"
    with pytest.raises(DaemonRequestError) as refused:
        managed_add(app)
    assert refused.value.code == "CALLER_NOT_AUTHORIZED"
    assert store.excluded_spaces(AGENT_A) == {ALPHA}
    assert call("add", org=ALPHA)["changed"]


@pytest.mark.parametrize("change", ["owner", "device", "recreated", "missing", "destroying", "membership",
                                    "switched", "carried", "deleted", "unreadable", "inactive"])
def test_management_rechecks_under_the_exclusion_write_lock(listing, monkeypatch, change):
    app, join, call, store = listing
    join(ALPHA, "Team")
    join(BETA, "Team")
    call("remove", org=ALPHA)
    saved = store.path.read_bytes()
    worker = app.agents.get("worker")
    read = OrgAgentExclusionStore._load_locked
    reads = []

    def change_before_commit(self):
        entries = read(self)
        reads.append(True)
        if change == "owner":
            app.owner = "other@example.test"
        elif change == "device":
            app.node_id = "other-device"
        elif change == "recreated":
            app.agents.get = lambda _key: _agent_obj(AGENT_B, "worker")
        elif change == "missing":
            app.agents.get = lambda _key: None
        elif change == "destroying":
            app.agents.find_destroy_plan = lambda name: object() if name == AGENT_A else None
        elif change == "membership":
            app.user_id = "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb"
        elif change == "switched":
            write_current(app.mobe_home, f"group-{BETA}")
        elif change in ("deleted", "unreadable", "inactive"):
            state = '{"state":"' + change + '"}' if change != "unreadable" else "broken"
            app._require_orgfs_runtime().facade.write_text(ALPHA, "directory/org.json", state)
        elif change == "carried":
            carried = Path(app.mobe_home) / "agents" / worker.actor / TRANSFER_EXCLUSIONS_RELPATH
            carried.parent.mkdir(parents=True)
            carried.write_text("[]", encoding="utf-8")
        return entries

    monkeypatch.setattr(OrgAgentExclusionStore, "_load_locked", change_before_commit)
    with pytest.raises(DaemonRequestError) as refused:
        managed_add(app)
    assert reads
    assert refused.value.code in {"CALLER_NOT_AUTHORIZED", "ORG_SPACE_NOT_JOINED", "SERVICE_UNAVAILABLE"}
    assert saved == store.path.read_bytes()


@pytest.mark.parametrize("value", [None, {}, {"agentId": AGENT_A}, {"orgId": f"group-{ALPHA}"},
                                   {"orgId": f"group-{ALPHA}", "agentId": AGENT_A},
                                   {"orgId": f"group-{ALPHA}", "agentId": AGENT_A, "selectionRevision": ""},
                                   {"orgId": f"group-{ALPHA}", "agentId": AGENT_A, "selectionRevision": ALPHA,
                                    "role": "owner"}])
def test_bad_management_condition_is_never_treated_as_ordinary_listing(listing, value):
    app, join, call, store = listing
    join(ALPHA, "Team")
    call("remove", org=ALPHA)
    params = {"name": app.agents.get("worker").uri, "org": ALPHA, "management": value}
    with pytest.raises(DaemonRequestError) as failure:
        METHOD_REGISTRY.invoke(app, "agent.org.add", params, trusted_message_origin="ipc")
    assert failure.value.code == "INVALID_ARGUMENT"
    assert store.excluded_spaces(AGENT_A) == {ALPHA}


@pytest.fixture
def directory_commit(listing):
    app, join, call, store = listing
    join(ALPHA, "Team")
    join(BETA, "Team")
    registry = AgentRegistry(
        app.mobe_home / "agents.sqlite3", owner=app.owner, machine=app.node_id, mobe_home=app.mobe_home,
    )
    try:
        worker = registry.create("worker", cwd=str(app.mobe_home / "agents/worker/workspace"))
        facade = AgentDirectoryFacade(SimpleNamespace(_registry=registry))
        app.agents.list = lambda: (worker,)
        app.agents.directory_registration = lambda key: facade.directory_registration(key)
        call("remove", org=ALPHA)
        call("remove", org=BETA)
        for_app(app).use(org=ALPHA)
        refreshes = []
        app._agent_cell_registrar.exclusions_changed = refreshes.append
        app._request_org_inventory_refresh = lambda: refreshes.append("inventory")
        yield app, store, worker, registry, refreshes
    finally:
        registry.close()


def begin_destruction(registry, worker):
    registry.save_destroy_plan(
        DestroyPlan(worker.agent_id, worker.entity_token, worker.actor, (), "recorded", None), (),
    )


@pytest.mark.parametrize("change", ["switch", "switch-back", "destroy"])
def test_management_change_during_staging_aborts_publication(directory_commit, monkeypatch, change):
    app, store, worker, registry, refreshes = directory_commit
    before = store.path.read_bytes()
    staged, release = Event(), Event()
    sync = os.fsync

    def pause(fd):
        sync(fd)
        if not staged.is_set() and list(store.path.parent.glob(f".{store.path.name}.*.tmp")):
            staged.set()
            assert release.wait(5)

    monkeypatch.setattr(os, "fsync", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(managed_add, app, agent_id=worker.agent_id)
        try:
            assert staged.wait(5)
            if change == "destroy":
                begin_destruction(registry, worker)
                assert registry.list_destroy_plans()[0][0].agent_id == worker.agent_id
            else:
                assert for_app(app).use(org=BETA)["current"] == f"group-{BETA}"
                if change == "switch-back":
                    assert for_app(app).use(org=ALPHA)["current"] == f"group-{ALPHA}"
        finally:
            release.set()
        with pytest.raises(DaemonRequestError) as refused:
            pending.result(timeout=5)
    assert refused.value.code == "CALLER_NOT_AUTHORIZED"
    assert store.path.read_bytes() == before
    assert not list(store.path.parent.glob(f".{store.path.name}.*.tmp"))
    assert refreshes == []


def test_switch_completes_while_the_final_selection_read_is_in_flight(directory_commit, monkeypatch):
    app, store, worker, _, refreshes = directory_commit
    before = store.path.read_bytes()
    read, release = Event(), Event()
    original = settings.read_current

    def delayed_read(home):
        value = original(home)
        if not read.is_set() and list(store.path.parent.glob(f".{store.path.name}.*.tmp")):
            read.set()
            assert release.wait(5)
        return value

    monkeypatch.setattr(settings, "read_current", delayed_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(managed_add, app, agent_id=worker.agent_id)
        try:
            assert read.wait(5)
            changed = pool.submit(for_app(app).use, org=BETA)
            assert changed.result(timeout=2)["current"] == f"group-{BETA}"
            assert original(app.mobe_home) == f"group-{BETA}"
        finally:
            release.set()
        with pytest.raises(DaemonRequestError) as refused:
            pending.result(timeout=5)
    assert refused.value.code == "CALLER_NOT_AUTHORIZED"
    assert store.path.read_bytes() == before
    assert refreshes == []


def test_management_commit_failure_releases_both_guards(directory_commit, monkeypatch):
    app, store, worker, registry, refreshes = directory_commit
    before = store.path.read_bytes()
    replace = os.replace

    def fail_publication(src, dst):
        if Path(dst) == store.path:
            raise OSError("publication failed")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_publication)
    with pytest.raises(DaemonRequestError) as refused:
        managed_add(app, agent_id=worker.agent_id)
    assert refused.value.code == "SERVICE_UNAVAILABLE"
    assert store.path.read_bytes() == before
    assert not list(store.path.parent.glob(f".{store.path.name}.*.tmp"))
    assert refreshes == []
    assert registry.registered_agent_id(worker.agent_id, wait=False)
    assert for_app(app).use(org=BETA)["current"] == f"group-{BETA}"


@pytest.mark.parametrize("restore", [False, True])
def test_selection_changes_between_reading_candidates_and_daemon_admission(directory_commit, restore):
    app, store, worker, _, refreshes = directory_commit
    before = store.path.read_bytes()
    revision = selection_revision(app)
    assert revision == selection_revision(app)
    assert for_app(app).use(org=BETA)["current"] == f"group-{BETA}"
    if restore:
        assert for_app(app).use(org=ALPHA)["current"] == f"group-{ALPHA}"
    with pytest.raises(DaemonRequestError) as refused:
        managed_add(app, agent_id=worker.agent_id, revision=revision)
    assert refused.value.code == "CALLER_NOT_AUTHORIZED"
    assert store.path.read_bytes() == before
    assert refreshes == []
    assert selection_revision(app) != revision
    assert managed_add(app, agent_id=worker.agent_id)["changed"]
    assert refreshes == [worker.agent_id, "inventory"]


def test_directory_sync_failure_after_replacement_still_refreshes_once(directory_commit, monkeypatch):
    app, store, worker, _, refreshes = directory_commit

    def fail_sync(_directory):
        raise OSError("directory sync failed")

    monkeypatch.setattr(exclusions, "fsync_directory", fail_sync)
    with pytest.raises(DaemonRequestError) as failure:
        managed_add(app, agent_id=worker.agent_id)
    assert failure.value.code == "SERVICE_UNAVAILABLE"
    assert not store.is_excluded(worker.agent_id, ALPHA)
    assert store.is_excluded(worker.agent_id, BETA)
    assert refreshes == [worker.agent_id, "inventory"]
    assert failure.value.data == {"retryable": True, "outcomeUnknown": True}
    assert not managed_add(app, agent_id=worker.agent_id)["changed"]
    assert refreshes == [worker.agent_id, "inventory"]


@pytest.mark.parametrize("action", ["add", "remove"])
def test_personal_listing_sync_failure_refreshes_only_the_changed_directory(directory_commit, monkeypatch, action):
    app, store, worker, _, refreshes = directory_commit
    params = {"name": worker.uri, "org": ALPHA}

    def change(method):
        return METHOD_REGISTRY.invoke(app, f"agent.org.{method}", params, trusted_message_origin="ipc")

    if action == "remove":
        assert change("add")["changed"]
        refreshes.clear()

    def fail_sync(_directory):
        raise OSError("directory sync failed")

    before = store.path.read_bytes()
    replace = os.replace

    def fail_publication(src, dst):
        if Path(dst) == store.path:
            raise OSError("publication failed")
        replace(src, dst)

    with monkeypatch.context() as failed:
        failed.setattr(os, "replace", fail_publication)
        with pytest.raises(DaemonRequestError) as refused:
            change(action)
    assert (refused.value.code, refused.value.data) == ("SERVICE_UNAVAILABLE", {"retryable": True})
    assert store.path.read_bytes() == before
    assert refreshes == []

    monkeypatch.setattr(exclusions, "fsync_directory", fail_sync)
    with pytest.raises(DaemonRequestError) as failure:
        change(action)
    assert failure.value.code == "SERVICE_UNAVAILABLE"
    assert store.is_excluded(worker.agent_id, ALPHA) == (action == "remove")
    assert store.is_excluded(worker.agent_id, BETA)
    assert refreshes == [worker.agent_id, "inventory"]
    assert failure.value.data == {"retryable": True, "outcomeUnknown": True}
    assert not change(action)["changed"]
    assert refreshes == [worker.agent_id, "inventory"]


def test_candidate_read_binds_selection_before_membership_lookup(directory_commit, monkeypatch):
    app, store, worker, _, refreshes = directory_commit
    original = ipc.ipc_org_list
    before = store.path.read_bytes()
    change = for_app(app)

    def switch(app, params):
        monkeypatch.setattr(ipc, "ipc_org_list", original)
        change.use(org=BETA)
        change.use(org=ALPHA)
        return original(app, params)

    revision = selection_revision(app)
    assert "selectionRevision" not in METHOD_REGISTRY.invoke(app, "org.list", {}, trusted_message_origin="ipc")
    monkeypatch.setattr(ipc, "ipc_org_list", switch)
    assert selection_revision(app) == revision
    with pytest.raises(DaemonRequestError) as refused:
        managed_add(app, agent_id=worker.agent_id, revision=revision)
    assert refused.value.code == "CALLER_NOT_AUTHORIZED"
    assert store.path.read_bytes() == before
    assert refreshes == []


def test_management_may_target_a_noncurrent_org(directory_commit):
    app, store, worker, _, refreshes = directory_commit
    for_app(app).use(org=BETA)
    assert managed_add(app, agent_id=worker.agent_id)["changed"]
    assert for_app(app).current == f"group-{BETA}"
    assert not store.is_excluded(worker.agent_id, ALPHA)
    assert store.is_excluded(worker.agent_id, BETA)
    assert refreshes == [worker.agent_id, "inventory"]


@pytest.mark.parametrize("change", ["switch", "destroy", "other-home"])
def test_management_publication_precedes_concurrent_change(directory_commit, monkeypatch, change):
    app, store, worker, registry, refreshes = directory_commit
    publishing, release, started = Event(), Event(), Event()
    replace = os.replace
    order = []

    def publish(src, dst):
        if Path(dst) == store.path:
            publishing.set()
            assert release.wait(5)
            replace(src, dst)
            order.append("publish")
        else:
            replace(src, dst)

    def concurrent_change():
        started.set()
        if change == "switch":
            for_app(app).use(org=BETA)
        elif change == "other-home":
            write_current(app.mobe_home.parent / "other", f"group-{BETA}")
        else:
            begin_destruction(registry, worker)
        order.append("change")

    monkeypatch.setattr(os, "replace", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(managed_add, app, agent_id=worker.agent_id)
        try:
            assert publishing.wait(5)
            other = pool.submit(concurrent_change)
            assert started.wait(5)
            if change == "other-home":
                other.result(timeout=2)
            else:
                assert not wait([other], timeout=0.15).done
        finally:
            release.set()
        assert pending.result(timeout=5)["changed"]
        other.result(timeout=5)
    assert order == (["change", "publish"] if change == "other-home" else ["publish", "change"])
    assert not store.is_excluded(worker.agent_id, ALPHA)
    assert store.is_excluded(worker.agent_id, BETA)
    assert refreshes == [worker.agent_id, "inventory"]
