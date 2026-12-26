"""Encoding and validation of the existing v1 user delivery wire frames."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict

from mobe.core.runtime.ports.interface import UserDeliveryRequest, UserDeliveryResult, optional_receipt_text
from mobe.kernel import message_limits

_logger = logging.getLogger(__name__)


def encode_user_delivery(request: UserDeliveryRequest) -> bytes:
    return json.dumps(
        {"schema": "mobe-user-delivery/v1", **asdict(request)},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def decode_user_delivery(payload: bytes) -> UserDeliveryRequest:
    raw = json.loads(payload)
    if not isinstance(raw, dict) or raw.get("schema") != "mobe-user-delivery/v1":
        raise ValueError("unsupported user-delivery frame schema")
    request = UserDeliveryRequest(
        message_id=_string(raw.get("message_id"), "message_id"),
        idempotency_key=_string(raw.get("idempotency_key"), "idempotency_key"),
        owner=_string(raw.get("owner"), "owner"),
        sender=_string(raw.get("sender"), "sender"),
        message=_string(raw.get("message"), "message"),
        conversation_id=_string(raw.get("conversation_id"), "conversation_id"),
        attempt_id=optional_receipt_text(raw.get("attempt_id")),
    )
    found = message_limits.user_delivery_overflow(request)
    if found is not None:
        _logger.warning(
            "user_delivery.frame_refused field=%s size=%d limit=%d", found.field, found.size, found.limit
        )
        raise ValueError("user-delivery frame is over the shared length limit")
    return request


def encode_user_result(result: UserDeliveryResult) -> bytes:
    return json.dumps(
        {"schema": "mobe-user-delivery-result/v1", **asdict(result)},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def decode_user_result(payload: bytes) -> UserDeliveryResult:
    raw = json.loads(payload)
    if not isinstance(raw, dict) or raw.get("schema") != "mobe-user-delivery-result/v1":
        raise ValueError("unsupported user-delivery result schema")
    return UserDeliveryResult(
        message_id=_string(raw.get("message_id"), "message_id"),
        accepted=raw.get("accepted") is True,
        native_message_id=optional_receipt_text(raw.get("native_message_id")),
        duplicate=raw.get("duplicate") is True,
        code=optional_receipt_text(raw.get("code")),
        message=optional_receipt_text(raw.get("message")),
        definitely_not_sent=raw.get("definitely_not_sent") is True,
    )


def _string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value
