"""BetterAuth HTTP v1.2 wire contract and fail-closed unconfigured placeholder.

Decisions recorded here instead of inline:

* ``BetterAuthMailboxWireContract`` implements ``mailbox-http-contract.md`` v1.2
  (2026-12-09) verbatim under ``/api/auth/mobe/org-request``.
* Both user-plane and authority-plane routes authenticate via
  ``Authorization: Bearer <value>``.  BetterAuth ``mobe`` access tokens are
  opaque strings, so ``verify_access_token_claims`` checks only non-empty
  header-safe token syntax and never assumes a JWT; identity claims (``sub``
  and opaque non-empty ``preferred_username``) are verified on the RS256 proof
  JWT by the authority-side JWKS verifier.
* Exact v1.2 wire boundaries enforced at this single boundary: 22-char base64url
  ``mailboxId`` and ``requestId``, ``mbc_`` + 43-char base64url capability,
  16-byte canonical unpadded base64url ``nonce`` (22 chars), 32-byte canonical
  ``nodekey:<64-lowercase-hex>`` <-> 43-char canonical unpadded base64url
  ``devicePublicKey``, 16..32768-char canonical unpadded base64url
  ``replyCiphertext``, terminal status ``completed`` (never ``consumed``), and
  lowercase ``[a-z0-9_]{1,64}`` refuse ``reason`` preserved verbatim.
* ``UnconfiguredMailboxWireContract`` remains exported for explicit fail-closed
  testing without guessing routes.
"""

from __future__ import annotations

import base64
import re
from typing import Any

from ....interface import (
    MailboxPurpose,
    MailboxClosed,
    MailboxCreated,
    MailboxHttpRequest,
    MailboxPrincipalMismatch,
    MailboxReplyReceipt,
    MailboxRequestItem,
    MailboxRequestPage,
    MailboxRequestReceipt,
    MailboxRequestView,
    MailboxUnavailable,
)

BETTERAUTH_MAILBOX_BASE_PATH = "/api/auth/mobe/org-request"
MAX_REPLY_CIPHERTEXT_CHARS = 32768
MIN_REPLY_CIPHERTEXT_CHARS = 16
_WIRE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
_CAPABILITY_RE = re.compile(r"^mbc_[A-Za-z0-9_-]{43}$")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_REFUSE_REASON_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_NODEKEY_RE = re.compile(r"^nodekey:[0-9a-f]{64}$")
_NON_DECISION_STATUSES = frozenset({"pending", "completed", "expired", "closed"})
_ALL_REQUEST_STATUSES = frozenset(
    {"pending", "replied", "completed", "refused", "expired", "closed"}
)
_READ_REQUIRED_KEYS = frozenset(
    {
        "requestId",
        "mailboxId",
        "status",
        "createdAt",
        "expiresAt",
        "repliedAt",
        "replyCiphertext",
        "reason",
    }
)


def _is_canonical_b64url(
    value: Any,
    *,
    min_len: int,
    max_len: int,
    exact_bytes: int | None = None,
) -> bool:
    if not isinstance(value, str) or not (min_len <= len(value) <= max_len):
        return False
    if len(value) % 4 == 1 or not _B64URL_RE.fullmatch(value):
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError:
        return False
    if exact_bytes is not None and len(raw) != exact_bytes:
        return False
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") == value


def _require_outbound_id(name: str, value: str) -> str:
    if not isinstance(value, str) or not _WIRE_ID_RE.fullmatch(value):
        raise ValueError(f"{name} must be 22 base64url characters")
    return value


def _require_inbound_id(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not _WIRE_ID_RE.fullmatch(value):
        raise MailboxUnavailable("response-invalid")
    return value


def _require_outbound_nonce(value: str) -> str:
    if not _is_canonical_b64url(value, min_len=22, max_len=22, exact_bytes=16):
        raise ValueError("nonce must be canonical base64url encoding 16 bytes")
    return value


def _nodekey_to_wire_base64url(value: str) -> str:
    if not isinstance(value, str) or not _NODEKEY_RE.fullmatch(value):
        raise ValueError("device_public_key must be canonical nodekey:<64-lowercase-hex>")
    raw = bytes.fromhex(value[8:])
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _require_outbound_ciphertext(value: str | None) -> str:
    if not _is_canonical_b64url(
        value,
        min_len=MIN_REPLY_CIPHERTEXT_CHARS,
        max_len=MAX_REPLY_CIPHERTEXT_CHARS,
    ):
        raise ValueError(
            "reply_ciphertext must be canonical base64url of 16 to 32768 characters"
        )
    assert isinstance(value, str)
    return value


def _require_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise MailboxUnavailable("response-invalid")
    return payload


def _require_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise MailboxUnavailable("response-invalid")
    return value


def _optional_str(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise MailboxUnavailable("response-invalid")
    return value


def _optional_positive_int(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise MailboxUnavailable("response-invalid")
    return value


def _require_positive_int(data: dict[str, Any], key: str) -> int:
    value = _optional_positive_int(data, key)
    if value is None:
        raise MailboxUnavailable("response-invalid")
    return value


def _normalize_refuse_reason(error_code: str | None) -> str:
    if not isinstance(error_code, str) or not error_code.strip():
        raise ValueError("reason is required for refuse reply")
    normalized = error_code.strip().lower()
    if not _REFUSE_REASON_RE.fullmatch(normalized):
        raise ValueError("reason must match [a-z0-9_]{1,64}")
    return normalized


class BetterAuthMailboxWireContract:
    """Concrete BetterAuth HTTP v1.2 wire adapter for ``OrgRequestMailboxService``."""

    def build_create_mailbox(self, purpose: MailboxPurpose) -> MailboxHttpRequest:
        return MailboxHttpRequest(
            method="POST",
            path=f"{BETTERAUTH_MAILBOX_BASE_PATH}/mailbox",
            json_body={"purpose": purpose},
        )

    def parse_create_mailbox(
        self, issuer: str, status: int, payload: Any
    ) -> tuple[MailboxCreated, str]:
        if status != 201:
            raise MailboxUnavailable("response-invalid")
        data = _require_dict(payload)
        capability = _require_str(data, "capability")
        if not _CAPABILITY_RE.fullmatch(capability):
            raise MailboxUnavailable("response-invalid")
        created = MailboxCreated(
            mailbox_id=_require_inbound_id(data, "mailboxId"),
            issuer=issuer,
            created_at_ms=_require_positive_int(data, "createdAt"),
            expires_at_ms=_optional_positive_int(data, "expiresAt"),
        )
        return created, capability

    def build_post_request(
        self, mailbox_id: str, *, device_public_key: str, nonce: str
    ) -> MailboxHttpRequest:
        safe_mailbox = _require_outbound_id("mailbox_id", mailbox_id)
        wire_key = _nodekey_to_wire_base64url(device_public_key)
        safe_nonce = _require_outbound_nonce(nonce)
        return MailboxHttpRequest(
            method="POST",
            path=f"{BETTERAUTH_MAILBOX_BASE_PATH}/request",
            json_body={
                "mailboxId": safe_mailbox,
                "devicePublicKey": wire_key,
                "nonce": safe_nonce,
            },
        )

    def parse_post_request(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestReceipt:
        _ = mailbox_id
        if status not in (200, 201):
            raise MailboxUnavailable("response-invalid")
        data = _require_dict(payload)
        req_status = _require_str(data, "status")
        if status == 201 and req_status != "pending":
            raise MailboxUnavailable("response-invalid")
        if status == 200 and req_status not in ("pending", "replied"):
            raise MailboxUnavailable("response-invalid")
        created_at = _require_positive_int(data, "createdAt")
        expires_at = _require_positive_int(data, "expiresAt")
        if expires_at <= created_at:
            raise MailboxUnavailable("response-invalid")
        return MailboxRequestReceipt(
            mailbox_id=_require_inbound_id(data, "mailboxId"),
            request_id=_require_inbound_id(data, "requestId"),
            status=req_status,
            expires_at_ms=expires_at,
            created_at_ms=created_at,
        )

    def build_read_request(
        self, mailbox_id: str, request_id: str
    ) -> MailboxHttpRequest:
        _require_outbound_id("mailbox_id", mailbox_id)
        safe_id = _require_outbound_id("request_id", request_id)
        return MailboxHttpRequest(
            method="GET",
            path=f"{BETTERAUTH_MAILBOX_BASE_PATH}/request/{safe_id}",
        )

    def parse_read_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxRequestView:
        _ = (mailbox_id, request_id)
        if status != 200:
            raise MailboxUnavailable("response-invalid")
        data = _require_dict(payload)
        if not _READ_REQUIRED_KEYS <= set(data):
            raise MailboxUnavailable("response-invalid")
        req_status = _require_str(data, "status")
        created_at = _require_positive_int(data, "createdAt")
        expires_at = _require_positive_int(data, "expiresAt")
        if expires_at <= created_at:
            raise MailboxUnavailable("response-invalid")
        replied_at = _optional_positive_int(data, "repliedAt")
        reply_ciphertext = _optional_str(data, "replyCiphertext")
        reason = _optional_str(data, "reason")
        if req_status == "replied":
            if (
                replied_at is None
                or reason is not None
                or not _is_canonical_b64url(
                    reply_ciphertext,
                    min_len=MIN_REPLY_CIPHERTEXT_CHARS,
                    max_len=MAX_REPLY_CIPHERTEXT_CHARS,
                )
            ):
                raise MailboxUnavailable("response-invalid")
            decision: str | None = "approved"
            error_code: str | None = None
        elif req_status == "refused":
            if (
                reply_ciphertext is not None
                or reason is None
                or not _REFUSE_REASON_RE.fullmatch(reason)
            ):
                raise MailboxUnavailable("response-invalid")
            decision = "rejected"
            error_code = reason
        elif req_status in _NON_DECISION_STATUSES:
            if reply_ciphertext is not None or reason is not None:
                raise MailboxUnavailable("response-invalid")
            if req_status == "pending" and replied_at is not None:
                raise MailboxUnavailable("response-invalid")
            decision = None
            error_code = None
        else:
            raise MailboxUnavailable("response-invalid")
        return MailboxRequestView(
            mailbox_id=_require_inbound_id(data, "mailboxId"),
            request_id=_require_inbound_id(data, "requestId"),
            status=req_status,
            decision=decision,
            reply_ciphertext=reply_ciphertext,
            error_code=error_code,
            retry_after_ms=None,
            expires_at_ms=expires_at,
            created_at_ms=created_at,
            replied_at_ms=replied_at,
            reason=reason,
        )

    def build_list_requests(
        self,
        mailbox_id: str,
        *,
        status: str = "pending",
        cursor: str | None = None,
        limit: int | None = None,
    ) -> MailboxHttpRequest:
        _require_outbound_id("mailbox_id", mailbox_id)
        _ = cursor
        if status not in ("pending", "all"):
            raise ValueError("status must be 'pending' or 'all'")
        query: list[tuple[str, str]] = [("status", status)]
        if limit is not None:
            if type(limit) is not int or not (1 <= limit <= 200):
                raise ValueError("limit must be an integer between 1 and 200")
            query.append(("limit", str(limit)))
        return MailboxHttpRequest(
            method="GET",
            path=f"{BETTERAUTH_MAILBOX_BASE_PATH}/mailbox/requests",
            query=tuple(query),
        )

    def parse_list_requests(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestPage:
        _ = mailbox_id
        if status != 200:
            raise MailboxUnavailable("response-invalid")
        data = _require_dict(payload)
        returned_mailbox = _require_inbound_id(data, "mailboxId")
        raw_items = data.get("requests")
        if not isinstance(raw_items, list):
            raise MailboxUnavailable("response-invalid")
        items: list[MailboxRequestItem] = []
        for entry in raw_items:
            row = _require_dict(entry)
            row_status = _require_str(row, "status")
            if row_status not in _ALL_REQUEST_STATUSES:
                raise MailboxUnavailable("response-invalid")
            raw_key = _require_str(row, "devicePublicKey")
            if not _is_canonical_b64url(raw_key, min_len=43, max_len=43, exact_bytes=32):
                raise MailboxUnavailable("response-invalid")
            raw_nonce = _require_str(row, "nonce")
            if not _is_canonical_b64url(raw_nonce, min_len=22, max_len=22, exact_bytes=16):
                raise MailboxUnavailable("response-invalid")
            created_at = _require_positive_int(row, "createdAt")
            expires_at = _require_positive_int(row, "expiresAt")
            if expires_at <= created_at:
                raise MailboxUnavailable("response-invalid")
            proof = _optional_str(row, "proof")
            if row_status == "pending" and proof is None:
                raise MailboxUnavailable("response-invalid")
            if row_status != "pending" and proof is not None:
                raise MailboxUnavailable("response-invalid")
            items.append(
                MailboxRequestItem(
                    mailbox_id=returned_mailbox,
                    request_id=_require_inbound_id(row, "requestId"),
                    status=row_status,
                    request_jwt=proof,
                    created_at_ms=created_at,
                    expires_at_ms=expires_at,
                    uid=_require_str(row, "uid"),
                    device_public_key=raw_key,
                    nonce=raw_nonce,
                    replied_at_ms=_optional_positive_int(row, "repliedAt"),
                )
            )
        return MailboxRequestPage(
            mailbox_id=returned_mailbox,
            items=tuple(items),
            next_cursor=None,
        )

    def build_reply_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        decision: str,
        reply_ciphertext: str | None,
        error_code: str | None,
        retry_after_ms: int | None,
    ) -> MailboxHttpRequest:
        _require_outbound_id("mailbox_id", mailbox_id)
        _ = retry_after_ms
        safe_id = _require_outbound_id("request_id", request_id)
        if decision in ("approve", "approved"):
            body: dict[str, Any] = {
                "decision": "approve",
                "replyCiphertext": _require_outbound_ciphertext(reply_ciphertext),
            }
        elif decision in ("refuse", "rejected"):
            body = {
                "decision": "refuse",
                "reason": _normalize_refuse_reason(error_code),
            }
        else:
            raise ValueError(
                "decision must be 'approve', 'approved', 'refuse', or 'rejected'"
            )
        return MailboxHttpRequest(
            method="POST",
            path=f"{BETTERAUTH_MAILBOX_BASE_PATH}/request/{safe_id}/reply",
            json_body=body,
        )

    def parse_reply_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxReplyReceipt:
        _ = request_id
        if status not in (200, 201):
            raise MailboxUnavailable("response-invalid")
        data = _require_dict(payload)
        reply_status = _require_str(data, "status")
        if reply_status not in ("replied", "refused"):
            raise MailboxUnavailable("response-invalid")
        return MailboxReplyReceipt(
            mailbox_id=mailbox_id,
            request_id=_require_inbound_id(data, "requestId"),
            status=reply_status,
            replied_at_ms=_require_positive_int(data, "repliedAt"),
        )

    def build_close_mailbox(self, mailbox_id: str) -> MailboxHttpRequest:
        _require_outbound_id("mailbox_id", mailbox_id)
        return MailboxHttpRequest(
            method="POST",
            path=f"{BETTERAUTH_MAILBOX_BASE_PATH}/mailbox/close",
            json_body=None,
        )

    def parse_close_mailbox(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxClosed:
        _ = mailbox_id
        if status != 200:
            raise MailboxUnavailable("response-invalid")
        data = _require_dict(payload)
        if data.get("closed") is not True:
            raise MailboxUnavailable("response-invalid")
        return MailboxClosed(
            mailbox_id=_require_inbound_id(data, "mailboxId"),
            closed=True,
        )

    def authority_auth_header(self, capability: str) -> tuple[str, str]:
        return ("Authorization", f"Bearer {capability}")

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


class UnconfiguredMailboxWireContract:
    """Fail-closed placeholder contract refusing calls without a configured wire contract."""

    def _refuse(self) -> Any:
        raise MailboxUnavailable("wire-contract-unconfigured")

    def build_create_mailbox(self, purpose: MailboxPurpose) -> MailboxHttpRequest:
        return self._refuse()

    def parse_create_mailbox(
        self, issuer: str, status: int, payload: Any
    ) -> tuple[MailboxCreated, str]:
        return self._refuse()

    def build_post_request(
        self, mailbox_id: str, *, device_public_key: str, nonce: str
    ) -> MailboxHttpRequest:
        return self._refuse()

    def parse_post_request(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestReceipt:
        return self._refuse()

    def build_read_request(
        self, mailbox_id: str, request_id: str
    ) -> MailboxHttpRequest:
        return self._refuse()

    def parse_read_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxRequestView:
        return self._refuse()

    def build_list_requests(
        self,
        mailbox_id: str,
        *,
        status: str = "pending",
        cursor: str | None = None,
        limit: int | None = None,
    ) -> MailboxHttpRequest:
        return self._refuse()

    def parse_list_requests(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxRequestPage:
        return self._refuse()

    def build_reply_request(
        self,
        mailbox_id: str,
        request_id: str,
        *,
        decision: str,
        reply_ciphertext: str | None,
        error_code: str | None,
        retry_after_ms: int | None,
    ) -> MailboxHttpRequest:
        return self._refuse()

    def parse_reply_request(
        self, mailbox_id: str, request_id: str, status: int, payload: Any
    ) -> MailboxReplyReceipt:
        return self._refuse()

    def build_close_mailbox(self, mailbox_id: str) -> MailboxHttpRequest:
        return self._refuse()

    def parse_close_mailbox(
        self, mailbox_id: str, status: int, payload: Any
    ) -> MailboxClosed:
        return self._refuse()

    def authority_auth_header(self, capability: str) -> tuple[str, str]:
        return self._refuse()

    def verify_access_token_claims(
        self,
        access_token: str,
        *,
        expected_issuer: str,
        expected_uid: str,
        expected_owner: str,
    ) -> None:
        self._refuse()


__all__ = [
    "BETTERAUTH_MAILBOX_BASE_PATH",
    "BetterAuthMailboxWireContract",
    "MAX_REPLY_CIPHERTEXT_CHARS",
    "MIN_REPLY_CIPHERTEXT_CHARS",
    "UnconfiguredMailboxWireContract",
]
