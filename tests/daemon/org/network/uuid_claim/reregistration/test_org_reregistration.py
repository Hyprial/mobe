"""Organizations missing from the registry are registered again from the local replicas."""

from dataclasses import replace
from functools import partial
import shutil
from threading import Event, RLock, Thread
from types import SimpleNamespace

import pytest

from mobe.core.app.application.onboarding.first_login.completion import FirstLoginRun
from mobe.core.app.application.onboarding.relogin import ServingReloginDriver, _Driven, identity_summary
from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
from mobe.core.app.daemon_wiring.onboarding.org_registry import discover_organizations_for_app
from mobe.core.domain.cells.kinds.org.network.authorities import update_policy
from mobe.core.domain.cells.kinds.org.network.create.metadata import ACCOUNT_DEFAULT
from mobe.core.domain.cells.kinds.org.network.ipc import claim_and_create_default_org, ipc_org_create
from mobe.core.domain.cells.kinds.org.network.lifecycle.registry import org_registry_changed
from mobe.core.domain.cells.kinds.user.interface import MailboxCapabilityMissing
from mobe.core.edge.api.request_catalog.onboarding import CallContext, Surface
from mobe.identity import MailboxPrincipal, OrgRegistryRecord, OrgRegistryUnavailable
from mobe.kernel import DaemonRequestError, canonical_user_uri

from ..test_org_create_identity import _restart_with_unreadable_space
from tests.daemon.identity.org_registry.support import (
    FakeBetterAuthOrgRegistryServer,
    make_registry_claim_port,
    seed_bound_home,
)
from tests.daemon.orgfs.batch_commit.support import open_runtime

from ..support import OTHER_UID, UID, FakeOrgRegistryBackend, IsolatedOrgApp, canonical_uuid4
from tests.daemon.orgfs.runtime_state.support import pending_reclaims

ISSUER = "https://issuer.example.invalid"
BASE = "/api/auth/mobe/org-registry/orgs"
DAY = 24 * 3600.0


class Registry(FakeOrgRegistryBackend):
    """The claim double completed with the reads and writes discovery uses."""

    def _record(self, row):
        mine = row["creator"] == self.creator_uid
        return OrgRegistryRecord(row["id"], row["type"], row["creator"] if mine else None, row["createdAt"], None)

    def list_orgs(self):
        with self.lock:
            return tuple(
                self._record(row) for row in self.orgs.values()
                if row["creator"] == self.creator_uid or (row["id"], self.creator_uid) in self.human_members
            )

    def get_org(self, org_id):
        with self.lock:
            row = self.orgs.get(org_id)
        return None if row is None else self._record(row)

    def get_join_address(self, _org_id):
        return None

    def set_join_address(self, org_id, locator):
        self.orgs[org_id]["joinAddress"] = locator

    def upsert_self(self, org_id):
        self.upsert_member(org_id, self.creator_uid)

    def delete_org(self, org_id):
        with self.lock:
            row = self.orgs.pop(org_id, None)
            if row is not None and row["type"] == "personal":
                self.personal_winner.pop(row["creator"], None)

    def lose_everything(self):
        with self.lock:
            self.orgs.clear()
            self.personal_winner.clear()
            self.human_members.clear()
            self.calls.clear()

    def types(self):
        return {org_id: row["type"] for org_id, row in self.orgs.items()}


class Home:
    def __init__(self, root, registry, node_id="first"):
        self.registry = registry
        app = self.app = IsolatedOrgApp(root, node_id=node_id, registry_claim=registry, user_issuer=ISSUER)
        app.stop_event = Event()
        app._orgfs_runtime = app._runtime
        admission = OrgRequestAdmission(
            app, lambda *_: SimpleNamespace(), None, registry_claim_factory=lambda *_: registry)
        admission.principal = lambda: MailboxPrincipal(ISSUER, UID, app.owner, 1)
        app.org_request_admission = admission
        self.lifecycle = admission.registry_lifecycle

    def default(self, name="我的个人组织"):
        return claim_and_create_default_org(self.app, name).created["spaceId"]

    def ordinary(self, name="Team", parent=None):
        org_id = canonical_uuid4()
        params = {"name": name, "spaceId": org_id}
        if parent is not None:
            params["parent"] = parent
        ipc_org_create(self.app, params)
        return org_id

    @property
    def fs(self):
        return self.app._runtime.facade

    def marker(self, org_id):
        return self.fs.space_meta(org_id).get(ACCOUNT_DEFAULT)

    def drop_marker(self, org_id):
        self.fs.update_space_meta(org_id, {ACCOUNT_DEFAULT: None})

    def policy(self, org_id, value):
        update_policy(self.fs, self.fs.space_meta(org_id)["aclSpaceId"], policy=value)

    def check(self, now=0.0):
        self.lifecycle.reregistration.check(clock=lambda: now)

    def events(self):
        return [event for _, event, _ in self.app.events]


@pytest.fixture
def home(tmp_path):
    built = Home(tmp_path, Registry())
    yield built
    built.app.close()


def test_creation_records_which_organization_is_the_account_default(home):
    personal, team = home.default(), home.ordinary()
    child = home.ordinary("Child", parent=f"group-{team}")
    assert [home.marker(org_id) for org_id in (personal, team, child)] == [True, False, False]


def test_the_marker_is_filled_in_from_the_registry(home):
    personal, team = home.default("Renamed"), home.ordinary()
    home.policy(personal, "owner-grant")
    home.drop_marker(personal)
    home.fs.update_space_meta(team, {ACCOUNT_DEFAULT: True})
    home.registry.calls.clear()
    home.check()
    assert (home.marker(personal), home.marker(team)) == (True, False)
    assert home.registry.calls == []


@pytest.mark.parametrize("trigger", ["check", "login"])
def test_a_lost_registry_is_rebuilt_with_the_original_ids_and_types(home, trigger):
    personal, team = home.default("Renamed"), home.ordinary()
    home.policy(personal, "owner-grant")
    home.policy(team, "same-account-auto")
    home.registry.lose_everything()
    if trigger == "check":
        home.check()
    else:
        known, undecided = home.lifecycle.reregistration.recover(home.registry, home.app.org_request_admission.principal())
        assert set(known) == {personal, team} and not undecided
        home.check()
    assert home.registry.types() == {personal: "personal", team: "group"}
    assert home.registry.human_members == {(personal, UID), (team, UID)}


@pytest.mark.parametrize("hint", ["policy", "name"])
def test_without_a_marker_one_matching_organization_is_the_default(home, hint):
    personal = home.default("Renamed" if hint == "policy" else "我的个人组织")
    team = home.ordinary()
    if hint == "name":
        home.policy(personal, "owner-grant")
    home.drop_marker(personal)
    home.drop_marker(team)
    home.registry.lose_everything()
    home.check()
    assert home.registry.types() == {personal: "personal", team: "group"}
    assert (home.marker(personal), home.marker(team)) == (True, False)


@pytest.mark.parametrize("matches", [0, 2])
def test_an_undecided_default_is_never_replaced_by_a_new_one(home, matches):
    personal, team, known_team = home.default("Renamed"), home.ordinary(), home.ordinary("Known")
    if matches == 0:
        home.policy(personal, "owner-grant")
    else:
        home.policy(team, "same-account-auto")
    home.drop_marker(personal)
    home.drop_marker(team)
    home.registry.lose_everything()
    for _ in range(2):
        home.lifecycle.discover()
        assert home.registry.types() == {known_team: "group"}
    assert home.app.space_ids() >= {personal, team, known_team}
    assert "org.org.registry.undecided" in home.events()
    assert home.lifecycle.reregistration._due < float("inf")


@pytest.fixture
def login_registry(home, monkeypatch):
    personal, team = home.default(), home.ordinary()
    with FakeBetterAuthOrgRegistryServer() as server:
        app = home.app
        credential_home = seed_bound_home(app.mobe_home.parent, server.issuer, owner=app.owner)
        registry = make_registry_claim_port(credential_home, issuer=server.issuer, owner=app.owner)
        admission = app.org_request_admission
        monkeypatch.setattr(app, "user_issuer", server.issuer)
        monkeypatch.setattr(admission, "principal", lambda: MailboxPrincipal(server.issuer, UID, app.owner, 1))
        monkeypatch.setattr(admission, "org_registry_claim", lambda: registry)
        monkeypatch.setattr(admission, "set_policy", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(admission, "address", lambda _: {"address": None})
        yield server.state, personal, team


def finish_relogin(home, operation_id):
    principal = home.app.org_request_admission.principal()
    operation = {"operationId": operation_id, "state": "authenticated"}
    driver = ServingReloginDriver(
        lock=RLock(),
        operations=SimpleNamespace(get=lambda *_: SimpleNamespace(state="authenticated")),
        relogin=SimpleNamespace(close_if_current=lambda _: None),
        recovery=SimpleNamespace(recover_relogin=lambda _: {"ready": True}),
        identity_reader=lambda: principal,
        set_credential=lambda _: None,
        mark_unknown=lambda *_: None,
        auth_operation_fn=lambda *_: operation,
        discover_organizations=partial(discover_organizations_for_app, home.app),
    )
    run = FirstLoginRun(operation)
    driven = driver._driven[operation_id] = _Driven(run, 0)
    context = CallContext(Surface("home-binding", "host-control", "view", "serving-1"), "serving", "local-operator")
    driver._step_poll = lambda *_: "recover"
    driver._drive(operation_id, context, principal, identity_summary(principal.issuer), None, 0.0, 0.0, driven)
    return run.answer()["operation"]


def registry_row(org_id, *, org_type="group", creator=UID):
    return {"id": org_id, "type": org_type, "creator": creator, "createdAt": 123, "joinAddress": None}


@pytest.mark.parametrize("readback", ["missing", "redacted", "id-conflict"])
def test_an_unconfirmed_personal_registration_blocks_a_new_default_on_both_logins(home, login_registry, readback):
    state, personal, team = login_registry
    assert home.marker(personal) is True
    row = registry_row(personal, creator=OTHER_UID if readback == "id-conflict" else UID)
    state.orgs_by_id[personal] = row
    lookup = (200, {"org": {**row, "creator": None}}) if readback == "redacted" else (404, {"error": "org_not_found"})
    state.registry_routes["GET", f"{BASE}/{personal}"] = lookup
    state.registry_routes["GET", f"{BASE}/{personal}/join-address"] = (404, {"error": "org_not_found"})

    for attempt in range(2):
        operation = finish_relogin(home, f"login-{attempt}")
        assert operation["state"] == "authenticated"
        assert operation["completion"]["stage"] == "serving"
        assert operation["completion"]["failure"] is None
        assert state.orgs_by_id[team]["type"] == "group"
        state.registry_response = (200, {"orgs": [record for org_id, record in state.orgs_by_id.items() if org_id != personal]})

    assert [request["body"] for request in state.claim_requests if request["body"]["type"] == "personal"] == [
        {"id": personal, "type": "personal"},
        {"id": personal, "type": "personal"},
    ]
    lookups = [route for method, route, _, _ in state.registry_requests if method == "GET" and route == f"{BASE}/{personal}"]
    assert len(lookups) == (0 if readback == "id-conflict" else 2)
    assert state.personal_by_creator == {}
    assert home.marker(personal) is True


def test_an_unconfirmed_personal_registration_retries_on_the_normal_background_schedule(home, login_registry):
    state, personal, team = login_registry
    row = state.orgs_by_id[personal] = registry_row(personal)
    path = ("GET", f"{BASE}/{personal}")
    state.registry_routes[path] = (200, {"org": {**row, "creator": None}})

    home.check()
    assert state.orgs_by_id[team]["type"] == "group"
    state.registry_response = (200, {"orgs": [state.orgs_by_id[team]]})
    for now, expected in ((3599.0, 1), (3600.0, 2), (10799.0, 2), (10800.0, 3)):
        home.check(now=now)
        assert sum(request["body"]["id"] == personal for request in state.claim_requests) == expected, now
    assert "org.org.registry.undecided" in home.events()
    assert home.marker(personal) is True

    state.registry_routes[path] = (200, {"org": row})
    home.check(now=25200.0)
    assert home.marker(personal) is False
    assert home.lifecycle.reregistration._due == 25200.0 + DAY


def test_reading_a_registered_group_type_allows_a_new_default(home, login_registry):
    state, personal, team = login_registry
    row = state.orgs_by_id[personal] = registry_row(personal)
    state.registry_routes["GET", f"{BASE}/{personal}"] = (200, {"org": row})

    operation = finish_relogin(home, "login")

    assert operation["completion"]["stage"] == "serving"
    assert home.marker(personal) is False
    assert state.orgs_by_id[team]["type"] == "group"
    assert state.personal_by_creator[UID] != personal


def test_recovery_uses_another_personal_organization_returned_by_the_claim(home, login_registry):
    state, personal, team = login_registry
    winner = canonical_uuid4()
    state.orgs_by_id[winner] = registry_row(winner, org_type="personal")
    state.personal_by_creator[UID] = winner
    admission = home.app.org_request_admission

    known, undecided = home.lifecycle.reregistration.recover(admission.org_registry_claim(), admission.principal())

    assert set(known) == {winner, team}
    assert known[winner].is_default_for_creator
    assert not undecided
    assert personal not in state.orgs_by_id
    assert state.personal_by_creator == {UID: winner}
    assert home.marker(personal) is True


@pytest.mark.parametrize("problem", ["seat-unknown", "metadata-unreadable"])
def test_an_unreadable_organization_blocks_a_new_default_and_is_not_registered(home, monkeypatch, problem):
    from dataclasses import replace

    from mobe.core.domain.cells.kinds.org.network.lifecycle import registry as reader

    personal, team = home.default(), home.ordinary()
    home.registry.lose_everything()
    if problem == "seat-unknown":
        read = reader.local_organizations
        monkeypatch.setattr(reader, "local_organizations", lambda app: {
            org_id: replace(item, seat="unknown") if org_id == personal else item for org_id, item in read(app).items()})
    else:
        read_marker = reader.read_account_default

        def unreadable(fs, space_id):
            if space_id == personal:
                raise OSError("replica unavailable")
            return read_marker(fs, space_id)

        monkeypatch.setattr(reader, "read_account_default", unreadable)
    known, undecided = home.lifecycle.reregistration.recover(
        home.registry, home.app.org_request_admission.principal())
    assert undecided and set(known) == {team}


@pytest.mark.parametrize("with_team", [False, True])
def test_login_recovers_the_same_default_after_refused_directory_is_repaired(home, monkeypatch, with_team):
    personal = home.default("Original")
    team = home.ordinary() if with_team else None
    home.policy(personal, "owner-grant")
    app = home.app
    root = app.state_dir / "orgfs" / "spaces"
    before = set(root.iterdir())
    home.registry.lose_everything()
    monkeypatch.setattr(app.org_request_admission, "set_policy", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(app.org_request_admission, "address", lambda _: {"address": None})
    _restart_with_unreadable_space(app, monkeypatch, personal)
    app._orgfs_runtime = app._runtime

    with pytest.raises(DaemonRequestError, match="repair the storage and restart") as error:
        home.lifecycle.discover()
    assert error.value.code == "ORG_STORAGE_UNAVAILABLE"
    assert home.registry.types() == ({team: "group"} if team else {})
    assert set(root.iterdir()) == before
    completion = finish_relogin(home, "refused-login")["completion"]
    assert completion["stage"] == "stopped"
    assert "repair the storage and restart" in completion["failure"]["message"]
    assert completion["failure"]["code"] == "ORG_STORAGE_UNAVAILABLE"

    _restart_with_unreadable_space(app, monkeypatch, None)
    app._orgfs_runtime = app._runtime
    assert finish_relogin(home, "repaired-login")["completion"]["stage"] == "serving"
    expected = {personal: "personal"}
    if team:
        expected[team] = "group"
    assert home.registry.types() == expected
    assert home.marker(personal) is True
    assert set(root.iterdir()) == before


@pytest.mark.parametrize("remove", ["space.json", "meta.delta"])
def test_purging_a_foreign_catalog_leftover_unblocks_default_creation_and_blob_reclaim(home, monkeypatch, tmp_path, remove):
    app = home.app
    foreign_state = tmp_path / "foreign"
    foreign = open_runtime(foreign_state, author=canonical_user_uri(OTHER_UID))
    try:
        sid = foreign.facade.create_space("foreign space").space_id
    finally:
        foreign.close()
    cleanup = home.fs.create_space("cleanup").space_id
    digest = home.fs.write_bytes(cleanup, "unused.bin", b"unused bytes").blob_hash
    app._runtime.close()
    catalog = app.state_dir / "orgfs" / "spaces" / sid
    shutil.copytree(foreign_state / "orgfs" / "spaces" / sid, catalog)
    (catalog / remove).unlink()
    _restart_with_unreadable_space(app, monkeypatch, None)
    runtime = app._orgfs_runtime = app._runtime
    monkeypatch.setattr(app.org_request_admission, "set_policy", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(app.org_request_admission, "address", lambda _: {"address": None})

    with pytest.raises(DaemonRequestError) as blocked:
        home.lifecycle.discover()
    assert blocked.value.code == "ORG_STORAGE_UNAVAILABLE"
    assert home.registry.types() == {}
    assert runtime.purge_space(cleanup)["purged"]
    assert runtime.blobs.contains(digest)
    assert runtime.blobs.reclaim_candidates() == (digest,)
    assert runtime.purge_space(sid)["purged"]
    assert not runtime.blobs.contains(digest)
    assert runtime.blobs.reclaim_candidates() == ()

    home.lifecycle.discover()
    assert list(home.registry.types().values()) == ["personal"]
    assert "mobe log --event orgfs.space" in str(blocked.value)
    assert "mobe org fs purge run <uuid>" in str(blocked.value)


def test_login_stays_blocked_when_a_refused_default_is_moved_during_reclamation(home, monkeypatch):
    personal = home.default("Original")
    app = home.app
    root = app.state_dir / "orgfs" / "spaces"
    target = home.fs.create_space("cleanup").space_id
    digest = home.fs.write_bytes(target, "unused.bin", b"unused bytes").blob_hash
    expected = set(root.iterdir()) - {root / personal, root / target}
    home.registry.lose_everything()
    monkeypatch.setattr(app.org_request_admission, "set_policy", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(app.org_request_admission, "address", lambda _: {"address": None})
    _restart_with_unreadable_space(app, monkeypatch, personal)
    runtime = app._orgfs_runtime = app._runtime
    with pytest.raises(DaemonRequestError) as failure:
        home.lifecycle.discover()
    assert failure.value.code == "ORG_STORAGE_UNAVAILABLE"

    away = root.with_name("repair")
    (root / personal).rename(away)
    assert runtime.purge_space(target)["purged"]
    runtime._maintain_spaces(0)
    completion = finish_relogin(home, "moved-default")["completion"]
    assert completion["stage"] == "stopped"
    assert completion["failure"]["code"] == "ORG_STORAGE_UNAVAILABLE"
    assert home.registry.types() == {}
    assert home.registry.calls == []
    assert set(root.iterdir()) == expected
    assert runtime.blobs.contains(digest)
    assert pending_reclaims(runtime.blobs) == (digest,)


@pytest.mark.parametrize("refuse", ["directory", "acl"])
def test_login_does_not_take_over_or_request_its_refused_default(home, monkeypatch, refuse):
    from mobe.core.domain.cells.kinds.org.network.authorities.login import waiting
    from mobe.core.domain.cells.kinds.org.network.request.policy import commit_request_policy_set

    personal = home.default("Original")
    acl = home.fs.space_meta(personal)["aclSpaceId"]
    registry = home.registry
    registry.orgs[personal]["joinAddress"] = "old-locator"
    read_record = registry._record
    monkeypatch.setattr(registry, "_record", lambda row: replace(read_record(row), join_address=row["joinAddress"]))
    app = home.app
    root = app.state_dir / "orgfs" / "spaces"
    before = set(root.iterdir())
    calls = []

    def not_held(_mailbox_id, **_options):
        raise MailboxCapabilityMissing("capability-missing")

    mailbox = SimpleNamespace(
        lookup_mailbox_for_org=lambda _: None,
        local_mailboxes=lambda: (),
        list_requests=not_held,
        create_mailbox=lambda _: calls.append("mailbox") or SimpleNamespace(mailbox_id="new-mailbox", issuer=ISSUER),
    )
    admission = OrgRequestAdmission(app, lambda *_: mailbox, None, registry_claim_factory=lambda *_: registry)
    admission.principal = lambda: MailboxPrincipal(ISSUER, UID, app.owner, 1)
    app.org_request_admission = admission
    home.lifecycle = admission.registry_lifecycle
    app._request_mailbox_ports = admission.authority_ports
    commit_request_policy_set(admission.authority_service(), f"group-{personal}", True, issuer=ISSUER, mailbox_id="old-mailbox")
    monkeypatch.setattr(admission, "request", lambda *_args, **_kwargs: calls.append("request") or {"spaceId": personal})
    refused = personal if refuse == "directory" else acl
    _restart_with_unreadable_space(app, monkeypatch, refused)
    app._orgfs_runtime = app._runtime

    with pytest.raises(DaemonRequestError, match="repair the storage and restart") as error:
        home.lifecycle.discover()
    assert error.value.code == "ORG_STORAGE_UNAVAILABLE"
    assert error.value.data["spaceId"] == refused
    completion = finish_relogin(home, "refused-login")["completion"]
    assert completion["stage"] == "stopped"
    assert completion["failure"]["code"] == "ORG_STORAGE_UNAVAILABLE"
    assert "repair the storage and restart" in completion["failure"]["message"]
    assert calls == []
    assert waiting(app) == {}
    assert registry.orgs[personal]["joinAddress"] == "old-locator"
    assert set(root.iterdir()) == before

    _restart_with_unreadable_space(app, monkeypatch, None)
    app._orgfs_runtime = app._runtime
    assert finish_relogin(home, "repaired-login")["completion"]["stage"] == "serving"
    assert calls == ["mailbox"]
    assert waiting(app) == {}
    assert registry.orgs[personal]["joinAddress"] != "old-locator"
    assert registry.types() == {personal: "personal"}
    assert set(root.iterdir()) == before


def test_an_organization_deleted_on_another_device_does_not_block_a_new_default(home, monkeypatch):
    from mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService

    home.default()
    home.registry.lose_everything()
    monkeypatch.setattr(OrgNetworkService, "_org_state", lambda *_: "deleted")
    known, undecided = home.lifecycle.reregistration.recover(
        home.registry, home.app.org_request_admission.principal())
    assert (known, undecided) == ({}, False)


def test_finishing_an_interrupted_creation_keeps_a_recorded_marker(home):
    from mobe.core.domain.cells.kinds.org.network.state import begin_org_create, update_org_create

    personal = home.default()
    app, org = home.app, f"group-{personal}"
    begin_org_create(app.mobe_home, org=org, node_id=app.node_id, owner=canonical_user_uri(app.owner),
                     started_at="2026-01-01T00:00:00Z", directory_space_id=personal, claim_op="ordinary",
                     initial_name="Again")
    update_org_create(app.mobe_home, org, acl_space_id=home.fs.space_meta(personal)["aclSpaceId"])
    ipc_org_create(home.app, {"name": "Again", "spaceId": personal})
    assert home.marker(personal) is True


def test_an_account_whose_organizations_are_all_ordinary_gets_a_new_default(home, monkeypatch):
    team = home.ordinary()
    home.registry.lose_everything()
    created = []
    monkeypatch.setattr(home.app.org_request_admission, "claim_and_create_default_org",
                        lambda name, **_: created.append(name) or (_ for _ in ()).throw(RuntimeError("stop here")))
    with pytest.raises(RuntimeError, match="stop here"):
        home.lifecycle.discover()
    assert len(created) == 1 and home.registry.types() == {team: "group"}


def test_a_second_default_registered_by_an_old_client_holds_the_original_until_it_is_deleted(home):
    personal, team = home.default(), home.ordinary()
    home.registry.lose_everything()
    second = canonical_uuid4()
    home.registry.claim_org(second, org_type="personal")
    home.check()
    assert home.registry.types() == {second: "personal", team: "group"}
    home.registry.delete_org(second)
    home.check(now=4000.0)
    assert home.registry.types() == {personal: "personal", team: "group"}


def test_an_id_registered_by_another_account_does_not_stop_the_rest(home):
    first, second = home.ordinary("A"), home.ordinary("B")
    home.registry.lose_everything()
    taken, other = sorted((first, second))
    home.registry.creator_uid = OTHER_UID
    home.registry.claim_org(taken)
    home.registry.creator_uid = UID
    home.check()
    assert home.registry.orgs[taken]["creator"] == OTHER_UID
    assert home.registry.orgs[other]["creator"] == UID


def test_a_registered_type_wins_over_a_wrong_marker(home, monkeypatch):
    personal = home.default()
    home.fs.update_space_meta(personal, {ACCOUNT_DEFAULT: False})
    monkeypatch.setattr(home.registry, "list_orgs", lambda: ())
    home.check()
    assert home.registry.types() == {personal: "personal"}
    assert home.marker(personal) is True


@pytest.mark.parametrize("ending", ["left", "deleted"])
def test_ended_organizations_are_not_registered_again(home, monkeypatch, ending):
    from mobe.core.app.daemon_wiring.onboarding import org_reregistration

    team = home.ordinary()
    home.registry.lose_everything()
    if ending == "left":
        monkeypatch.setattr(org_reregistration, "left_organization_ids", lambda _: {team})
    else:
        monkeypatch.setattr(org_reregistration, "committed_org_deletion", lambda *_: {"spaceId": team})
    home.check()
    assert home.registry.orgs == {}


def test_a_member_device_only_restores_its_own_row(home, monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_reregistration

    team = home.ordinary()
    home.registry.lose_everything()
    owned = org_reregistration.owned_organizations
    monkeypatch.setattr(org_reregistration, "owned_organizations", lambda _: {})
    home.check()
    assert home.registry.orgs == {}
    monkeypatch.setattr(org_reregistration, "owned_organizations", owned)
    home.registry.creator_uid = OTHER_UID
    home.registry.claim_org(team)
    home.registry.creator_uid = UID
    monkeypatch.setattr(org_reregistration, "owned_organizations", lambda _: {})
    home.check(now=1.0)
    assert home.registry.human_members == set()
    home.check(now=4000.0)
    assert home.registry.human_members == {(team, UID)}


def test_failures_back_off_from_an_hour_to_a_day_and_success_is_checked_daily(home, monkeypatch):
    team = home.ordinary()
    home.registry.lose_everything()
    online, reads = home.registry.list_orgs, []

    def offline():
        reads.append(1)
        raise OrgRegistryUnavailable("network-unreachable")

    monkeypatch.setattr(home.registry, "list_orgs", offline)
    hour, moments = 3600.0, []
    for step in range(0, 80):
        before = len(reads)
        home.check(now=step * hour)
        if len(reads) > before:
            moments.append(step)
    assert moments == [0, 1, 3, 7, 15, 31, 55, 79]
    monkeypatch.setattr(home.registry, "list_orgs", lambda: reads.append("online") or online())
    for step in (103, 126):
        home.check(now=step * hour)
    assert reads.count("online") == 1 and home.registry.types() == {team: "group"}
    home.check(now=127 * hour)
    assert reads.count("online") == 2


def test_a_pass_is_bounded_and_the_next_one_continues(home):
    teams = {home.ordinary(f"T{index}") for index in range(12)}
    home.registry.lose_everything()
    home.check()
    assert len(home.registry.orgs) == 10
    home.check(now=3600.0)
    assert set(home.registry.orgs) == teams


def test_simultaneous_passes_register_each_organization_once(home):
    personal, team = home.default(), home.ordinary()
    home.registry.lose_everything()
    principal = home.app.org_request_admission.principal()
    threads = [Thread(target=home.lifecycle.reregistration.recover, args=(home.registry, principal)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sorted(call["org_id"] for call in home.registry.calls) == sorted((personal, team))


def test_two_devices_converge_on_one_set_of_rows(tmp_path):
    from tests.daemon.org.cell_actor.replica_support import link_replicas

    registry = Registry()
    first, second = Home(tmp_path, registry), Home(tmp_path, registry, node_id="second")
    try:
        personal, team = first.default(), first.ordinary()
        link_replicas(first.app, second.app)
        registry.lose_everything()
        second.check()
        first.check()
        assert registry.types() == {personal: "personal", team: "group"}
    finally:
        first.app.close()
        second.app.close()


def test_a_missing_row_is_registered_before_its_address_is_published(home, monkeypatch):
    team = home.ordinary()
    home.registry.lose_everything()
    admission = home.app.org_request_admission
    monkeypatch.setattr(admission, "locator", lambda _: "current")
    admission.publish_address(f"group-{team}")
    assert home.registry.orgs[team]["joinAddress"] == "current"


def test_a_registered_again_organization_is_published_again(home):
    team = home.ordinary()
    home.app._public_addresses = {f"group-{team}": (None, 0.0, True)}
    home.registry.lose_everything()
    home.check()
    assert home.app._public_addresses == {}


def test_a_join_survives_a_missing_registry_row_and_the_check_restores_the_member(home):
    team = home.ordinary()
    home.check()
    home.registry.lose_everything()
    joined = {"spaceId": team, "steps": [{"kind": "join-org", "ok": True}]}
    org_registry_changed(home.app, "join", joined)
    home.check(now=1.0)
    assert home.registry.human_members == {(team, UID)}


def test_a_join_still_reports_other_registry_failures(home, monkeypatch):
    from mobe.kernel import DaemonRequestError

    monkeypatch.setattr(home.registry, "upsert_self",
                        lambda _: (_ for _ in ()).throw(OrgRegistryUnavailable("network-unreachable")))
    with pytest.raises(DaemonRequestError):
        org_registry_changed(home.app, "join", {
            "spaceId": canonical_uuid4(), "steps": [{"kind": "join-org", "ok": True}]})


@pytest.fixture
def member_team(home, monkeypatch):
    """An organization of another account in which this account only has a seat."""

    from mobe.core.app.daemon_wiring.onboarding import org_reregistration

    team = home.ordinary()
    monkeypatch.setattr(org_reregistration, "owned_organizations", lambda _: {})

    def register():
        home.registry.creator_uid = OTHER_UID
        home.registry.claim_org(team)
        home.registry.creator_uid = UID

    home.registry.lose_everything()
    register()
    return SimpleNamespace(org_id=team, register=register)


@pytest.mark.parametrize("loss", ["organization", "member-row"])
def test_a_member_row_lost_again_is_restored_without_a_restart(home, member_team, loss):
    row = {(member_team.org_id, UID)}
    for day in range(3):
        home.check(now=day * DAY)
        assert home.registry.human_members == row
        if loss == "organization":
            home.registry.lose_everything()
            member_team.register()
        home.registry.human_members.clear()


def test_an_owned_organization_lost_again_is_restored_without_a_restart(home):
    personal, team = home.default(), home.ordinary()
    for day in range(3):
        home.registry.lose_everything()
        home.check(now=day * DAY)
        assert home.registry.types() == {personal: "personal", team: "group"}
        assert home.registry.human_members == {(personal, UID), (team, UID)}


def test_an_owner_whose_member_row_alone_was_lost_gets_it_back(home):
    team = home.ordinary()
    home.check()
    home.registry.human_members.clear()
    home.check(now=DAY)
    assert home.registry.human_members == {(team, UID)}


def test_a_listed_member_row_is_not_submitted_again(home, member_team, monkeypatch):
    home.check()
    submitted = []
    monkeypatch.setattr(home.registry, "upsert_self", submitted.append)
    home.check(now=DAY)
    assert submitted == []


@pytest.mark.parametrize("ending", ["left", "removed"])
def test_a_restored_member_row_is_not_restored_after_the_seat_ended(home, member_team, monkeypatch, ending):
    from dataclasses import replace

    from mobe.core.app.daemon_wiring.onboarding import org_reregistration

    home.check()
    assert home.registry.human_members == {(member_team.org_id, UID)}
    home.registry.human_members.clear()
    if ending == "left":
        monkeypatch.setattr(org_reregistration, "left_organization_ids", lambda _: {member_team.org_id})
    else:
        read = org_reregistration.local_organizations
        monkeypatch.setattr(org_reregistration, "local_organizations", lambda app: {
            org_id: replace(item, seat="removed") for org_id, item in read(app).items()})
    home.check(now=DAY)
    assert home.registry.human_members == set()


@pytest.mark.parametrize("ending", ["left", "removed"])
def test_a_seat_that_ends_during_the_check_keeps_no_member_row(home, member_team, monkeypatch, ending):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    left, removed, written = set(), set(), []
    read, write = org_registry.local_organizations, home.registry.upsert_self
    monkeypatch.setattr(org_registry, "left_organization_ids", lambda _: set(left))
    monkeypatch.setattr(org_registry, "local_organizations", lambda app, **only: {
        org_id: replace(item, seat="removed") if org_id in removed else item
        for org_id, item in read(app, **only).items()})

    def delete_self(org_id):
        home.registry.human_members.discard((org_id, UID))

    def upsert_self(org_id):
        (left if ending == "left" else removed).add(org_id)
        delete_self(org_id)
        written.append(org_id)
        write(org_id)

    monkeypatch.setattr(home.registry, "delete_self", delete_self, raising=False)
    monkeypatch.setattr(home.registry, "upsert_self", upsert_self)
    home.check()
    assert written == [member_team.org_id]
    assert home.registry.human_members == set()
    assert "org.org.registry.check_failed" not in home.events()


def test_every_member_row_is_reached_although_a_pass_is_bounded(home):
    teams = {home.ordinary(f"T{index}") for index in range(12)}
    now = 0.0
    for _ in range(3):
        home.registry.human_members.clear()
        home.check(now=now)
        assert len(home.registry.human_members) == 10
        now += 3600.0
        home.check(now=now)
        now += DAY
        assert home.registry.human_members == {(team, UID) for team in teams}


def test_a_requested_organization_is_in_the_next_bounded_pass(home):
    last = max(home.ordinary(f"T{index}") for index in range(12))
    home.registry.human_members.clear()
    home.lifecycle.reregistration.request_check(last)
    home.check()
    assert (last, UID) in home.registry.human_members and len(home.registry.human_members) == 10
    home.check(now=3600.0)
    assert len(home.registry.human_members) == 12
