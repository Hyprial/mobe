# Decision record (P2 BetterAuth authority CredentialIssuerPort, 2026-12-09):
# - Reuses P1 org.invite workflow (default_bootstrap, bootstrap_yaml,
#   InviteLink, encode_invite, store_org_invite), authorization
#   (ACTION_INVITE / RESOURCE_ORG_MEMBERS), deleted/unbound/sub-org parent
#   checks, and <=3600s inner/outer TTL cap.
# - Outer token, digest, and timestamps are persisted privately under
#   <MOBE_HOME>/state/org/request-mailbox/issuances/ keyed by deterministic
#   operationId before tailnet port invite so retries (including crash
#   after OrgFS store_org_invite but before mailbox_seal) reuse the exact same
#   outer token/digest and inner InviteV3 without emitting duplicate invites.
# - Enforces dual-field identity separation and tailnet slice 2 verified device
#   binding (2026-12-12): preferred_username is passed as P1 bound_owner and
#   envelope owner; verified_sub is passed as bound_subject and envelope uid;
#   verified per-authority derived devicePublicKey is passed as
#   bound_client_public and persisted in retry state. Issuance routes strictly
#   through service._tailnet_port().invite with InviteGrant(space_id,
#   expires_at_ms, bound_owner, bound_subject, bound_client_public) and no
#   fallback. Missing, invalid, zero, or mismatched bindings are refused without
#   ever downgrading to bearer.
# - V2 seals to the directory UUID via the existing opaque binding.org field.
#   Output is strictly IssuedCredentialReply; tokens, invite links, addresses,
#   and ciphertexts are never logged.
"""Authority-side P2 BetterAuth CredentialIssuerPort implementation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
import hashlib
import threading
from typing import Any, Protocol

from mobe.identity import (
    ACTION_INVITE,
    RESOURCE_ORG_MEMBERS,
    InviteLink,
    bootstrap_yaml,
    default_bootstrap,
    encode_invite,
)
from mobe.kernel import ipc_errors

from ..binding import store_org_invite
from ..create.sub_org import sub_org_binding, walk_parent_chain
from ..lifecycle.binding import refuse_deleted_or_unbound
from .address import validate_nodekey, validate_org_id
from .invitations.ledger import reserved_invitation_refusal
from .policy import read_accept_requests
from .ports import InvitationProof, IssuedCredentialReply
from .store import (
    MailboxStoreError,
    REPLY_BINDING_VERSION,
    mailbox_space_lock,
    read_issuance_state,
    write_issuance_state,
)

_MAX_INVITE_TTL_SECONDS = 3600.0
MIN_REPLY_CIPHERTEXT_CHARS = 16
MAX_REPLY_CIPHERTEXT_CHARS = 32_768


class SidecarMailboxPort(Protocol):
    """Sidecar boundary preserving ``mailbox_seal`` for sealed credential replies."""

    def mailbox_seal(
        self,
        *,
        binding: Mapping[str, Any],
        payload: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> Mapping[str, Any]: ...


def _iso_utc_from_ms(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=UTC).isoformat().replace("+00:00", "Z")


def _resolve_sidecar_mailbox(
    app: Any,
    override: SidecarMailboxPort | Callable[[], SidecarMailboxPort] | None,
) -> SidecarMailboxPort:
    from ..service import OrgNetworkError

    if override is not None:
        return override() if callable(override) else override
    configured = getattr(app, "_sidecar_mailbox", None)
    if configured is not None:
        return configured() if callable(configured) else configured
    starter = getattr(app, "_start_forwarding_supervisor", None)
    if callable(starter):
        starter()
    supervisor = getattr(app, "_forwarding_supervisor", None)
    if supervisor is not None:
        if callable(getattr(supervisor, "mailbox_seal", None)):
            return supervisor
        nested = getattr(supervisor, "mailbox", None)
        if nested is not None and callable(getattr(nested, "mailbox_seal", None)):
            return nested
    raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar mailbox adapter unavailable.")


def _validate_verified_binding_inputs(
    *,
    verified_sub: object,
    preferred_username: object,
    device_public_key: object,
) -> tuple[str, str, str]:
    from ..service import OrgNetworkError

    if (
        not isinstance(verified_sub, str)
        or not verified_sub
        or verified_sub.strip() != verified_sub
        or verified_sub.startswith("user:")
        or any(ch.isspace() or ord(ch) < 0x20 for ch in verified_sub)
    ):
        raise OrgNetworkError("INVITE_INVALID", "verified subject binding is required")
    if not isinstance(preferred_username, str) or not preferred_username:
        raise OrgNetworkError("INVITE_INVALID", "verified owner binding is required")
    try:
        checked_dev = validate_nodekey(device_public_key, "devicePublicKey")
    except ValueError as error:
        raise OrgNetworkError("INVITE_INVALID", str(error)) from error
    return verified_sub, preferred_username, checked_dev


def _validate_saved_binding(
    saved: Mapping[str, Any],
    *,
    space_id: str,
    acl_space_id: str,
    tailnet_id: str,
    mailbox_id: str,
    request_id: str,
    verified_sub: str,
    preferred_username: str,
    device_public_key: str,
) -> None:
    from ..service import OrgNetworkError

    expected = {
        "spaceId": space_id,
        "aclSpaceId": acl_space_id,
        "tailnetId": tailnet_id,
        "mailboxId": mailbox_id,
        "requestId": request_id,
        "sub": verified_sub,
        "preferredUsername": preferred_username,
        "devicePublicKey": device_public_key,
    }
    for key, value in expected.items():
        if saved.get(key) != value:
            raise OrgNetworkError("OPERATION_CONFLICT", f"operationId binding mismatch on {key}")


def _validate_tailnet_invite(
    created: Any,
    *,
    tailnet_id: str,
    space_id: str,
    preferred_username: str,
    verified_sub: str,
    device_public_key: str,
) -> dict[str, Any]:
    from ..service import OrgNetworkError

    raw = created.get("invite") if isinstance(created, Mapping) else None
    if not isinstance(raw, Mapping):
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", "tailnet invite returned no invite")
    invite = dict(raw)
    invite_id = invite.get("inviteId")
    exp_ms = invite.get("expiresAtMs")
    if not isinstance(invite_id, str) or not invite_id or type(exp_ms) is not int or exp_ms <= 0:
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", "tailnet bound invite metadata invalid")
    if invite.get("tailnetId") not in (None, tailnet_id) or invite.get("spaceId") not in (None, space_id):
        raise OrgNetworkError("INVITE_INVALID", "tailnet bound invite scope mismatch")
    for container in (created, invite):
        for field, expected in (
            ("boundOwner", preferred_username),
            ("boundSubject", verified_sub),
            ("boundClientPublic", device_public_key),
        ):
            actual = container.get(field)
            if actual is not None and actual != expected:
                raise OrgNetworkError("OPERATION_CONFLICT", f"tailnet bound invite {field} mismatch")
    return invite


def replay_bound_invite(port, target, saved: Mapping[str, Any], *, deadline: float | None) -> dict[str, Any]:
    """Recover the exact sidecar result using the immutable journal request."""
    from mobe.core.runtime.ports import InviteGrant, Op, TailnetError

    from ..service import OrgNetworkError

    try:
        created = port.invite(
            target,
            InviteGrant(
                space_id=saved["spaceId"],
                expires_at_ms=saved["expiresAtMs"],
                bound_owner=saved["preferredUsername"],
                bound_subject=saved["sub"],
                bound_client_public=saved["devicePublicKey"],
                existing_member=saved.get("seatVersion") is not None,
            ),
            Op(operation_id=saved["operationId"], deadline=deadline),
        ).to_dict()
    except TailnetError as error:
        raise OrgNetworkError(error.code, str(error), error.details) from error
    return _validate_tailnet_invite(
        created, tailnet_id=saved["tailnetId"], space_id=saved["spaceId"],
        preferred_username=saved["preferredUsername"], verified_sub=saved["sub"],
        device_public_key=saved["devicePublicKey"],
    )


def issue_bound_credential(
    service: Any,
    *,
    sidecar_mailbox: SidecarMailboxPort,
    operation_id: str,
    org: str,
    space_id: str,
    tailnet_id: str,
    mailbox_id: str,
    verified_sub: str,
    preferred_username: str,
    device_public_key: str,
    request_id: str,
    invitation: InvitationProof | None = None,
    existing_member: bool = False,
    seat_version: Callable[..., tuple[str, dict[str, Any] | None]] | None = None,
) -> IssuedCredentialReply:
    """Issue a P1 org invite bound to ``(preferred_username, verified_sub, device_public_key)`` and seal it."""

    from mobe.core.runtime.ports import Scope

    from ..service import OrgNetworkError

    checked_sub, checked_owner, checked_dev = _validate_verified_binding_inputs(
        verified_sub=verified_sub,
        preferred_username=preferred_username,
        device_public_key=device_public_key,
    )
    if getattr(service, "_network_isolated", False):
        raise OrgNetworkError("MEMBERSHIP_NOT_INITIALIZED", "Tailnet sidecar unavailable.")
    service._require_allows(org=org, action=ACTION_INVITE, resource=RESOURCE_ORG_MEMBERS)
    space = service._require_space(org)
    if space.space_id != space_id:
        raise OrgNetworkError("INVITE_INVALID", "org directory space mismatch")
    try:
        org_id = validate_org_id(space_id)
    except ValueError as error:
        raise OrgNetworkError("INVITE_INVALID", "organization directory has no committed UUID") from error
    record = service._require_device_record()
    address = service._own_address()
    if address is None:
        raise OrgNetworkError(
            "DEVICE_ADDRESS_UNAVAILABLE",
            "the forwarding sidecar has not written this device's Tailcat address yet",
        )
    acl_space = service._require_acl_space(org)
    refuse_deleted_or_unbound(service, org, space.space_id)
    sub_parent, _ = sub_org_binding(service._fs, service._home, org, space_id=space.space_id)
    if sub_parent is not None:
        sub_ctx = walk_parent_chain(service, child_org=org, parent_org=sub_parent)
        expected_tailnet_id = sub_ctx.tailnet_id
        scope = Scope(
            local_scope_id=space.space_id,
            tailnet_id=sub_ctx.tailnet_id,
            owns_network=False,
            parent_scope_id=sub_ctx.parent_space_id,
        )
    else:
        expected_tailnet_id = space.space_id
        scope = Scope(local_scope_id=space.space_id)
    if expected_tailnet_id != tailnet_id:
        raise OrgNetworkError("INVITE_INVALID", "tailnet scope mismatch")

    workflow_yaml = bootstrap_yaml(default_bootstrap())
    workflow_sha256 = hashlib.sha256(workflow_yaml.encode("utf-8")).hexdigest()
    now_dt = service._now()
    now_ms = int(now_dt.timestamp() * 1000)
    if invitation and invitation.expires_at_ms <= now_ms:
        raise OrgNetworkError(ipc_errors.REQUEST_EXPIRED, "Invitation expired.")

    try:
        with mailbox_space_lock(service._home, space.space_id):
            saved = read_issuance_state(service._home, space.space_id, operation_id)
            if saved is not None:
                _validate_saved_binding(
                    saved,
                    space_id=space.space_id,
                    acl_space_id=acl_space.space_id,
                    tailnet_id=tailnet_id,
                    mailbox_id=mailbox_id,
                    request_id=request_id,
                    verified_sub=checked_sub,
                    preferred_username=checked_owner,
                    device_public_key=checked_dev,
                )
                if saved.get("invitationNonce") != (invitation.nonce if invitation else None):
                    raise OrgNetworkError("OPERATION_CONFLICT", "Invitation proof changed.")
                if invitation and saved["expiresAtMs"] > invitation.expires_at_ms:
                    raise OrgNetworkError("OPERATION_CONFLICT", "Invitation deadline changed.")
                if saved.get("seatWithdrawal"):
                    raise OrgNetworkError("OPERATION_CONFLICT", "The seat invitation was withdrawn.")
                if saved.get("replyBindingVersion") != REPLY_BINDING_VERSION:
                    raise OrgNetworkError(ipc_errors.REQUEST_EXPIRED, "Submit a fresh request using the organization address.")

            current_seat = None
            if seat_version is not None:
                code, current_seat = seat_version(
                    space_id=space_id, tailnet_id=tailnet_id, owner=checked_owner, verified_sub=checked_sub,
                )
                if code:
                    if saved is not None and saved.get("seatVersion") is not None and code == "MEMBER_CONFLICT":
                        code = "OPERATION_CONFLICT"
                    raise OrgNetworkError(code, "Organization seat verification failed.")
                if existing_member and current_seat is None:
                    raise OrgNetworkError("MEMBER_REVOKED", "Organization membership was revoked before issuance.")
                if current_seat is None and invitation is None and not read_accept_requests(service._fs, space.space_id):
                    raise OrgNetworkError(
                        ipc_errors.ORG_REQUESTS_CLOSED,
                        f"org {org!r} is not accepting join requests",
                    )
            if current_seat is not None and current_seat["aclSpaceId"] != acl_space.space_id:
                raise OrgNetworkError("MEMBER_CONFLICT", "Organization ACL binding changed.")
            if saved is not None and saved.get("seatVersion") != current_seat:
                raise OrgNetworkError("OPERATION_CONFLICT", "Organization seat changed after issuance.")
            if saved is None:
                ttl_seconds = min(_MAX_INVITE_TTL_SECONDS, float(service._invite_ttl_seconds))
                expires_at_ms = int((now_dt + timedelta(seconds=ttl_seconds)).timestamp() * 1000)
                if invitation:
                    expires_at_ms = min(expires_at_ms, invitation.expires_at_ms)
                token = service._new_token()
                token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
                saved = write_issuance_state(
                    service._home,
                    {
                        "operationId": operation_id,
                        "replyBindingVersion": REPLY_BINDING_VERSION,
                        **({"invitationNonce": invitation.nonce} if invitation else {}),
                        "org": org,
                        "spaceId": space.space_id,
                        "aclSpaceId": acl_space.space_id,
                        "tailnetId": tailnet_id,
                        "mailboxId": mailbox_id,
                        "requestId": request_id,
                        "sub": checked_sub,
                        "preferredUsername": checked_owner,
                        "devicePublicKey": checked_dev,
                        "token": token,
                        "tokenDigest": token_digest,
                        "issuedAtIso": now_dt.isoformat(),
                        "expiresAtIso": _iso_utc_from_ms(expires_at_ms),
                        "expiresAtMs": expires_at_ms,
                        "workflowSha256": workflow_sha256,
                        "seatVersion": current_seat,
                        "inviteStored": False,
                        "storedInviteId": None,
                    },
                )
            prepare = getattr(service, "_prepare_tailnet", None)
            if callable(prepare):
                prepare()
            tailnet_invite = replay_bound_invite(
                service._tailnet_port(), service._bind_scope(scope), saved,
                deadline=getattr(service, "_membership_timeout", None),
            )
            invite_id = str(tailnet_invite["inviteId"])
            if saved.get("storedInviteId") not in (None, invite_id):
                raise OrgNetworkError("OPERATION_CONFLICT", "Invitation changed on replay.")
            if saved.get("storedInviteId") is None:
                saved = write_issuance_state(service._home, {**saved, "storedInviteId": invite_id})

            effective_expires_at_ms = min(int(saved["expiresAtMs"]), int(tailnet_invite["expiresAtMs"]))
            if effective_expires_at_ms <= now_ms:
                raise OrgNetworkError("INVITE_EXPIRED", "bound invite has expired")
            effective_expires_at_iso = _iso_utc_from_ms(effective_expires_at_ms)

            token = str(saved["token"])
            token_digest = str(saved["tokenDigest"])
            link = InviteLink(
                org=org,
                space_id=space.space_id,
                acl_space_id=acl_space.space_id,
                inviter=record.owner,
                inviter_device=record.device_id,
                inviter_address=address,
                token=token,
                workflow_yaml=workflow_yaml,
                workflow_sha256=workflow_sha256,
                expires_at=effective_expires_at_iso,
                tailnet=tailnet_invite,
                parent_org=sub_parent,
            )

            if saved.get("inviteStored") is not True:
                store_org_invite(
                    service,
                    org,
                    token_digest,
                    {
                        "org": org,
                        "inviteId": invite_id,
                        "inviter": record.owner,
                        "inviterDevice": record.device_id,
                        "tokenDigest": token_digest,
                        "workflowSha256": workflow_sha256,
                        "createdAt": str(saved["issuedAtIso"]),
                        "expiresAt": effective_expires_at_iso,
                    },
                )
                write_issuance_state(service._home, {**saved, "inviteStored": True})

            payload = encode_invite(link)
            if invitation:
                refusal = reserved_invitation_refusal(service._home, saved, now_ms=int(service._now().timestamp() * 1000))
                if refusal:
                    service._tailnet_port().withdraw_invitation(tailnet_id, invite_id, operation_id)
                    raise OrgNetworkError(refusal, "Invitation can no longer be used.")
                payload = invitation.grant_prefix + payload
            sealed = sidecar_mailbox.mailbox_seal(
                binding={
                    "requestId": request_id,
                    "mailboxId": mailbox_id,
                    "org": org_id,
                    "uid": verified_sub,
                    "owner": preferred_username,
                    "devicePublicKey": device_public_key,
                    "expiresAtMs": effective_expires_at_ms,
                },
                payload=payload,
            )
    except MailboxStoreError as error:
        raise OrgNetworkError("AUTHORITY_UNREACHABLE", str(error)) from error

    ciphertext = sealed.get("ciphertext") if isinstance(sealed, Mapping) else None
    if (
        not isinstance(ciphertext, str)
        or len(ciphertext) < MIN_REPLY_CIPHERTEXT_CHARS
        or len(ciphertext) > MAX_REPLY_CIPHERTEXT_CHARS
    ):
        raise OrgNetworkError(
            "AUTHORITY_UNREACHABLE",
            "sidecar mailbox_seal returned invalid or oversized ciphertext",
        )

    service._log("info", "org", "org.request.invite_issued", org=org, spaceId=space.space_id)
    return IssuedCredentialReply(
        reply_ciphertext=ciphertext,
        expires_at_ms=effective_expires_at_ms,
    )


class OrgCredentialIssuer:
    """Concrete ``CredentialIssuerPort`` bridging ``OrgNetworkService`` and ``SidecarMailboxPort``."""

    def __init__(
        self,
        *,
        service_factory: Callable[[], Any],
        sidecar_mailbox: SidecarMailboxPort | Callable[[], SidecarMailboxPort],
        seat_version: Callable[..., tuple[str, dict[str, Any] | None]] | None = None,
    ) -> None:
        self._service_factory = service_factory
        self._sidecar_mailbox = sidecar_mailbox
        self._seat_version = seat_version

    def issue_and_encrypt(
        self,
        *,
        operation_id: str,
        org: str,
        space_id: str,
        tailnet_id: str,
        mailbox_id: str,
        verified_sub: str,
        preferred_username: str,
        device_public_key: str,
        request_id: str,
        invitation: InvitationProof | None = None,
        existing_member: bool = False,
    ) -> IssuedCredentialReply:
        service = self._service_factory()
        sidecar = self._sidecar_mailbox() if callable(self._sidecar_mailbox) else self._sidecar_mailbox
        return issue_bound_credential(
            service,
            sidecar_mailbox=sidecar,
            operation_id=operation_id,
            org=org,
            space_id=space_id,
            tailnet_id=tailnet_id,
            mailbox_id=mailbox_id,
            verified_sub=verified_sub,
            preferred_username=preferred_username,
            device_public_key=device_public_key,
            request_id=request_id,
            seat_version=self._seat_version,
            invitation=invitation,
            existing_member=existing_member,
        )


def build_org_credential_issuer(
    app: Any,
    *,
    sidecar_mailbox: SidecarMailboxPort | Callable[[], SidecarMailboxPort] | None = None,
    service_factory: Callable[[], Any],
    seat_version: Callable[..., tuple[str, dict[str, Any] | None]] | None = None,
) -> OrgCredentialIssuer:
    """Composition-root factory for the authority-side BetterAuth ``CredentialIssuerPort``."""

    def resolve_sidecar() -> SidecarMailboxPort:
        return _resolve_sidecar_mailbox(app, sidecar_mailbox)

    return OrgCredentialIssuer(
        service_factory=service_factory,
        sidecar_mailbox=resolve_sidecar,
        seat_version=seat_version,
    )


__all__ = [
    "OrgCredentialIssuer",
    "SidecarMailboxPort",
    "build_org_credential_issuer",
    "issue_bound_credential",
]
