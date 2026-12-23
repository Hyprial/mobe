from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.user.interface import OrgRegistryUnavailable

from .support import (
    OTHER_UID,
    UID,
    FakeBetterAuthOrgRegistryServer,
    make_registry_claim_port,
    seed_bound_home,
)

ORG_ID = "12345678-1234-4234-8234-123456789abc"


def row(**updates):
    return {
        "id": ORG_ID,
        "type": "group",
        "creator": None,
        "createdAt": 123,
        "joinAddress": None,
        **updates,
    }


def test_list_uses_bound_account_and_deduplicates_exact_rows(tmp_path: Path):
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)
        server.state.registry_response = (200, {"orgs": [row(), row()]})
        records = port.list_orgs()
        assert [record.org_id for record in records] == [ORG_ID]
        assert records[0].creator is None
        assert server.state.token_requests[0]["client_id"] == "mobe"


@pytest.mark.parametrize(
    "rows",
    [
        [row(creator=OTHER_UID)],
        [row(type=[])],
        [row(), row(creator=UID)],
    ],
)
def test_list_rejects_foreign_or_inconsistent_rows(tmp_path: Path, rows):
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)
        server.state.registry_response = (200, {"orgs": rows})
        with pytest.raises(OrgRegistryUnavailable):
            port.list_orgs()


BASE = "/api/auth/mobe/org-registry/orgs"
VECTOR_ISSUER = "https://issuer.example.invalid"
VECTOR = (
    "mobe-org:v2:eyJhdXRob3JpdHlTZXJ2ZXJQdWJsaWMiOiJub2Rla2V5OjAxMDEwMTAxMDEwMTAxMDEwMTAx"
    "MDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEwMTAxMDEiLCJpc3N1ZXIiOiJodHRwczov"
    "L2lzc3Vlci5leGFtcGxlLmludmFsaWQiLCJtYWlsYm94SWQiOiJhYmNkZWZnaGlqa2xtbm9wcXJzdHV2Iiwib3"
    "JnSWQiOiIxMjM0NTY3OC0xMjM0LTQyMzQtODIzNC0xMjM0NTY3ODlhYmMifQ"
)


def test_exact_frozen_locator_and_human_mutation_routes(tmp_path: Path):
    from mobe.core.domain.cells.kinds.org.network.lifecycle.registry import validate_registry_locator

    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)

        def validate(locator, org_id, issuer):
            assert issuer == server.issuer
            validate_registry_locator(locator, org_id, VECTOR_ISSUER)

        port = make_registry_claim_port(home, issuer=server.issuer, validate_locator=validate)
        path = f"{BASE}/{ORG_ID}"
        server.state.registry_routes.update({
            ("GET", f"{BASE}/default"): (200, {"org": row(type="personal", creator=UID, joinAddress=VECTOR)}),
            ("GET", path): (200, {"org": row(creator=UID, joinAddress=VECTOR)}),
            ("GET", f"{path}/join-address"): (200, {"id": ORG_ID, "type": "group", "joinAddress": VECTOR}),
            ("POST", f"{path}/join-address"): (200, {"org": row(creator=UID, joinAddress=VECTOR)}),
            ("POST", f"{path}/members/self"): (201, {"orgId": ORG_ID, "memberUid": UID, "created": True}),
            ("POST", f"{path}/members/self/delete"): (200, {"orgId": ORG_ID, "memberUid": UID, "deleted": True}),
            ("POST", f"{path}/members/remove"): (200, {"orgId": ORG_ID, "memberUid": OTHER_UID, "deleted": True}),
            ("POST", f"{path}/delete"): (200, {"id": ORG_ID, "deleted": True}),
        })
        assert port.default_org().is_default_for_creator
        assert port.get_org(ORG_ID).creator == UID
        assert port.get_join_address(ORG_ID) == VECTOR
        port.set_join_address(ORG_ID, VECTOR)
        port.upsert_self(ORG_ID)
        port.delete_self(ORG_ID)
        port.remove_member(ORG_ID, OTHER_UID)
        port.delete_org(ORG_ID)

        assert [(method, route, body) for method, route, _, body in server.state.registry_requests] == [
            ("GET", f"{BASE}/default", None), ("GET", path, None), ("GET", f"{path}/join-address", None),
            ("POST", f"{path}/join-address", {"joinAddress": VECTOR}),
            ("POST", f"{path}/members/self", {}),
            ("POST", f"{path}/members/self/delete", {}),
            ("POST", f"{path}/members/remove", {"memberUid": OTHER_UID}),
            ("POST", f"{path}/delete", {}),
        ]
        assert len(server.state.token_requests) == 1
        assert all(auth.startswith("Bearer opaque-mobe-access-secret-") for _, _, auth, _ in server.state.registry_requests)


@pytest.mark.parametrize(
    ("org_id", "issuer"),
    [
        ("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", VECTOR_ISSUER),
        (ORG_ID, "https://foreign.example.invalid"),
    ],
)
def test_frozen_locator_rejects_foreign_uuid_or_issuer(org_id, issuer):
    from mobe.core.domain.cells.kinds.org.network.lifecycle.registry import validate_registry_locator

    with pytest.raises(ValueError, match="registry UUID and issuer"):
        validate_registry_locator(VECTOR, org_id, issuer)


def test_self_upsert_refuses_absent_registry_or_wrong_receipt_pair(tmp_path: Path):
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)
        key = ("POST", f"{BASE}/{ORG_ID}/members/self")
        server.state.registry_routes[key] = (404, {"error": "org_not_found"})
        with pytest.raises(OrgRegistryUnavailable, match="organization-not-registered"):
            port.upsert_self(ORG_ID)
        server.state.registry_routes[key] = (201, {"orgId": ORG_ID, "memberUid": OTHER_UID, "created": True})
        with pytest.raises(OrgRegistryUnavailable, match="response-invalid"):
            port.upsert_self(ORG_ID)
