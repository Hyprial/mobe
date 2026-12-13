# Decision record:
# - Protocol-v7 local stdio wire operations for P2 BetterAuth mailbox delivery:
#   mailbox-seal, mailbox-open, correlated derive-client-key with timeout/cancel,
#   and bound invite-create over existing membership_request.
# - All exceptions use static redacted messages and never echo payload,
#   ciphertext, invite links, PSK, or private keys.
"""Protocol-v7 mailbox wire operations mixin for ForwardingSidecarController."""

from __future__ import annotations

import base64
import math
import threading
import time
import uuid
from collections.abc import Mapping
from typing import Any

from ..policy import (
    CANONICAL_NODEKEY,
    FORWARD_PROTOCOL_VERSION,
    ZERO_NODEKEY,
    ForwardingSidecarError,
)

MAILBOX_CANCELLED = "CANCELLED"
MAILBOX_TIMEOUT = "SIDECAR_TIMEOUT"

_MAX_PAYLOAD_BYTES = 64 * 1024
_MAX_CIPHERTEXT_LEN = 128 * 1024
_MAX_SAFE_INT = (1 << 53) - 1
_POLL_SLICE_SECONDS = 0.02
_STALE_CAPACITY = 64
_STALE_MAX_AGE_SECONDS = 60.0
_SEAL_BINDING_KEYS = frozenset(
    {"requestId", "mailboxId", "org", "uid", "owner", "devicePublicKey", "expiresAtMs"}
)
_OPEN_BINDING_KEYS = frozenset({"requestId", "mailboxId", "org", "uid"})
_SEALED_EVENT_KEYS = frozenset(
    {"v", "event", "requestId", "authorityServerPublic", "ciphertext"}
)
_OPENED_EVENT_KEYS = frozenset({"v", "event", "requestId", "expiresAtMs", "payload"})


def _utf8_byte_len(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return None


def _valid_id(value: object, maximum: int) -> bool:
    size = _utf8_byte_len(value)
    return size is not None and 0 < size <= maximum


def _valid_opaque_owner(value: object) -> bool:
    return _valid_id(value, 1024)


def _valid_bare_uid(value: object) -> bool:
    size = _utf8_byte_len(value)
    return (
        size is not None
        and 0 < size <= 1024
        and isinstance(value, str)
        and not value.startswith("user:")
    )


def _valid_nodekey(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(CANONICAL_NODEKEY.fullmatch(value))
        and value != ZERO_NODEKEY
    )


def _valid_positive_int(value: object) -> bool:
    return type(value) is int and 0 < value <= _MAX_SAFE_INT


def _valid_unpadded_b64url(value: object, maximum: int) -> bool:
    if not isinstance(value, str) or not value or len(value) > maximum or "=" in value:
        return False
    pad = "=" * ((4 - len(value) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(value + pad)
    except (ValueError, TypeError):
        return False
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") == value


def _validate_timeout(timeout: float | None, default: float) -> float:
    if timeout is None:
        return default
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ForwardingSidecarError("Invalid sidecar timeout.", code="BAD_REQUEST")
    return float(timeout)


def validate_seal_binding(binding: object) -> dict[str, Any]:
    """Validate and normalize the closed mailbox-seal binding mapping."""
    if not isinstance(binding, Mapping) or set(binding) != _SEAL_BINDING_KEYS:
        raise ForwardingSidecarError("Invalid mailbox-seal binding.", code="BAD_REQUEST")
    if (
        not _valid_id(binding["requestId"], 128)
        or not _valid_id(binding["mailboxId"], 128)
        or not _valid_id(binding["org"], 1024)
        or not _valid_bare_uid(binding["uid"])
        or not _valid_opaque_owner(binding["owner"])
        or not _valid_nodekey(binding["devicePublicKey"])
        or not _valid_positive_int(binding["expiresAtMs"])
    ):
        raise ForwardingSidecarError("Invalid mailbox-seal binding.", code="BAD_REQUEST")
    return {
        "requestId": str(binding["requestId"]),
        "mailboxId": str(binding["mailboxId"]),
        "org": str(binding["org"]),
        "uid": str(binding["uid"]),
        "owner": str(binding["owner"]),
        "devicePublicKey": str(binding["devicePublicKey"]),
        "expiresAtMs": int(binding["expiresAtMs"]),
    }


def validate_open_binding(binding: object) -> dict[str, str]:
    """Validate and normalize the closed mailbox-open binding mapping."""
    if not isinstance(binding, Mapping) or set(binding) != _OPEN_BINDING_KEYS:
        raise ForwardingSidecarError("Invalid mailbox-open binding.", code="BAD_REQUEST")
    if (
        not _valid_id(binding["requestId"], 128)
        or not _valid_id(binding["mailboxId"], 128)
        or not _valid_id(binding["org"], 1024)
        or not _valid_bare_uid(binding["uid"])
    ):
        raise ForwardingSidecarError("Invalid mailbox-open binding.", code="BAD_REQUEST")
    return {
        "requestId": str(binding["requestId"]),
        "mailboxId": str(binding["mailboxId"]),
        "org": str(binding["org"]),
        "uid": str(binding["uid"]),
    }


def validate_bound_invite_params(
    *,
    operation_id: object,
    tailnet_id: object,
    space_id: object,
    expires_at_ms: object,
    bound_owner: object,
    bound_subject: object,
    bound_client_public: object,
) -> dict[str, Any]:
    """Validate and construct closed invite-create params bound to owner + sub + derived key."""
    if (
        not _valid_id(operation_id, 128)
        or not _valid_id(tailnet_id, 1024)
        or not _valid_id(space_id, 1024)
        or not _valid_positive_int(expires_at_ms)
        or not _valid_opaque_owner(bound_owner)
        or not _valid_bare_uid(bound_subject)
        or not _valid_nodekey(bound_client_public)
    ):
        raise ForwardingSidecarError("Invalid bound invite parameters.", code="BAD_REQUEST")
    return {
        "operationId": str(operation_id),
        "tailnetId": str(tailnet_id),
        "spaceId": str(space_id),
        "expiresAtMs": int(expires_at_ms),
        "boundOwner": str(bound_owner),
        "boundSubject": str(bound_subject),
        "boundClientPublic": str(bound_client_public),
    }


class MailboxWireMixin:
    """Correlated protocol-v7 mailbox-seal, mailbox-open, and bound invite-create."""

    def _record_stale_request(self, request_id: str) -> None:
        self._ensure_response_state()
        with self._response_condition:
            stale = getattr(self, "_stale_service_requests", None)
            if not isinstance(stale, dict):
                stale = {}
                self._stale_service_requests = stale
            now = time.monotonic()
            stale[request_id] = now
            while len(stale) > _STALE_CAPACITY:
                stale.pop(next(iter(stale)))
            cutoff = now - _STALE_MAX_AGE_SECONDS
            for stale_id, recorded_at in tuple(stale.items()):
                if recorded_at < cutoff:
                    stale.pop(stale_id, None)
            self._response_condition.notify_all()

    def _await_correlated(
        self,
        request_id: str,
        *,
        deadline: float,
        cancel: threading.Event | None,
        op_label: str,
    ) -> dict[str, Any]:
        while True:
            if cancel is not None and cancel.is_set():
                self._record_stale_request(request_id)
                raise ForwardingSidecarError(
                    f"Sidecar {op_label} operation cancelled.",
                    code=MAILBOX_CANCELLED,
                )
            now = time.monotonic()
            if now >= deadline:
                self._record_stale_request(request_id)
                raise ForwardingSidecarError(
                    f"Sidecar {op_label} operation timed out.",
                    code=MAILBOX_TIMEOUT,
                )
            slice_deadline = (
                min(deadline, now + _POLL_SLICE_SECONDS)
                if cancel is not None
                else deadline
            )
            try:
                return self._await_response(
                    lambda candidate: candidate.get("requestId") == request_id,
                    deadline=slice_deadline,
                )
            except ForwardingSidecarError as error:
                if str(error) != "forwarding sidecar response timed out":
                    raise
                if cancel is not None and cancel.is_set():
                    self._record_stale_request(request_id)
                    raise ForwardingSidecarError(
                        f"Sidecar {op_label} operation cancelled.",
                        code=MAILBOX_CANCELLED,
                    ) from error
                if time.monotonic() >= deadline:
                    self._record_stale_request(request_id)
                    raise ForwardingSidecarError(
                        f"Sidecar {op_label} operation timed out.",
                        code=MAILBOX_TIMEOUT,
                    ) from error

    def _require_request_id_capability(self) -> None:
        if not getattr(self, "_forwarding_request_ids", False):
            raise ForwardingSidecarError(
                "Forwarding sidecar does not advertise forwarding-request-id-v1.",
                code="SIDECAR_PROTOCOL_MISMATCH",
            )

    def derive_client_key_correlated(
        self,
        server_public: str,
        *,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> str:
        """Correlated derive-client-key with monotonic timeout and cancellation."""
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar derive-client-key operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        if not getattr(self, "_client_key_derivation_capable", False):
            raise ForwardingSidecarError(
                "SIDECAR_CLIENT_KEY_DERIVATION_UNSUPPORTED: forwarding sidecar "
                "does not advertise client-key-derivation-v1 with "
                "forwarding-request-id-v1",
                code="SIDECAR_PROTOCOL_MISMATCH",
            )
        if not _valid_nodekey(server_public):
            raise ForwardingSidecarError(
                "Invalid serverPublic for derive-client-key.", code="BAD_REQUEST"
            )
        wait = _validate_timeout(timeout, self._timeout)
        request_id = uuid.uuid4().hex
        write_lock = getattr(self, "_write_lock", self._lock)
        with write_lock:
            if cancel is not None and cancel.is_set():
                raise ForwardingSidecarError(
                    "Sidecar derive-client-key operation cancelled.",
                    code=MAILBOX_CANCELLED,
                )
            self._send(
                {
                    "v": FORWARD_PROTOCOL_VERSION,
                    "op": "derive-client-key",
                    "requestId": request_id,
                    "serverPublic": server_public,
                }
            )
        event = self._await_correlated(
            request_id,
            deadline=time.monotonic() + wait,
            cancel=cancel,
            op_label="derive-client-key",
        )
        if event.get("event") == "error":
            code = str(event.get("code") or "BAD_REQUEST")
            raise ForwardingSidecarError("Derive client key failed.", code=code)
        if (
            event.get("event") != "client-key-derived"
            or event.get("serverPublic") != server_public
            or not _valid_nodekey(event.get("clientPublic"))
        ):
            raise ForwardingSidecarError(
                "Invalid client-key-derived event.", code="BAD_REQUEST"
            )
        return str(event["clientPublic"])

    def mailbox_seal(
        self,
        *,
        binding: Mapping[str, Any],
        payload: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, str]:
        """Seal an invite payload into a NodePrivate authenticated box."""
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar mailbox-seal operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        self._require_request_id_capability()
        normalized_binding = validate_seal_binding(binding)
        payload_len = _utf8_byte_len(payload)
        if payload_len is None or payload_len == 0 or payload_len > _MAX_PAYLOAD_BYTES:
            raise ForwardingSidecarError(
                "Invalid mailbox-seal payload.", code="BAD_REQUEST"
            )
        wait = _validate_timeout(timeout, self._timeout)
        request_id = uuid.uuid4().hex
        write_lock = getattr(self, "_write_lock", self._lock)
        with write_lock:
            if cancel is not None and cancel.is_set():
                raise ForwardingSidecarError(
                    "Sidecar mailbox-seal operation cancelled.",
                    code=MAILBOX_CANCELLED,
                )
            self._send(
                {
                    "v": FORWARD_PROTOCOL_VERSION,
                    "op": "mailbox-seal",
                    "requestId": request_id,
                    "binding": normalized_binding,
                    "payload": payload,
                }
            )
        event = self._await_correlated(
            request_id,
            deadline=time.monotonic() + wait,
            cancel=cancel,
            op_label="mailbox-seal",
        )
        if event.get("event") == "error":
            code = str(event.get("code") or "BAD_REQUEST")
            raise ForwardingSidecarError("Mailbox seal failed.", code=code)
        if (
            event.get("event") != "mailbox-sealed"
            or set(event) != _SEALED_EVENT_KEYS
            or not _valid_nodekey(event.get("authorityServerPublic"))
            or not _valid_unpadded_b64url(event.get("ciphertext"), _MAX_CIPHERTEXT_LEN)
        ):
            raise ForwardingSidecarError(
                "Invalid mailbox-sealed response.", code="BAD_REQUEST"
            )
        return {
            "authorityServerPublic": str(event["authorityServerPublic"]),
            "ciphertext": str(event["ciphertext"]),
        }

    def mailbox_open(
        self,
        *,
        authority_server_public: str,
        binding: Mapping[str, Any],
        ciphertext: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Open and verify a NodePrivate authenticated box against pinned authority."""
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar mailbox-open operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        self._require_request_id_capability()
        if not _valid_nodekey(authority_server_public):
            raise ForwardingSidecarError(
                "Invalid authorityServerPublic for mailbox-open.", code="BAD_REQUEST"
            )
        normalized_binding = validate_open_binding(binding)
        if not _valid_unpadded_b64url(ciphertext, _MAX_CIPHERTEXT_LEN):
            raise ForwardingSidecarError(
                "Invalid mailbox-open ciphertext.", code="BAD_REQUEST"
            )
        wait = _validate_timeout(timeout, self._timeout)
        request_id = uuid.uuid4().hex
        write_lock = getattr(self, "_write_lock", self._lock)
        with write_lock:
            if cancel is not None and cancel.is_set():
                raise ForwardingSidecarError(
                    "Sidecar mailbox-open operation cancelled.",
                    code=MAILBOX_CANCELLED,
                )
            self._send(
                {
                    "v": FORWARD_PROTOCOL_VERSION,
                    "op": "mailbox-open",
                    "requestId": request_id,
                    "authorityServerPublic": authority_server_public,
                    "binding": normalized_binding,
                    "ciphertext": ciphertext,
                }
            )
        event = self._await_correlated(
            request_id,
            deadline=time.monotonic() + wait,
            cancel=cancel,
            op_label="mailbox-open",
        )
        if event.get("event") == "error":
            code = str(event.get("code") or "BAD_REQUEST")
            raise ForwardingSidecarError("Mailbox open failed.", code=code)
        opened_len = _utf8_byte_len(event.get("payload"))
        if (
            event.get("event") != "mailbox-opened"
            or set(event) != _OPENED_EVENT_KEYS
            or not _valid_positive_int(event.get("expiresAtMs"))
            or opened_len is None
            or opened_len == 0
            or opened_len > _MAX_PAYLOAD_BYTES
        ):
            raise ForwardingSidecarError(
                "Invalid mailbox-opened response.", code="BAD_REQUEST"
            )
        return {
            "expiresAtMs": int(event["expiresAtMs"]),
            "payload": str(event["payload"]),
        }

    def create_bound_invite(
        self,
        *,
        operation_id: str,
        tailnet_id: str,
        space_id: str,
        expires_at_ms: int,
        bound_owner: str,
        bound_subject: str,
        bound_client_public: str,
        timeout: float | None = None,
        cancel: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Issue an invite-create bound to verified preferred_username, sub, and derived key."""
        if cancel is not None and cancel.is_set():
            raise ForwardingSidecarError(
                "Sidecar create-bound-invite operation cancelled.",
                code=MAILBOX_CANCELLED,
            )
        params = validate_bound_invite_params(
            operation_id=operation_id,
            tailnet_id=tailnet_id,
            space_id=space_id,
            expires_at_ms=expires_at_ms,
            bound_owner=bound_owner,
            bound_subject=bound_subject,
            bound_client_public=bound_client_public,
        )
        return self.membership_request("invite-create", params, timeout=timeout)
