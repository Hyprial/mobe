"""Zenoh endpoint and sender for the user-delivery port."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any, Protocol
from uuid import uuid4

from mobe.core.runtime.ports.interface import (
    LEGACY_USER_DELIVERY_ABSENT, Registration, UserDeliveryIngress, UserDeliveryRequest,
    UserDeliveryResult, is_user_target,
)
from mobe.kernel import AdmissionResult, ipc_errors, is_user_id_segment, message_limits
from .frames import decode_user_delivery, decode_user_result, encode_user_delivery, encode_user_result


def _user_sender(sender: str) -> bool:
    return is_user_target(sender) or is_user_id_segment(sender)


class DeliverySample(Protocol):
    @property
    def payload(self) -> bytes: ...


class UserDeliverySession(Protocol):
    def put(self, key: str, payload: bytes) -> None: ...
    def get(self, key_expr: str, *, timeout: float) -> Iterable[DeliverySample]: ...
    def subscribe(
        self, key_expr: str, callback: Callable[[DeliverySample], None]
    ) -> Registration: ...
    def declare_queryable(
        self, key_expr: str, handler: Callable[[str], bytes | None]
    ) -> Registration: ...


class UserDeliveryKeys(Protocol):
    def decode_identity(self, value: str) -> str: ...
    def user_delivery(self, owner: str, message_id: str) -> str: ...
    def user_delivery_any(self) -> str: ...
    def user_receipt(self, sender: str, message_id: str) -> str: ...
    def user_receipt_any(self) -> str: ...
    def user_status(self, owner: str, sender: str, key: str) -> str: ...
    def user_status_any(self) -> str: ...


class ZenohUserDeliveryEndpoint:
    """Receiver daemon endpoint; non-owning daemons ignore the delivery."""

    def __init__(
        self,
        session: UserDeliverySession,
        authority: UserDeliveryIngress,
        *,
        keys: UserDeliveryKeys,
    ) -> None:
        self._keys = keys
        self._authority = authority
        self._registrations: list[Registration] = []
        try:
            self._registrations.append(session.declare_queryable(
                self._keys.user_status_any(), self._status
            ))
            self._registrations.append(session.declare_queryable(
                self._keys.user_receipt_any(), self._receipt
            ))
            self._registrations.append(session.subscribe(
                self._keys.user_delivery_any(), self._on_delivery
            ))
        except BaseException as error:
            for registration in reversed(self._registrations):
                try:
                    registration.close()
                except Exception as cleanup_error:
                    error.add_note(f"user delivery registration cleanup: {type(cleanup_error).__name__}")
            if not self._authority.close():
                error.add_note("user delivery accepted effects still draining")
            raise

    def _on_delivery(self, sample: DeliverySample) -> None:
        try:
            request = decode_user_delivery(sample.payload)
        except (ValueError, RecursionError):
            return
        if _user_sender(request.sender):
            return
        admission = self._authority.admit(request)
        if admission is not AdmissionResult.ACCEPTED:
            raise RuntimeError(f"user delivery ingress rejected: {admission.value}")

    def _receipt(self, selector: str) -> bytes | None:
        key = selector.split("?", 1)[0]
        try:
            _, sender_segment, attempt_segment = key.rsplit("/", 2)
            sender = self._keys.decode_identity(sender_segment)
            attempt_id = self._keys.decode_identity(attempt_segment)
            if _user_sender(sender) or self._keys.user_receipt(sender, attempt_id) != key:
                return None
        except ValueError:
            return None
        result = self._authority.receipt(attempt_id, sender=sender)
        return encode_user_result(result) if result is not None else None

    def _status(self, selector: str) -> bytes | None:
        key = selector.split("?", 1)[0]
        try:
            _, owner_segment, sender_segment, operation_segment = key.rsplit("/", 3)
            owner = self._keys.decode_identity(owner_segment)
            sender = self._keys.decode_identity(sender_segment)
            operation = self._keys.decode_identity(operation_segment)
            if _user_sender(sender) or self._keys.user_status(owner, sender, operation) != key:
                return None
        except ValueError:
            return None
        if not self._authority.status_owns(owner):
            return None
        result = self._authority.receipt_for_key(operation, sender=sender)
        if result is None:
            result = UserDeliveryResult(
                operation, False, code=LEGACY_USER_DELIVERY_ABSENT,
                definitely_not_sent=True,
            )
        return encode_user_result(result) if result is not None else None

    def close(self) -> None:
        for registration in reversed(self._registrations):
            registration.close()
        if not self._authority.close():
            raise TimeoutError("user delivery effects still hold accepted requests")


class ZenohUserDeliveryTransport:
    """Sender daemon transport waiting for the receiver daemon's true result."""

    def __init__(
        self,
        session: UserDeliverySession,
        *,
        keys: UserDeliveryKeys,
        receipt_timeout: float = 3.0,
        logger: Any | None = None,
    ) -> None:
        self._session = session
        self._keys = keys
        self._receipt_timeout = receipt_timeout
        self._logger = logger

    def deliver(self, request: UserDeliveryRequest) -> UserDeliveryResult:
        """Send once and poll for the receipt of this attempt until its own deadline.

        A send or a poll that timed out decides nothing: the request may have arrived.
        """

        if _user_sender(request.sender):
            return UserDeliveryResult(
                request.message_id, False, code=ipc_errors.TARGET_UNRESOLVED, definitely_not_sent=True,
            )
        found = message_limits.user_delivery_overflow(request)
        if found is not None:
            self._safe_log(
                "warn", "user-delivery.refused", field=found.field, size=found.size, limit=found.limit
            )
            return UserDeliveryResult(
                request.message_id, False, code=ipc_errors.INVALID_ARGUMENT,
                message=f"{found.field} is over the shared length limit", definitely_not_sent=True,
            )
        self._safe_log(
            "info",
            "user-delivery.attempted",
            messageId=request.message_id,
            owner=request.owner,
            sender=request.sender,
            conversationId=request.conversation_id,
        )
        attempt_id = uuid4().hex
        outgoing = replace(request, attempt_id=attempt_id)
        try:
            self._session.put(
                self._keys.user_delivery(request.owner, request.message_id),
                encode_user_delivery(outgoing),
            )
        except TimeoutError:
            self._safe_log("warn", "user-delivery.send_unconfirmed", messageId=request.message_id)
        receipt_key = self._keys.user_receipt(request.sender, attempt_id)
        deadline = time.monotonic() + self._receipt_timeout
        while time.monotonic() < deadline:
            timeout = min(0.2, max(0.01, deadline - time.monotonic()))
            try:
                samples = self._session.get(receipt_key, timeout=timeout)
            except TimeoutError:
                continue
            for sample in samples:
                try:
                    result = decode_user_result(sample.payload)
                except (ValueError, RecursionError):
                    continue
                if result.message_id != request.message_id:
                    continue
                self._safe_log(
                    "info" if result.accepted else "error",
                    "user-delivery.settled",
                    messageId=request.message_id,
                    owner=request.owner,
                    sender=request.sender,
                    accepted=result.accepted,
                    code=result.code,
                )
                return result
        result = UserDeliveryResult(
            message_id=request.message_id,
            accepted=False,
            code=ipc_errors.USER_DELIVERY_TIMEOUT,
            message="timeout waiting for the receiver's receipt",
        )
        self._safe_log(
            "error",
            "user-delivery.settled",
            messageId=request.message_id,
            owner=request.owner,
            sender=request.sender,
            accepted=False,
            code=result.code,
        )
        return result

    def legacy_receipt(self, request: UserDeliveryRequest) -> UserDeliveryResult | None:
        key = self._keys.user_status(request.owner, request.sender, request.idempotency_key)
        absent = None
        try:
            for sample in self._session.get(key, timeout=self._receipt_timeout):
                result = decode_user_result(sample.payload)
                if result.code == LEGACY_USER_DELIVERY_ABSENT:
                    absent = result
                    continue
                if result.message_id == request.message_id:
                    return result
                return UserDeliveryResult(
                    request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
                    message="legacy user delivery status conflicted",
                )
        except Exception as error:
            return UserDeliveryResult(
                request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
                message=f"legacy user delivery status unavailable: {type(error).__name__}",
            )
        if absent is not None:
            return absent
        return UserDeliveryResult(
            request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN,
            message="legacy user delivery status unavailable",
        )

    def _safe_log(self, level: str, event: str, **fields: object) -> None:
        if self._logger is None:
            return
        try:
            log = getattr(self._logger, "log", None)
            if callable(log):
                log(level, event, **fields)
            else:
                self._logger(level, event, **fields)
        except (NameError, ImportError):
            raise
        except Exception:  # noqa: BLE001 - logging must never break delivery
            pass
