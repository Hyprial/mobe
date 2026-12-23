# Decision record (E1 BetterAuth org-registry adapter tests, 2026-12-14):
# - Covers the frozen create-claim wire contract, opaque mobe access-token
#   transport/refresh/caching, strict response/payload/creator validation,
#   redirect refusal, timeout handling, secret-free errors, and resident
#   credential boundaries.
"""Wire contract, auth transport, error mapping, and boundary tests for E1 registry claim."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any
import uuid

import pytest

from mobe.core.app.daemon_wiring import org_registry_claim_factory
from mobe.identity import (
    IdentityCredential,
    IdentityCredentialPort,
    IdentityCredentialService,
    MailboxPrincipal,
    write_identity_credential,
)
from mobe.core.domain.cells.kinds.user.interface import (
    OrgRegistryClaimPort,
    OrgRegistryConflict,
    OrgRegistryError,
    OrgRegistryInvalidRequest,
    OrgRegistryNotLoggedIn,
    OrgRegistryPrincipalMismatch,
    OrgRegistryRateLimited,
    OrgRegistryUnavailable,
)

from .support import (
    OTHER_UID,
    OWNER,
    SECRET_ACCESS_PREFIX,
    SECRET_ERROR_BODY_MARKER,
    SECRET_REFRESH_PREFIX,
    UID,
    FakeBetterAuthOrgRegistryServer,
    make_registry_claim_port,
    seed_bound_home,
)


def _uuid4() -> str:
    return str(uuid.uuid4())


def _assert_secret_free(error: BaseException) -> None:
    text = f"{error!s} {error!r}"
    assert SECRET_ACCESS_PREFIX not in text
    assert SECRET_REFRESH_PREFIX not in text
    assert SECRET_ERROR_BODY_MARKER not in text
    assert error.__cause__ is None


def test_claim_created_and_existing_uses_opaque_mobe_token_and_caches_per_session(
    tmp_path: Path,
) -> None:
    org_id = _uuid4()
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)

        created = port.claim_org(org_id, org_type="group")
        assert created.outcome == "created"
        assert created.org.org_id == org_id
        assert created.org.org_type == "group"
        assert created.org.creator == UID
        assert created.org.created_at_ms > 0
        assert created.org.join_address is None

        existing = port.claim_org(org_id, org_type="group")
        assert existing.outcome == "existing"
        assert existing.org.org_id == org_id
        assert existing.org.org_type == "group"
        assert existing.org.creator == UID

        assert len(server.state.token_requests) == 1
        assert server.state.token_requests[0]["client_id"] == "mobe"
        assert len(server.state.claim_requests) == 2
        for sent in server.state.claim_requests:
            assert sent["body"] == {"id": org_id, "type": "group"}
            assert sent["authorization"].startswith(f"Bearer {SECRET_ACCESS_PREFIX}")
            assert SECRET_REFRESH_PREFIX not in sent["authorization"]
            assert SECRET_REFRESH_PREFIX not in sent["raw"]


def test_personal_collision_returns_verified_winner_without_error(
    tmp_path: Path,
) -> None:
    winner_id = _uuid4()
    loser_id = _uuid4()
    join_hint = "mobe-org:v2:hint-opaque-payload"
    with FakeBetterAuthOrgRegistryServer() as server:
        server.state.orgs_by_id[winner_id] = {
            "id": winner_id,
            "type": "personal",
            "creator": UID,
            "createdAt": 1734134400000,
            "joinAddress": join_hint,
        }
        server.state.personal_by_creator[UID] = winner_id
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)

        result = port.claim_org(loser_id, org_type="personal")
        assert result.outcome == "default_exists"
        assert result.org.org_id == winner_id
        assert result.org.org_type == "personal"
        assert result.org.creator == UID
        assert result.org.created_at_ms == 1734134400000
        assert result.org.join_address == join_hint

        server.state.orgs_by_id[winner_id]["creator"] = f"u.{UID}"
        prefixed = port.claim_org(loser_id, org_type="personal")
        assert prefixed.outcome == "default_exists"
        assert prefixed.org.org_id == winner_id
        assert prefixed.org.creator == f"u.{UID}"


@pytest.mark.parametrize(
    "remote_error",
    ("org_id_conflict", "org_type_mismatch", "org_claim_conflict"),
)
def test_unrelated_409_conflicts_fail_closed(tmp_path: Path, remote_error: str) -> None:
    org_id = _uuid4()
    with FakeBetterAuthOrgRegistryServer() as server:
        server.state.next_claim_override.append(
            (409, {"error": remote_error, "error_description": SECRET_ERROR_BODY_MARKER}, {})
        )
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)

        with pytest.raises(OrgRegistryConflict) as raised:
            port.claim_org(org_id, org_type="group")
        assert raised.value.remote_error == remote_error
        _assert_secret_free(raised.value)


def test_401_retries_once_with_forced_refresh_but_token_client_not_allowed_is_terminal(
    tmp_path: Path,
) -> None:
    org_id = _uuid4()
    with FakeBetterAuthOrgRegistryServer() as server:
        server.state.next_claim_override.append(
            (401, {"error": "invalid_token", "error_description": SECRET_ERROR_BODY_MARKER}, {})
        )
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)

        result = port.claim_org(org_id, org_type="group")
        assert result.outcome == "created"
        assert len(server.state.token_requests) == 2

        server.state.next_claim_override.append(
            (
                401,
                {
                    "error": "token_client_not_allowed",
                    "error_description": SECRET_ERROR_BODY_MARKER,
                },
                {},
            )
        )
        with pytest.raises(OrgRegistryNotLoggedIn) as raised:
            port.claim_org(_uuid4(), org_type="group")
        assert raised.value.detail == "token-client-not-allowed"
        assert raised.value.remote_error == "token_client_not_allowed"
        assert len(server.state.token_requests) == 2
        _assert_secret_free(raised.value)


def test_400_429_5xx_redirect_and_timeout_fail_closed_without_secret_leak(
    tmp_path: Path,
) -> None:
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)

        server.state.next_claim_override.append(
            (400, {"error": "invalid_request", "error_description": SECRET_ERROR_BODY_MARKER}, {})
        )
        with pytest.raises(OrgRegistryInvalidRequest) as bad_req:
            port.claim_org(_uuid4(), org_type="group")
        assert bad_req.value.remote_error == "invalid_request"
        _assert_secret_free(bad_req.value)

        server.state.next_claim_override.append(
            (429, {"error": "rate_limited", "retryAfterMs": 2500}, {})
        )
        with pytest.raises(OrgRegistryRateLimited) as limited:
            port.claim_org(_uuid4(), org_type="group")
        assert limited.value.retry_after_ms == 2500
        _assert_secret_free(limited.value)

        server.state.next_claim_override.append((503, {"error": SECRET_ERROR_BODY_MARKER}, {}))
        with pytest.raises(OrgRegistryUnavailable) as down:
            port.claim_org(_uuid4(), org_type="group")
        assert down.value.detail == "server-error"
        assert down.value.status_code == 503
        _assert_secret_free(down.value)

        server.state.next_claim_override.append(
            (302, {}, {"Location": "https://attacker.example/steal"})
        )
        with pytest.raises(OrgRegistryUnavailable) as redir:
            port.claim_org(_uuid4(), org_type="group")
        assert redir.value.detail == "redirect-refused"
        assert redir.value.status_code == 302
        _assert_secret_free(redir.value)

        server.state.delay_claim_seconds = 0.25
        with pytest.raises(OrgRegistryUnavailable) as timed_out:
            port.claim_org(_uuid4(), org_type="group", timeout=0.05)
        assert timed_out.value.detail == "timeout"
        assert timed_out.value.status_code is None
        _assert_secret_free(timed_out.value)


@pytest.mark.parametrize(
    "status,payload,org_type",
    [
        (201, {"outcome": "created", "org": {"id": "not-a-uuid", "type": "group", "creator": UID, "createdAt": 1, "joinAddress": None}}, "group"),
        (201, {"outcome": "created", "org": {"id": str(uuid.uuid4()), "type": "group", "creator": UID, "createdAt": 1, "joinAddress": None}}, "group"),
        (200, {"outcome": "created", "org": {"id": "MATCH", "type": "group", "creator": UID, "createdAt": 1, "joinAddress": None}}, "group"),
        (201, {"outcome": "created", "org": {"id": "MATCH", "type": "personal", "creator": UID, "createdAt": 1, "joinAddress": None}}, "group"),
        (201, {"outcome": "created", "org": {"id": "MATCH", "type": "group", "creator": OTHER_UID, "createdAt": 1, "joinAddress": None}}, "group"),
        (201, {"outcome": "created", "org": {"id": "MATCH", "type": "group", "creator": UID, "createdAt": True, "joinAddress": None}}, "group"),
        (409, {"error": "personal_org_exists", "org": {"id": str(uuid.uuid4()), "type": "personal", "creator": UID, "createdAt": 1, "joinAddress": None}}, "group"),
        (409, {"error": "personal_org_exists", "org": {"id": "MATCH", "type": "personal", "creator": UID, "createdAt": 1, "joinAddress": None}}, "personal"),
        (409, {"error": "personal_org_exists", "org": {"id": str(uuid.uuid4()), "type": "personal", "creator": OTHER_UID, "createdAt": 1, "joinAddress": None}}, "personal"),
        (201, b"{not valid json", "group"),
    ],
)
def test_malformed_or_mismatched_payloads_fail_closed(
    tmp_path: Path, status: int, payload: Any, org_type: str
) -> None:
    requested = _uuid4()
    if isinstance(payload, dict) and isinstance(payload.get("org"), dict):
        payload = {**payload, "org": dict(payload["org"])}
        if payload["org"].get("id") == "MATCH":
            payload["org"]["id"] = requested
    with FakeBetterAuthOrgRegistryServer() as server:
        server.state.next_claim_override.append((status, payload, {}))
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)

        with pytest.raises(OrgRegistryError) as raised:
            port.claim_org(requested, org_type=org_type)
        assert len(server.state.claim_requests) == 1
        assert raised.value.detail in (
            "response-invalid",
            "response-mismatch",
            "creator-mismatch",
        )
        if isinstance(raised.value, OrgRegistryUnavailable):
            assert raised.value.status_code == status
        _assert_secret_free(raised.value)


def test_outbound_input_validation_rejects_non_uuid4_and_invalid_type(
    tmp_path: Path,
) -> None:
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = make_registry_claim_port(home, issuer=server.issuer)

        with pytest.raises(ValueError):
            port.claim_org("not-a-uuid", org_type="group")
        with pytest.raises(ValueError):
            port.claim_org(str(uuid.uuid4()).upper(), org_type="group")
        with pytest.raises(ValueError):
            port.claim_org("00000000-0000-1000-8000-000000000000", org_type="group")
        with pytest.raises(ValueError):
            port.claim_org(_uuid4(), org_type="other")
        assert server.state.claim_requests == []


def test_identity_generation_change_mid_flight_fails_closed(tmp_path: Path) -> None:
    org_id = _uuid4()
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer, generation=1)

        def rotate_generation(_body: object) -> None:
            write_identity_credential(
                IdentityCredential(
                    version=1,
                    issuer=server.issuer,
                    refresh_token=f"{SECRET_REFRESH_PREFIX}99",
                    obtained_at="2026-12-14T00:01:00+00:00",
                    identity_generation=2,
                ),
                home / "secrets" / "login.json",
            )

        server.state.on_claim_received = rotate_generation
        port = make_registry_claim_port(home, issuer=server.issuer, generation=1)

        with pytest.raises(OrgRegistryPrincipalMismatch) as raised:
            port.claim_org(org_id, org_type="group")
        _assert_secret_free(raised.value)


def test_registry_port_boundaries_composition_factory_and_t11_scan(
    tmp_path: Path,
) -> None:
    forbidden = {
        "url",
        "issuer",
        "transport",
        "token",
        "access_token",
        "refresh_token",
        "creator",
        "uid",
        "owner",
        "headers",
        "body",
        "meta",
    }
    sig = inspect.signature(OrgRegistryClaimPort.claim_org)
    assert set(sig.parameters) == {"self", "org_id", "org_type", "timeout"}
    assert not (set(sig.parameters) & forbidden)
    for param in sig.parameters.values():
        assert param.kind != inspect.Parameter.VAR_KEYWORD

    assert callable(getattr(IdentityCredentialPort, "create_org_registry_claim", None))
    assert callable(getattr(IdentityCredentialService, "create_org_registry_claim", None))
    with pytest.raises(TypeError):
        IdentityCredentialService().create_org_registry_claim(
            tmp_path,
            resolve_principal=lambda: MailboxPrincipal(
                issuer="https://issuer.example", uid=UID, owner=OWNER, generation=1
            ),
        )

    org_id = _uuid4()
    with FakeBetterAuthOrgRegistryServer() as server:
        home = seed_bound_home(tmp_path, server.issuer)
        port = org_registry_claim_factory(
            home,
            lambda: MailboxPrincipal(
                issuer=server.issuer, uid=UID, owner=OWNER, generation=1
            ),
        )
        claimed = port.claim_org(org_id, org_type="group")
        assert claimed.outcome == "created"
        assert claimed.org.org_id == org_id

    from tests.shell.login.device.test_boundaries import (
        _SRC_ROOT,
        _daemon_credential_sources,
        _identity_credential_offenders,
    )

    sources = _daemon_credential_sources(_SRC_ROOT / "mobe")
    assert _identity_credential_offenders(sources) == {}
