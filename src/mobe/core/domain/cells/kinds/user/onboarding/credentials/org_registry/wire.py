# Decision record (E1 BetterAuth org-registry wire contract, 2026-12-14):
# - Implements POST /api/auth/mobe/org-registry/orgs per
#   org-registry-claim-checkpoint.md (C2 worker freeze).
# - Enforces canonical lowercase UUID4 IDs, strict {id, type} request bodies,
#   exact request/response ID and type agreement on 201 created / 200 existing,
#   own-account default collision (409 personal_org_exists with winning row)
#   only for personal claims with a different winning UUID, and fail-closed
#   rejection of unrelated 409 conflicts, creator mismatches, or malformed rows.
# - Opaque mobe access token validation matches BetterAuthMailboxWireContract:
#   non-empty trimmed header-safe token without assuming JWT format.
"""BetterAuth HTTP wire contract for organization UUID claim."""

from __future__ import annotations

from typing import Any

from ....interface import (
    MailboxHttpRequest,
    MailboxPrincipalMismatch,
    OrgRegistryClaimResult,
    OrgRegistryConflict,
    OrgRegistryRecord,
    OrgRegistryType,
    OrgRegistryUnavailable,
    is_canonical_uuid4,
)

BETTERAUTH_ORG_REGISTRY_BASE_PATH = "/api/auth/mobe/org-registry"
_VALID_TYPES = frozenset({"personal", "group"})
_TERMINAL_CONFLICT_ERRORS = frozenset(
    {"org_id_conflict", "org_type_mismatch", "org_claim_conflict"}
)


def _canonical_uid(value: str) -> str:
    stripped = value.strip()
    return stripped[2:] if stripped.startswith("u.") else stripped


def _parse_org_row(
    raw: Any,
    *,
    expected_creator_uid: str,
) -> OrgRegistryRecord:
    if not isinstance(raw, dict):
        raise OrgRegistryUnavailable("response-invalid")
    org_id = raw.get("id")
    org_type = raw.get("type")
    creator = raw.get("creator")
    created_at = raw.get("createdAt")
    join_address = raw.get("joinAddress")
    if not is_canonical_uuid4(org_id):
        raise OrgRegistryUnavailable("response-invalid")
    if org_type not in _VALID_TYPES:
        raise OrgRegistryUnavailable("response-invalid")
    if not isinstance(creator, str) or not creator.strip() or creator.strip() != creator:
        raise OrgRegistryUnavailable("response-invalid")
    if any(ord(ch) < 0x20 for ch in creator):
        raise OrgRegistryUnavailable("response-invalid")
    if _canonical_uid(creator) != _canonical_uid(expected_creator_uid):
        raise OrgRegistryUnavailable("creator-mismatch")
    if type(created_at) is not int or created_at <= 0:
        raise OrgRegistryUnavailable("response-invalid")
    if join_address is not None:
        if (
            not isinstance(join_address, str)
            or not join_address.strip()
            or join_address.strip() != join_address
            or any(ord(ch) < 0x20 for ch in join_address)
        ):
            raise OrgRegistryUnavailable("response-invalid")
    try:
        return OrgRegistryRecord(
            org_id=org_id,
            org_type=org_type,
            creator=creator,
            created_at_ms=created_at,
            join_address=join_address,
        )
    except ValueError:
        raise OrgRegistryUnavailable("response-invalid") from None


class BetterAuthOrgRegistryWireContract:
    """Concrete BetterAuth HTTP wire adapter for ``OrgRegistryClaimService``."""

    def build_claim_org(
        self, org_id: str, org_type: OrgRegistryType
    ) -> MailboxHttpRequest:
        if not is_canonical_uuid4(org_id):
            raise ValueError("org_id must be a canonical lowercase UUID4")
        if org_type not in _VALID_TYPES:
            raise ValueError("org_type must be 'personal' or 'group'")
        return MailboxHttpRequest(
            method="POST",
            path=f"{BETTERAUTH_ORG_REGISTRY_BASE_PATH}/orgs",
            json_body={"id": org_id, "type": org_type},
        )

    def parse_claim_org(
        self,
        *,
        requested_id: str,
        requested_type: OrgRegistryType,
        expected_creator_uid: str,
        status: int,
        payload: Any,
    ) -> OrgRegistryClaimResult:
        if not isinstance(payload, dict):
            raise OrgRegistryUnavailable("response-invalid")
        if status == 201:
            if payload.get("outcome") != "created":
                raise OrgRegistryUnavailable("response-invalid")
            record = _parse_org_row(
                payload.get("org"), expected_creator_uid=expected_creator_uid
            )
            if record.org_id != requested_id or record.org_type != requested_type:
                raise OrgRegistryUnavailable("response-mismatch")
            return OrgRegistryClaimResult(outcome="created", org=record)
        if status == 200:
            if payload.get("outcome") != "existing":
                raise OrgRegistryUnavailable("response-invalid")
            record = _parse_org_row(
                payload.get("org"), expected_creator_uid=expected_creator_uid
            )
            if record.org_id != requested_id or record.org_type != requested_type:
                raise OrgRegistryUnavailable("response-mismatch")
            return OrgRegistryClaimResult(outcome="existing", org=record)
        if status == 409:
            wire_error = payload.get("error")
            if wire_error == "personal_org_exists":
                if requested_type != "personal":
                    raise OrgRegistryUnavailable("response-invalid")
                record = _parse_org_row(
                    payload.get("org"), expected_creator_uid=expected_creator_uid
                )
                if record.org_type != "personal" or record.org_id == requested_id:
                    raise OrgRegistryUnavailable("response-invalid")
                return OrgRegistryClaimResult(outcome="default_exists", org=record)
            if isinstance(wire_error, str) and wire_error in _TERMINAL_CONFLICT_ERRORS:
                raise OrgRegistryConflict(
                    wire_error.replace("_", "-"),
                    status_code=409,
                    remote_error=wire_error,
                )
            raise OrgRegistryConflict("state-conflict", status_code=409)
        raise OrgRegistryUnavailable("unexpected-status")

    def verify_access_token_claims(
        self,
        access_token: str,
        *,
        expected_issuer: str,
        expected_uid: str,
        expected_owner: str,
    ) -> None:
        _ = (expected_issuer, expected_uid, expected_owner)
        if (
            not isinstance(access_token, str)
            or not access_token.strip()
            or access_token.strip() != access_token
            or any(ord(ch) < 0x20 for ch in access_token)
        ):
            raise MailboxPrincipalMismatch("token-claims-invalid")


__all__ = [
    "BETTERAUTH_ORG_REGISTRY_BASE_PATH",
    "BetterAuthOrgRegistryWireContract",
]
