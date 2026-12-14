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


@pytest.mark.parametrize("outage", [None, "ordinary-join", "login"])
def test_ordinary_join_commits_before_index_and_preserves_state_on_failure(monkeypatch, outage):
    from contextlib import contextmanager

    from mobe.core.domain.cells.kinds.org.network import ipc

    rows = [record(default=True, address="verified-address")] if outage == "login" else []
    lifecycle, registry, calls = harness(monkeypatch, rows=rows)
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
        if outage == "ordinary-join":
            raise OrgRegistryUnavailable("organization-not-registered", remote_error="org_not_found")
        if outage == "login":
            raise OrgRegistryUnavailable("server-error")

    registry.upsert_self = upsert
    monkeypatch.setattr(ipc, "_org_from_link", lambda _: "group-renamed")
    monkeypatch.setattr(ipc, "_org_actors", lambda _: actors)
    if outage == "login":
        lifecycle.admission.request = lambda *_args, **_kwargs: ipc.ipc_org_join(app, {"link": "ordinary-test-invite"})
        with pytest.raises(DaemonRequestError) as raised:
            lifecycle.discover()
        assert raised.value.code == "ORG_REGISTRY_UNAVAILABLE"
    elif outage:
        with pytest.raises(DaemonRequestError, match="organization-not-registered") as raised:
            ipc.ipc_org_join(app, {"link": "ordinary-test-invite"})
        assert raised.value.code == "DAEMON_ERROR"
        assert raised.value.data is None
    else:
        assert ipc.ipc_org_join(app, {"link": "ordinary-test-invite"}) == settled
    assert committed == {ORG_ID}
    assert calls == (["list"] if outage == "login" else []) + ["commit", "reconcile", ("upsert", ORG_ID)]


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


def test_login_policy_reports_registry_outage_after_policy_commit(tmp_path, monkeypatch):
    from functools import partial
    from threading import Lock
    from types import SimpleNamespace

    from mobe.cli.commands.common.support import CliError
    from mobe.cli.commands.login.first_login import _failure
    from mobe.core.app.application.onboarding.first_login.completion import FirstLoginRun
    from mobe.core.app.daemon_wiring.onboarding import org_mailbox, org_registry
    from mobe.core.domain.cells.kinds.org.network.request import operations

    from .support import FakeBetterAuthOrgRegistryServer, make_registry_claim_port, seed_bound_home
    from .test_org_registry_discovery import BASE, row

    lifecycle, _, calls = harness(monkeypatch)
    admission = lifecycle.admission
    admission.registry_lifecycle = lifecycle
    admission._registry_policy_lock = Lock()
    admission.set_policy = partial(org_mailbox.OrgRequestAdmission.set_policy, admission)
    committed = {}

    def commit_policy(app, params):
        assert app is lifecycle.app
        calls.append("policy-commit")
        committed.update(params)
        return params

    monkeypatch.setattr(org_mailbox, "ipc_org_request_policy_set", commit_policy)
    monkeypatch.setattr(operations, "registry_directory_id", lambda *_: ORG_ID)
    monkeypatch.setattr(org_registry, "registry_directory_id", lambda *_: ORG_ID)
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        admission.org_registry_claim = lambda: registry
        registry = make_registry_claim_port(home, issuer=server.issuer, validate_locator=lambda *_: None)
        server.state.registry_routes[("GET", f"{BASE}/{ORG_ID}")] = (200, {"org": row(creator=UID)})
        server.state.registry_routes[("POST", f"{BASE}/{ORG_ID}/join-address")] = (
            503, {"error": "no such table: synthetic_org"},
        )

        with pytest.raises(DaemonRequestError) as raised:
            lifecycle.discover()
        operation = {"operationId": "synthetic-login", "state": "authenticated"}
        run = FirstLoginRun(operation)
        run.freeze(operation)
        assert raised.value.data == {"registryReason": "server-error", "registryHttpStatus": 503}
        run.stop(raised.value.code, registry_diagnostics=raised.value.data)
        assert committed == {"org": f"group-personal-{UID}", "accept": True}
        assert calls[-1] == "policy-commit"
        assert "no such table" not in str(raised.value)
        reply = run.answer()["operation"]
        assert reply["state"] == "authenticated"
        assert reply["completion"]["stage"] == "stopped"
        assert reply["completion"]["failure"] == {
            "code": "ORG_REGISTRY_UNAVAILABLE",
            "message": "organization discovery could not complete after sign-in",
            "registryReason": "server-error",
            "registryHttpStatus": 503,
        }
        cli_error = _failure(SimpleNamespace(CliError=CliError), reply["state"], reply["completion"])
        assert cli_error.code == "ORG_REGISTRY_UNAVAILABLE"
        assert cli_error.data["identityCommitted"] is True
        assert cli_error.data["failure"] == reply["completion"]["failure"]
        with pytest.raises(DaemonRequestError) as ordinary:
            admission.set_policy(f"group-personal-{UID}", True)
        assert ordinary.value.code == "DAEMON_ERROR"
        assert str(ordinary.value) == "organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)"
        assert ordinary.value.data is None


def test_public_teardown_registry_error_keeps_existing_fold(monkeypatch):
    from contextlib import nullcontext

    from mobe.core.domain.cells.kinds.org.network import ipc
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    lifecycle, registry, calls = harness(monkeypatch)
    app = lifecycle.app
    app.org_request_admission = SimpleNamespace(registry_lifecycle=lifecycle)
    settled = {"org": "group-test", "spaceId": ORG_ID, "phase": "complete", "orgfsMarked": True}

    def commit(**_kwargs):
        calls.append("delete-commit")
        return settled

    def unavailable(org_id):
        assert org_id == ORG_ID
        calls.append("registry-read")
        raise OrgRegistryUnavailable("server-error")

    registry.get_org = unavailable
    actor = SimpleNamespace(org_delete=commit)
    actors = SimpleNamespace(use_org=lambda _: nullcontext(actor), prune_if_unowned=lambda _: None)
    monkeypatch.setattr(ipc, "_org_actors", lambda _: actors)
    args = {"org": "group-test", "confirmed": True, "operationId": "synthetic-delete"}
    with pytest.raises(DaemonRequestError) as handler:
        ipc.ipc_org_delete(app, args)
    assert handler.value.code == "DAEMON_ERROR"
    assert str(handler.value) == "organization registry failed (ORG_REGISTRY_UNAVAILABLE: server-error)"
    assert handler.value.data is None

    with pytest.raises(DaemonRequestError) as wire:
        METHOD_REGISTRY.invoke(app, "org.delete", args)
    assert wire.value.code == "DAEMON_ERROR"
    assert str(wire.value) == "org.delete handler raised an undeclared error code"
    assert wire.value.data is None
    assert calls == ["delete-commit", "registry-read", "delete-commit", "registry-read"]
