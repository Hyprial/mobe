# Decision record (E1 org UUID claim acceptance tests, 2026-12-14):
# - Covers pre-claim baseline contrast (unwired local create allocates without
#   claim and diverges across devices) and full E1 seam enforcement: winner/no-
#   allocation loser race, same-intent retry, unrelated ID conflict, root/child
#   topology, ordinary group claim, unchanged completed roots, off-turn I/O,
#   explicit create_space UUID persistence, and transport/payload failures.
"""Focused acceptance tests for E1 ordinary organization UUID claim."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import uuid

import pytest

from mobe.core.domain.cells.kinds.org.network.create.claim import (
    DefaultOrgClaimOutcome,
    create_default_org,
)
from mobe.core.domain.cells.kinds.org.network.directory import InvalidDeviceQuarantine
from mobe.core.domain.cells.kinds.org.network.ipc import (
    claim_and_create_default_org,
    ipc_org_create,
)
from mobe.core.domain.cells.kinds.org.network.service import (
    OrgNetworkError,
    OrgNetworkService,
)
from mobe.core.domain.cells.kinds.org.network.state import (
    begin_org_create,
    org_create_intent,
)
from mobe.core.edge.adapters.storage.replicated_spaces.api import OrgFsError
from mobe.core.edge.adapters.storage.replicated_spaces.composition.state import OrgFsRuntime
from mobe.identity import (
    ORG_META_DOC,
    OrgRegistryClaimResult,
    OrgRegistryConflict,
    OrgRegistryInvalidRequest,
    OrgRegistryNotLoggedIn,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRecord,
    OrgRegistryUnavailable,
)
from mobe.core.app.composition.actors import ActorHostRegistry
from mobe.kernel import DaemonRequestError

from .support import (
    OWNER,
    UID,
    FakeOrgRegistryBackend,
    IsolatedOrgApp,
    canonical_uuid4,
)


def _direct_service(
    app: IsolatedOrgApp,
    *,
    registry_claim: object | None = None,
    uuid_factory=None,
) -> OrgNetworkService:
    return OrgNetworkService(
        fs=app._runtime.facade,
        home=app.mobe_home,
        node_id=app.node_id,
        owner=app.owner,
        invalid_devices=InvalidDeviceQuarantine(),
        tailnet=app._tailnet_service,
        read_own_address=lambda: f"tcp://10.0.0.10:7447#psk-{app.node_id}",
        ensure_owner_cell=lambda org, sid: app.owner_cell_calls.append((org, sid)) or {},
        org_registry_claim=registry_claim,
        uuid_factory=uuid_factory,
    )


def test_pre_claim_unwired_create_allocates_locally_and_diverges_without_seam(
    tmp_path: Path,
) -> None:
    app_a = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    app_b = IsolatedOrgApp(
        tmp_path,
        node_id="node-b",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        created_a = ipc_org_create(app_a, {"org": "group-default"})
        created_b = ipc_org_create(app_b, {"org": "group-default"})
        assert created_a["spaceId"] != created_b["spaceId"]
        assert created_a["spaceId"] in app_a.tailnet_ids()
        assert created_b["spaceId"] in app_b.tailnet_ids()
    finally:
        app_a.close()
        app_b.close()


def test_simultaneous_default_claims_produce_one_winner_and_one_no_allocation_loser(
    tmp_path: Path,
) -> None:
    barrier = threading.Barrier(2)
    registry = FakeOrgRegistryBackend(
        on_claim=lambda _org_id, _org_type: barrier.wait(timeout=5.0)
    )
    app_a = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    app_b = IsolatedOrgApp(tmp_path, node_id="node-b", registry_claim=registry)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(claim_and_create_default_org, app_a, "group-personal")
            fut_b = pool.submit(claim_and_create_default_org, app_b, "group-personal")
            outcome_a = fut_a.result(timeout=10.0)
            outcome_b = fut_b.result(timeout=10.0)

        outcomes = [(app_a, outcome_a), (app_b, outcome_b)]
        winners = [(app, out) for app, out in outcomes if out.status == "created"]
        losers = [(app, out) for app, out in outcomes if out.status == "existing_default"]
        assert len(winners) == 1
        assert len(losers) == 1

        winner_app, winner = winners[0]
        loser_app, loser = losers[0]
        assert isinstance(winner, DefaultOrgClaimOutcome)
        assert isinstance(loser, DefaultOrgClaimOutcome)
        assert winner.org_id == loser.org_id
        assert winner.created is not None
        assert winner.created["spaceId"] == winner.org_id
        assert winner.org_id in winner_app.space_ids()
        assert winner.org_id in winner_app.tailnet_ids()
        assert org_create_intent(winner_app.mobe_home, "group-personal") is None

        assert loser.created is None
        assert loser.winning_org is not None
        assert loser.winning_org.org_id == winner.org_id
        assert loser.winning_org.join_address == registry.default_join_address
        assert loser_app.space_ids() == set()
        assert loser_app.tailnet_ids() == set()
        assert loser_app.owner_cell_calls == []
        assert org_create_intent(loser_app.mobe_home, "group-personal") is None
        assert [c["org_type"] for c in registry.calls] == ["personal", "personal"]
    finally:
        app_a.close()
        app_b.close()


def test_same_intent_retry_resumes_exact_uuid_and_fresh_unexpected_existing_fails_closed(
    tmp_path: Path,
) -> None:
    registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError) as first_fail:
            ipc_org_create(app, {"org": "group-retry"})
        assert first_fail.value.code == "unavailable"
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()
        intent = org_create_intent(app.mobe_home, "group-retry")
        assert intent is not None
        first_uuid = intent["directorySpaceId"]
        assert isinstance(first_uuid, str)
        assert uuid.UUID(first_uuid).version == 4

        resumed = ipc_org_create(app, {"org": "group-retry"})
        assert resumed["spaceId"] == first_uuid
        assert first_uuid in app.space_ids()
        assert first_uuid in app.tailnet_ids()
        assert org_create_intent(app.mobe_home, "group-retry") is None
        assert [c["org_id"] for c in registry.calls] == [first_uuid, first_uuid]
    finally:
        app.close()

    preexisting_uuid = canonical_uuid4()
    fresh_registry = FakeOrgRegistryBackend()
    fresh_registry.orgs[preexisting_uuid] = {
        "id": preexisting_uuid,
        "type": "group",
        "creator": UID,
        "createdAt": 1734134400000,
        "joinAddress": None,
    }
    app2 = IsolatedOrgApp(tmp_path, node_id="node-b", registry_claim=fresh_registry)
    try:
        svc = _direct_service(
            app2,
            registry_claim=fresh_registry,
            uuid_factory=lambda: preexisting_uuid,
        )
        with pytest.raises(OrgNetworkError) as unexpected:
            svc.create("group-fresh")
        assert unexpected.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert app2.space_ids() == set()
        assert app2.tailnet_ids() == set()
        assert app2.owner_cell_calls == []
        assert org_create_intent(app2.mobe_home, "group-fresh") is None
    finally:
        app2.close()


@pytest.mark.parametrize(
    "remote_error",
    ("org_id_conflict", "org_type_mismatch", "org_claim_conflict"),
)
def test_unrelated_id_conflicts_and_mismatched_response_id_allocate_nothing(
    tmp_path: Path, remote_error: str
) -> None:
    registry = FakeOrgRegistryBackend(
        fail_with=lambda _oid, _otype: OrgRegistryConflict(
            remote_error.replace("_", "-"),
            status_code=409,
            remote_error=remote_error,
        )
    )
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError) as raised:
            ipc_org_create(app, {"org": "group-conflict"})
        assert raised.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()
        assert app.owner_cell_calls == []
        assert org_create_intent(app.mobe_home, "group-conflict") is None
    finally:
        app.close()

    class _MismatchPort:
        def claim_org(self, org_id: str, *, org_type: str = "group", timeout: float | None = None):
            _ = (org_id, timeout)
            return OrgRegistryClaimResult(
                outcome="created",
                org=OrgRegistryRecord(
                    org_id=canonical_uuid4(),
                    org_type=org_type,
                    creator=UID,
                    created_at_ms=1734134400000,
                    join_address=None,
                ),
            )

    app_mm = IsolatedOrgApp(tmp_path, node_id="node-mm", registry_claim=_MismatchPort())
    try:
        with pytest.raises(DaemonRequestError) as raised:
            ipc_org_create(app_mm, {"org": "group-mismatch"})
        assert raised.value.code == "unavailable"
        assert app_mm.space_ids() == set()
        assert app_mm.tailnet_ids() == set()
    finally:
        app_mm.close()


def test_root_and_child_topology_with_explicit_directory_uuid_persistence(
    tmp_path: Path,
) -> None:
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        root = ipc_org_create(app, {"org": "group-root"})
        root_id = root["spaceId"]
        assert uuid.UUID(root_id).version == 4
        assert root_id in app.tailnet_ids()
        assert root_id in registry.orgs
        assert registry.orgs[root_id]["type"] == "group"

        child = ipc_org_create(app, {"org": "group-child", "parent": "group-root"})
        child_id = child["spaceId"]
        assert uuid.UUID(child_id).version == 4
        assert child_id != root_id
        assert child["parent"] == "group-root"
        assert child["parentSpaceId"] == root_id
        assert child["tailnetId"] == root_id
        assert app.tailnet_ids() == {root_id}
        assert child_id in registry.orgs
        assert registry.orgs[child_id]["type"] == "group"

        root_meta = json.loads(app._runtime.facade.read_text(root_id, ORG_META_DOC)[0])
        child_meta = json.loads(app._runtime.facade.read_text(child_id, ORG_META_DOC)[0])
        assert "type" not in root_meta
        assert "registryType" not in root_meta
        assert "type" not in child_meta
        assert child_meta["tailnetId"] == root_id

        with pytest.raises(OrgFsError) as bad_sid:
            app._runtime.facade.create_space("group-bad", space_id="not-a-uuid")
        assert bad_sid.value.code == "invalid-argument"

        state_dir = app.state_dir
        app.close()

        reopened = OrgFsRuntime(state_dir, node_id="node-a", author=f"user:{OWNER}")
        try:
            reopened_ids = {space.space_id for space in reopened.facade.spaces()}
            assert root_id in reopened_ids
            assert child_id in reopened_ids
        finally:
            reopened.close()
    finally:
        if not app._runtime._closed:
            app.close()


def test_ordinary_group_claims_run_off_turn_and_keep_ordinary_topology(
    tmp_path: Path,
) -> None:
    hosts = ActorHostRegistry()
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=registry,
        actor_host=hosts,
    )
    caller_thread = threading.get_ident()
    try:
        first = ipc_org_create(app, {"org": "group-alpha"})
        second = ipc_org_create(app, {"org": "group-beta"})
        assert first["spaceId"] != second["spaceId"]
        assert len(registry.calls) == 2
        assert all(call["org_type"] == "group" for call in registry.calls)
        assert all(call["thread_id"] == caller_thread for call in registry.calls)
    finally:
        app.close()
        hosts.shutdown()


def test_previously_completed_root_is_preserved_without_auto_registration(
    tmp_path: Path,
) -> None:
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=None,
        isolated_unclaimed_fixture=True,
    )
    try:
        legacy = ipc_org_create(app, {"org": "group-legacy-root"})
        legacy_id = legacy["spaceId"]

        unavailable_registry = FakeOrgRegistryBackend(
            fail_with=lambda _oid, _otype: OrgRegistryUnavailable("server-error")
        )
        app._org_registry_claim_port = unavailable_registry

        repeated = ipc_org_create(app, {"org": "group-legacy-root"})
        assert repeated["spaceId"] == legacy_id
        assert repeated["existed"] is True
        assert unavailable_registry.calls == []

        with pytest.raises(DaemonRequestError) as unverified_collision:
            claim_and_create_default_org(app, "group-legacy-root")
        assert unverified_collision.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert unavailable_registry.calls == []
        assert legacy_id in app.space_ids()

        verified_existing = claim_and_create_default_org(
            app, "group-legacy-root", verified_default_org_id=legacy_id
        )
        assert verified_existing.status == "created"
        assert verified_existing.org_id == legacy_id
        assert verified_existing.winning_org is None
        assert unavailable_registry.calls == []
    finally:
        app.close()


@pytest.mark.parametrize(
    "error,expected_code",
    [
        (OrgRegistryUnavailable("network-unreachable"), "unavailable"),
        (OrgRegistryUnavailable("response-invalid"), "unavailable"),
        (OrgRegistryNotLoggedIn("relogin-required"), "ORG_ACTION_NOT_AUTHORIZED"),
        (OrgRegistryPrincipalMismatch("identity-changed"), "ORG_ACTION_NOT_AUTHORIZED"),
        (OrgRegistryInvalidRequest("invalid-request"), "INVALID_ARGUMENT"),
    ],
)
def test_claim_transport_auth_and_payload_failures_stop_before_allocation(
    tmp_path: Path, error: BaseException, expected_code: str
) -> None:
    registry = FakeOrgRegistryBackend(fail_with=lambda _oid, _otype: error)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError) as raised:
            ipc_org_create(app, {"org": "group-failing"})
        assert raised.value.code == expected_code
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()
        assert app.owner_cell_calls == []
    finally:
        app.close()


def test_direct_service_default_seam_and_resume_after_directory_creation_without_reclaim(
    tmp_path: Path,
) -> None:
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        svc = _direct_service(app, registry_claim=registry)
        outcome = create_default_org(svc, "group-personal")
        assert outcome.status == "created"
        assert outcome.org_id in app.space_ids()
        assert outcome.org_id in app.tailnet_ids()
        assert len(registry.calls) == 1

        existing_uuid = canonical_uuid4()
        app._runtime.facade.create_space("group-partial", space_id=existing_uuid)
        begin_org_create(
            app.mobe_home,
            org="group-partial",
            node_id=app.node_id,
            owner=f"user:{app.owner}",
            started_at="2026-12-14T00:00:00+00:00",
        )
        resumed = svc.create("group-partial")
        assert resumed["spaceId"] == existing_uuid
        assert len(registry.calls) == 1
    finally:
        app.close()


def test_network_isolated_oidc_app_fails_claim_before_allocation(
    tmp_path: Path,
) -> None:
    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(
        tmp_path,
        node_id="node-a",
        registry_claim=registry,
        user_issuer="https://issuer.example",
        network_isolated=True,
    )
    try:
        with pytest.raises(DaemonRequestError) as raised:
            ipc_org_create(app, {"org": "group-isolated"})
        assert raised.value.code == "unavailable"
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()
        assert registry.calls == []
    finally:
        app.close()


def test_app_composition_seam_wires_real_http_registry_claim_for_group_and_default(
    tmp_path: Path,
) -> None:
    from mobe.core.app.daemon_wiring import (
        org_registry_claim_factory,
        org_request_mailbox_factory,
        org_request_verifier_factory,
    )
    from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
    from mobe.core.app.daemon_wiring.onboarding.org_registry import (
        claim_and_create_default_org_for_app,
    )
    from tests.daemon.identity.org_registry.support import (
        FakeBetterAuthOrgRegistryServer,
        seed_bound_home,
    )

    with FakeBetterAuthOrgRegistryServer() as server:
        app_a = IsolatedOrgApp(
            tmp_path,
            node_id="node-a",
            user_issuer=server.issuer,
        )
        app_b = IsolatedOrgApp(
            tmp_path,
            node_id="node-b",
            user_issuer=server.issuer,
        )
        try:
            for app in (app_a, app_b):
                seeded = seed_bound_home(
                    app.mobe_home / "_seed",
                    server.issuer,
                    owner=OWNER,
                    uid=UID,
                )
                (app.mobe_home / "settings.json").write_text(
                    (seeded / "settings.json").read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
                (app.mobe_home / "secrets").mkdir(parents=True, exist_ok=True, mode=0o700)
                login_dest = app.mobe_home / "secrets" / "login.json"
                login_dest.write_text(
                    (seeded / "secrets" / "login.json").read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
                login_dest.chmod(0o600)
                app.org_request_admission = OrgRequestAdmission(
                    app,
                    org_request_mailbox_factory,
                    org_request_verifier_factory(home=app.mobe_home),
                    registry_claim_factory=org_registry_claim_factory,
                )

            winner = claim_and_create_default_org_for_app(app_a, "group-personal")
            assert winner.status == "created"
            assert winner.org_id in app_a.space_ids()
            assert winner.org_id in app_a.tailnet_ids()

            loser = app_b.org_request_admission.claim_and_create_default_org("group-personal")
            assert loser.status == "existing_default"
            assert loser.org_id == winner.org_id
            assert loser.created is None
            assert app_b.space_ids() == set()
            assert app_b.tailnet_ids() == set()

            group_org = ipc_org_create(app_a, {"org": "group-team"})
            assert group_org["spaceId"] in server.state.orgs_by_id
            assert server.state.orgs_by_id[group_org["spaceId"]]["type"] == "group"
        finally:
            app_a.close()
            app_b.close()


def test_production_daemon_application_refuses_fresh_root_and_child_on_missing_wiring(
    tmp_path: Path,
) -> None:
    from mobe.core.app.application import DaemonApplication
    from mobe.core.app.daemon_wiring import (
        daemon_dependencies,
        org_request_mailbox_factory,
        org_request_verifier_factory,
    )
    from mobe.core.app.daemon_wiring.onboarding.org_mailbox import OrgRequestAdmission
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY
    from mobe.core.domain.cells.kinds.user.device import (
        DeviceRecord,
        address_path,
        write_device_record,
    )
    from tests.support.tailnet_membership import FakeMembershipSidecar, key

    home = tmp_path / "prod-home"
    home.mkdir(mode=0o700)
    write_device_record(
        home,
        DeviceRecord(
            device_id="node-prod",
            owner=OWNER,
            server_public=key("server-node-prod"),
            client_public=key("client-node-prod"),
        ),
    )
    address_path(home).write_text("tcp://10.0.0.10:7447#psk-prod", encoding="utf-8")
    deps = daemon_dependencies()
    deps["org_request_admission_factory"] = None
    app = DaemonApplication(
        state_dir=home / "state",
        socket_path=home / "daemon.sock",
        mobe_home=home,
        node_id="node-prod",
        owner=OWNER,
        **deps,
    )
    app._forwarding_supervisor = FakeMembershipSidecar(
        owner=OWNER, device_id="node-prod", now_ms=None
    )
    app._tailnet_service = app._require_tailnet_service()
    try:
        assert app._org_registry_claim_required is True
        assert app.org_request_admission is None
        assert app.user_issuer == ""

        with pytest.raises(DaemonRequestError) as root_denied:
            METHOD_REGISTRY.invoke(app, "org.create", {"org": "group-prod-root"})
        assert root_denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        group_spaces = [
            s for s in app._require_orgfs_runtime().facade.spaces() if s.name.startswith("group-")
        ]
        assert group_spaces == []
        assert set(app._forwarding_supervisor.tailnets) == set()
        assert org_create_intent(home, "group-prod-root") is None

        app.org_request_admission = OrgRequestAdmission(
            app,
            org_request_mailbox_factory,
            org_request_verifier_factory(home=home),
            registry_claim_factory=None,
        )
        with pytest.raises(DaemonRequestError) as missing_factory:
            METHOD_REGISTRY.invoke(app, "org.create", {"org": "group-prod-root"})
        assert missing_factory.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert [
            s for s in app._require_orgfs_runtime().facade.spaces() if s.name.startswith("group-")
        ] == []
        app.org_request_admission = None

        registry = FakeOrgRegistryBackend()
        app._org_registry_claim_port = registry
        created_root = METHOD_REGISTRY.invoke(
            app, "org.create", {"org": "group-prod-root"}
        )
        root_id = created_root["spaceId"]
        assert root_id in registry.orgs
        assert registry.orgs[root_id]["type"] == "group"

        app._org_registry_claim_port = None
        with pytest.raises(DaemonRequestError) as child_denied:
            METHOD_REGISTRY.invoke(
                app,
                "org.create",
                {"org": "group-prod-child", "parent": "group-prod-root"},
            )
        assert child_denied.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        space_names = {s.name for s in app._require_orgfs_runtime().facade.spaces()}
        assert "group-prod-child" not in space_names
        assert set(app._forwarding_supervisor.tailnets) == {root_id}
        assert org_create_intent(home, "group-prod-child") is None

        completed_again = METHOD_REGISTRY.invoke(
            app, "org.create", {"org": "group-prod-root"}
        )
        assert completed_again["spaceId"] == root_id
        assert completed_again["existed"] is True
    finally:
        app.org_request_admission = None
        app._forwarding_supervisor = None
        app._close()


def test_ordinary_group_create_rejects_default_winner_without_local_allocation(
    tmp_path: Path,
) -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    class _DefaultWinnerPort:
        def claim_org(self, org_id: str, *, org_type: str = "group", timeout: float | None = None):
            _ = (org_id, org_type, timeout)
            return OrgRegistryClaimResult(
                outcome="default_exists",
                org=OrgRegistryRecord(
                    org_id=canonical_uuid4(),
                    org_type="personal",
                    creator=UID,
                    created_at_ms=1734134400000,
                    join_address=None,
                ),
            )

    app = IsolatedOrgApp(tmp_path, node_id="node-gw", registry_claim=_DefaultWinnerPort())
    try:
        with pytest.raises(DaemonRequestError) as raised:
            METHOD_REGISTRY.invoke(app, "org.create", {"org": "group-unexpected-winner"})
        assert raised.value.code == "unavailable"
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()
        assert app.owner_cell_calls == []
    finally:
        app.close()


def test_normal_org_create_and_default_seam_preserve_reserved_uuid_when_port_disappears(
    tmp_path: Path,
) -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError) as ambiguous:
            METHOD_REGISTRY.invoke(app, "org.create", {"org": "group-ambiguous"})
        assert ambiguous.value.code == "unavailable"
        reserved = org_create_intent(app.mobe_home, "group-ambiguous")
        assert reserved is not None
        reserved_uuid = reserved["directorySpaceId"]
        assert isinstance(reserved_uuid, str)
        assert len(registry.orgs) == 1
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()

        app._org_registry_claim_port = None
        with pytest.raises(DaemonRequestError) as missing_port:
            METHOD_REGISTRY.invoke(app, "org.create", {"org": "group-ambiguous"})
        assert missing_port.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        still_reserved = org_create_intent(app.mobe_home, "group-ambiguous")
        assert still_reserved is not None
        assert still_reserved["directorySpaceId"] == reserved_uuid
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()

        app._org_registry_claim_port = registry
        resumed = METHOD_REGISTRY.invoke(app, "org.create", {"org": "group-ambiguous"})
        assert resumed["spaceId"] == reserved_uuid
        assert len(registry.orgs) == 1
        assert list(registry.orgs) == [reserved_uuid]
        assert [c["org_id"] for c in registry.calls] == [reserved_uuid, reserved_uuid]
        assert org_create_intent(app.mobe_home, "group-ambiguous") is None
    finally:
        app.close()

    default_registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app_default = IsolatedOrgApp(
        tmp_path, node_id="node-def", registry_claim=default_registry
    )
    try:
        svc = _direct_service(app_default, registry_claim=default_registry)
        with pytest.raises(OrgNetworkError) as ambiguous_def:
            create_default_org(svc, "group-personal")
        assert ambiguous_def.value.code == "unavailable"
        def_intent = org_create_intent(app_default.mobe_home, "group-personal")
        assert def_intent is not None
        def_uuid = def_intent["directorySpaceId"]
        assert isinstance(def_uuid, str)

        svc_no_port = _direct_service(app_default, registry_claim=None)
        with pytest.raises(OrgNetworkError) as missing_def_port:
            create_default_org(svc_no_port, "group-personal")
        assert missing_def_port.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        still_def = org_create_intent(app_default.mobe_home, "group-personal")
        assert still_def is not None
        assert still_def["directorySpaceId"] == def_uuid

        recovered = create_default_org(svc, "group-personal")
        assert recovered.status == "created"
        assert recovered.org_id == def_uuid
        assert len(default_registry.orgs) == 1
        assert [c["org_id"] for c in default_registry.calls] == [def_uuid, def_uuid]
    finally:
        app_default.close()


def test_mismatched_claim_operation_cannot_claim_or_clear_reserved_uuid_and_original_resumes(
    tmp_path: Path,
) -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        with pytest.raises(DaemonRequestError) as timed_out:
            claim_and_create_default_org(app, "group-personal")
        assert timed_out.value.code == "ORG_REGISTRY_UNAVAILABLE"
        intent = org_create_intent(app.mobe_home, "group-personal")
        assert intent is not None
        reserved_uuid = intent["directorySpaceId"]
        assert isinstance(reserved_uuid, str)
        assert len(registry.calls) == 1
        assert registry.calls[0] == {
            "org_id": reserved_uuid,
            "org_type": "personal",
            "timeout": None,
            "thread_id": registry.calls[0]["thread_id"],
        }
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()

        with pytest.raises(DaemonRequestError) as mismatched_ordinary:
            METHOD_REGISTRY.invoke(app, "org.create", {"org": "group-personal"})
        assert mismatched_ordinary.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert len(registry.calls) == 1
        still_intent = org_create_intent(app.mobe_home, "group-personal")
        assert still_intent is not None
        assert still_intent["directorySpaceId"] == reserved_uuid
        assert app.space_ids() == set()
        assert app.tailnet_ids() == set()

        resumed = claim_and_create_default_org(app, "group-personal")
        assert resumed.status == "created"
        assert resumed.org_id == reserved_uuid
        assert resumed.created is not None
        assert resumed.created["spaceId"] == reserved_uuid
        assert reserved_uuid in app.space_ids()
        assert reserved_uuid in app.tailnet_ids()
        assert org_create_intent(app.mobe_home, "group-personal") is None
        assert len(registry.orgs) == 1
        assert [c["org_id"] for c in registry.calls] == [reserved_uuid, reserved_uuid]
        assert [c["org_type"] for c in registry.calls] == ["personal", "personal"]
    finally:
        app.close()

    group_registry = FakeOrgRegistryBackend(fail_after_commit=True)
    app_group = IsolatedOrgApp(tmp_path, node_id="node-g", registry_claim=group_registry)
    try:
        with pytest.raises(DaemonRequestError) as group_timeout:
            METHOD_REGISTRY.invoke(app_group, "org.create", {"org": "group-shared"})
        assert group_timeout.value.code == "unavailable"
        group_intent = org_create_intent(app_group.mobe_home, "group-shared")
        assert group_intent is not None
        group_uuid = group_intent["directorySpaceId"]
        assert isinstance(group_uuid, str)
        assert len(group_registry.calls) == 1

        with pytest.raises(DaemonRequestError) as mismatched_default:
            claim_and_create_default_org(app_group, "group-shared")
        assert mismatched_default.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert len(group_registry.calls) == 1
        still_group = org_create_intent(app_group.mobe_home, "group-shared")
        assert still_group is not None
        assert still_group["directorySpaceId"] == group_uuid

        resumed_group = METHOD_REGISTRY.invoke(
            app_group, "org.create", {"org": "group-shared"}
        )
        assert resumed_group["spaceId"] == group_uuid
        assert len(group_registry.orgs) == 1
        assert [c["org_type"] for c in group_registry.calls] == ["group", "group"]
    finally:
        app_group.close()


def test_default_seam_fails_closed_on_same_name_unrelated_dir_and_accepts_verified_default_uuid(
    tmp_path: Path,
) -> None:
    from mobe.core.edge.api.request_catalog import METHOD_REGISTRY

    registry = FakeOrgRegistryBackend()
    app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
    try:
        group_created = METHOD_REGISTRY.invoke(
            app, "org.create", {"org": "group-personal"}
        )
        group_id = group_created["spaceId"]
        assert len(registry.calls) == 1
        assert registry.orgs[group_id]["type"] == "group"

        with pytest.raises(DaemonRequestError) as name_collision:
            claim_and_create_default_org(app, "group-personal")
        assert name_collision.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert len(registry.calls) == 1

        unrelated_winner = canonical_uuid4()
        with pytest.raises(DaemonRequestError) as uuid_mismatch:
            claim_and_create_default_org(
                app,
                "group-personal",
                verified_default_org_id=unrelated_winner,
            )
        assert uuid_mismatch.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert len(registry.calls) == 1
        assert group_id in app.space_ids()
        assert "group-personal" in {s.name for s in app._runtime.facade.spaces()}

        replayed_ordinary = METHOD_REGISTRY.invoke(
            app, "org.create", {"org": "group-personal"}
        )
        assert replayed_ordinary["spaceId"] == group_id
        assert replayed_ordinary["existed"] is True
        assert len(registry.calls) == 1
    finally:
        app.close()

    app_verified = IsolatedOrgApp(tmp_path, node_id="node-v", registry_claim=registry)
    try:
        default_created = claim_and_create_default_org(app_verified, "group-home-default")
        assert default_created.status == "created"
        default_id = default_created.org_id
        calls_after_create = len(registry.calls)

        with pytest.raises(DaemonRequestError) as unverified_again:
            claim_and_create_default_org(app_verified, "group-home-default")
        assert unverified_again.value.code == "ORG_ACTION_NOT_AUTHORIZED"
        assert len(registry.calls) == calls_after_create

        verified_same_name = claim_and_create_default_org(
            app_verified,
            "group-home-default",
            verified_default_org_id=default_id,
        )
        assert verified_same_name.status == "created"
        assert verified_same_name.org_id == default_id
        assert verified_same_name.created is not None
        assert verified_same_name.created["existed"] is True
        assert len(registry.calls) == calls_after_create

        verified_different_requested_name = claim_and_create_default_org(
            app_verified,
            "group-personal",
            verified_default_org_id=default_id,
        )
        assert verified_different_requested_name.status == "created"
        assert verified_different_requested_name.org_id == default_id
        assert verified_different_requested_name.created is not None
        assert verified_different_requested_name.created["org"] == "group-home-default"
        assert len(registry.calls) == calls_after_create
    finally:
        app_verified.close()


@pytest.mark.parametrize("failure", ["registry-500", "local-lock"])
def test_default_claim_login_classifies_only_typed_registry_failure(tmp_path, monkeypatch, failure):
    from contextlib import contextmanager

    from mobe.core.app.application.onboarding.first_login.completion import FirstLoginRun
    from mobe.core.domain.cells.kinds.org.network import ipc
    from tests.daemon.identity.org_registry.support import (
        FakeBetterAuthOrgRegistryServer,
        make_registry_claim_port,
        seed_bound_home,
    )

    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path / "account", server.issuer)
        registry = make_registry_claim_port(home, issuer=server.issuer)
        server.state.next_claim_override.append((500, {"error": "no such table: synthetic_org"}, {}))
        app = IsolatedOrgApp(tmp_path, node_id="node-a", registry_claim=registry)
        try:
            if failure == "local-lock":
                @contextmanager
                def fail_local_lock(*_args, **_kwargs):
                    if failure == "local-lock":
                        raise OrgNetworkError("unavailable", "local lock failure", {"leg": "org-registry-claim"})
                    yield

                monkeypatch.setattr(ipc, "create_operation_lock", fail_local_lock)
            operation = {"operationId": "synthetic-login", "state": "authenticated"}
            run = FirstLoginRun(operation)
            run.freeze(operation)
            with pytest.raises(DaemonRequestError) as raised:
                claim_and_create_default_org(app, "group-default")
            run.stop(raised.value.code)
            reply = run.answer()["operation"]
            assert reply["state"] == "authenticated"
            assert reply["completion"]["stage"] == "stopped"
            assert app.space_ids() == set()
            assert app.tailnet_ids() == set()
            assert "no such table" not in str(raised.value)
            if failure == "registry-500":
                assert len(server.state.claim_requests) == 1
                assert org_create_intent(app.mobe_home, "group-default") is not None
                assert reply["completion"]["failure"] == {
                    "code": "ORG_REGISTRY_UNAVAILABLE",
                    "message": "organization discovery could not complete after sign-in",
                }
            else:
                assert server.state.claim_requests == []
                assert run.completion()["failure"]["code"] == "DAEMON_ERROR"
        finally:
            app.close()
