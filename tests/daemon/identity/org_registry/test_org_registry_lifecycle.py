from types import SimpleNamespace

import pytest

from mobe.core.app.daemon_wiring.onboarding.org_registry import OrgRegistryLifecycle
from mobe.identity import MailboxPrincipal, OrgRegistryRecord, OrgRegistryUnavailable, org_space_name
from mobe.kernel import DaemonRequestError

from .support import UID
from .test_org_registry_discovery import ORG_ID

OTHER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def record(org_id=ORG_ID, *, default=False, address=None, uid=UID):
    return OrgRegistryRecord(org_id, "personal" if default else "group", uid, 100, address)


def harness(monkeypatch, *, rows=(), local=None, left=(), intent=False, uid=UID):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    monkeypatch.setattr(org_registry, "local_organizations", lambda _: local or {})
    monkeypatch.setattr(org_registry, "left_organization_ids", lambda _: set(left))
    monkeypatch.setattr(org_registry, "default_create_intent", lambda *_: intent)
    monkeypatch.setattr(org_registry, "committed_org_deletion", lambda *_: None)
    calls = []
    registry = SimpleNamespace(
        list_orgs=lambda: calls.append("list") or rows,
        default_org=lambda **_: None,
        get_org=lambda org_id: next((row for row in rows if row.org_id == org_id), None),
        get_join_address=lambda _: None,
        set_join_address=lambda org_id, locator: calls.append(("locator", org_id, locator)),
        upsert_self=lambda org_id: calls.append(("upsert", org_id)),
        delete_self=lambda org_id: calls.append(("delete", org_id)),
        remove_member=lambda org_id, uid: calls.append(("remove", org_id, uid)),
    )
    principal = MailboxPrincipal("https://issuer.example.invalid", uid, "mutable-display-name", 1)
    admission = SimpleNamespace(
        app=SimpleNamespace(
            mobe_home=None, owner=principal.owner, user_issuer=principal.issuer,
            network_isolated=False, _start_forwarding_supervisor=lambda: None,
        ),
        org_registry_claim=lambda: registry, principal=lambda: principal,
        claim_and_create_default_org=lambda org, **kwargs: calls.append(("create", org, kwargs))
        or SimpleNamespace(org_id=ORG_ID, created={"org": org, "spaceId": ORG_ID}, winning_org=record(default=True, uid=uid)),
        request=lambda address, **_: calls.append(("request", address)) or {"spaceId": ORG_ID},
        address=lambda _: {"address": "verified-address"},
        set_policy=lambda *args: calls.append(("policy", *args)),
    )
    return OrgRegistryLifecycle(admission), registry, calls


def test_fresh_device_uses_verified_default_locator(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    lifecycle.discover()
    assert calls == ["list", ("request", "verified-address")]


def test_absent_replica_and_locator_prove_no_membership(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True)])
    with pytest.raises(DaemonRequestError):
        lifecycle.discover()
    assert calls == ["list"]


def test_committed_default_uses_exact_uuid_after_rename(monkeypatch):
    local = {ORG_ID: SimpleNamespace(name="group-renamed", seat="active", attached=True)}
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True)], local=local)
    lifecycle.discover()
    assert ("create", "group-renamed", {"verified_default_org_id": ORG_ID}) in calls
    assert ("upsert", ORG_ID) in calls


def test_join_upserts_unpublished_exact_uuid_even_before_discovery(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch)
    lifecycle.changed("join", {"spaceId": ORG_ID})
    assert calls == [("upsert", ORG_ID)]


def test_leave_and_remove_filter_uncommitted_device_and_agent_actions(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record()], left=[ORG_ID])
    result = {"phase": "complete", "spaceId": ORG_ID}
    lifecycle.changed("remove", {**result, "membershipAction": "preserved"}, target=(ORG_ID, UID))
    lifecycle.changed("remove", result, target=None)
    lifecycle.changed("remove", result, target=(OTHER_ID, UID))
    lifecycle.changed("remove", result, target=(ORG_ID, UID))
    lifecycle.changed("leave", {**result, "phase": "orgfs-pending"})
    lifecycle.changed("leave", result)
    assert calls == [("remove", ORG_ID, UID), ("delete", ORG_ID)]


def test_discovery_reports_outage_before_touching_local_state(monkeypatch):
    lifecycle, registry, calls = harness(monkeypatch)

    def unavailable():
        raise OrgRegistryUnavailable("server-error")

    registry.list_orgs = unavailable
    with pytest.raises(DaemonRequestError, match="organization registry"):
        lifecycle.discover()
    assert calls == []


@pytest.mark.parametrize("outage", [False, True])
def test_ordinary_join_commits_before_index_and_preserves_state_on_failure(monkeypatch, outage):
    from contextlib import contextmanager

    from mobe.core.domain.cells.kinds.org.network import ipc

    lifecycle, registry, calls = harness(monkeypatch)
    settled = {"org": "group-renamed", "spaceId": ORG_ID, "steps": [{"kind": "join-org", "ok": True}]}
    committed = set()
    app = lifecycle.app
    app.org_request_admission = SimpleNamespace(registry_lifecycle=lifecycle)
    app._request_forwarding_reconcile = lambda *_args, **_kwargs: calls.append("reconcile")

    class Actors:
        in_turn = False

        @contextmanager
        def use_org(self, org):
            assert org == "group-renamed"
            self.in_turn = True
            try:
                yield SimpleNamespace(org_join=commit)
            finally:
                self.in_turn = False

        def prune_if_unowned(self, _org):
            pass

    actors = Actors()

    def commit(_link):
        assert actors.in_turn
        committed.add(ORG_ID)
        calls.append("commit")
        return settled

    def upsert(org_id):
        assert not actors.in_turn
        assert org_id in committed
        calls.append(("upsert", org_id))
        if outage:
            raise OrgRegistryUnavailable("organization-not-registered", remote_error="org_not_found")

    registry.upsert_self = upsert
    monkeypatch.setattr(ipc, "_org_from_link", lambda _: "group-renamed")
    monkeypatch.setattr(ipc, "_org_actors", lambda _: actors)
    if outage:
        with pytest.raises(DaemonRequestError, match="organization-not-registered"):
            ipc.ipc_org_join(app, {"link": "ordinary-test-invite"})
    else:
        assert ipc.ipc_org_join(app, {"link": "ordinary-test-invite"}) == settled
    assert committed == {ORG_ID}
    assert calls == ["commit", "reconcile", ("upsert", ORG_ID)]


def test_login_repairs_only_known_positive_seats_and_tombstones(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    default_id = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    tombstone_id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    unregistered_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    local = {
        ORG_ID: SimpleNamespace(name="group-present", seat="active", attached=True),
        tombstone_id: SimpleNamespace(name="group-departed", seat="removed", attached=False),
        unregistered_id: SimpleNamespace(name="group-old", seat="active", attached=True),
    }
    lifecycle, _, calls = harness(
        monkeypatch,
        rows=[record(default_id, default=True), record(), record(tombstone_id), record(OTHER_ID)],
        local=local, left=[default_id],
    )
    monkeypatch.setattr(org_registry, "left_organization_ids", lambda _: {default_id})
    lifecycle.discover()
    assert calls == ["list", ("upsert", ORG_ID), ("delete", tombstone_id)]


def test_concurrent_loser_waits_for_exact_winner_locator(monkeypatch):
    from threading import Event

    lifecycle, registry, calls = harness(monkeypatch)
    lifecycle.app.stop_event = Event()
    lifecycle.admission.claim_and_create_default_org = lambda _: SimpleNamespace(
        org_id=ORG_ID, created=None, winning_org=record(default=True),
    )
    responses = iter([record(default=True), record(default=True, address="winner-locator")])
    registry.default_org = lambda **_: next(responses)
    lifecycle.discover()
    assert calls == ["list", ("request", "winner-locator")]


def test_join_result_must_confirm_discovered_uuid(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    lifecycle.admission.request = lambda *_args, **_kwargs: {"spaceId": OTHER_ID}
    with pytest.raises(DaemonRequestError, match="organization registry"):
        lifecycle.discover()
    assert calls == ["list"]


def test_discovery_starts_the_cold_forwarding_supervisor_before_request(monkeypatch):
    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True, address="verified-address")])
    lifecycle.app._start_forwarding_supervisor = lambda: calls.append("start-forwarding")
    lifecycle.discover()
    assert calls == ["list", "start-forwarding", ("request", "verified-address")]


def test_confirmed_default_teardown_releases_uuid_without_reusing_tombstoned_name(monkeypatch):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    lifecycle, _, calls = harness(monkeypatch)
    monkeypatch.setattr(
        org_registry, "committed_org_deletion",
        lambda _, name: {"phase": "complete", "spaceId": OTHER_ID} if name == f"group-personal-{UID}" else None,
    )
    lifecycle.discover()
    assert ("create", f"group-personal-{UID}-2", {}) in calls



@pytest.mark.parametrize(
    ("uid", "expected"),
    [
        (UID, f"group-personal-{UID}"),
        (OTHER_ID, f"group-personal-{OTHER_ID}"),
        ("ou_" + "a" * 16, "group-personal-ou-" + "a" * 16),
        ("ou_" + "b" * 45, "group-personal-ou-" + "b" * 45),
    ],
)
def test_first_discovery_names_default_from_bound_uid(monkeypatch, uid, expected):
    lifecycle, _, calls = harness(monkeypatch, uid=uid)
    lifecycle.discover()
    assert ("create", expected, {}) in calls
    assert org_space_name(expected) == expected


def test_first_discovery_uses_stable_bounded_name_for_long_feishu_uid(monkeypatch):
    uid = "ou_" + "a" * 64
    names = []
    for subject in (uid, uid, "ou_" + "a" * 63 + "b"):
        lifecycle, _, calls = harness(monkeypatch, uid=subject)
        lifecycle.discover()
        name = next(call[1] for call in calls if isinstance(call, tuple) and call[0] == "create")
        assert org_space_name(name) == name
        assert name.startswith("group-personal-ou-h-")
        names.append(name)
    assert names[0] == names[1] != names[2]


@pytest.mark.parametrize("completed_teardown", [False, True])
def test_verified_default_resumes_only_matching_named_intent(monkeypatch, completed_teardown):
    from mobe.core.app.daemon_wiring.onboarding import org_registry

    lifecycle, _, calls = harness(monkeypatch, rows=[record(default=True)])
    initial = f"group-personal-{UID}"
    name = f"{initial}-2" if completed_teardown else initial
    if completed_teardown:
        monkeypatch.setattr(
            org_registry, "committed_org_deletion",
            lambda _, candidate: {"phase": "complete"} if candidate == initial else None,
        )
    monkeypatch.setattr(
        org_registry, "default_create_intent", lambda _, candidate, org_id: (candidate, org_id) == (name, ORG_ID),
    )
    lifecycle.discover()
    assert ("create", name, {"verified_default_org_id": ORG_ID}) in calls
