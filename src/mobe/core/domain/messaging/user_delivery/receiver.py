"""Receiver policy for handing an owned message to its configured push target."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace

from mobe.kernel import ipc_errors, is_user_id_segment
from mobe.core.runtime.ports.interface import UserDeliveryReceipts, UserDeliveryRequest, UserDeliveryResult


NO_USER_AGENT_TARGET_MESSAGE = (
    "目标用户接收机上的 user agent cell 没有推送目标；消息未推送。请在其接收机上运行 "
    "mobe agent cell show mobe-user，为它加入 adapter 成员后用 mobe agent cell apply 写回"
)


@dataclass(frozen=True, slots=True)
class DeliveryPrepared:
    canonical_owner: str | None
    receipt: UserDeliveryResult | None = None


class ReceiverUserDelivery:
    """Hand an owned person's delivery to this node's owner push (the user agent cell)."""

    def __init__(
        self,
        *,
        node_id: str,
        ledger: UserDeliveryReceipts,
        owns: Callable[[str], bool],
        status_owns: Callable[[str], bool] | None = None,
        owner_push: (
            Callable[[UserDeliveryRequest], UserDeliveryResult | None] | None
        ) = None,
        owner_receipt: Callable[[UserDeliveryRequest], UserDeliveryResult | None] | None = None,
        logger: Callable[..., None] | None = None,
    ) -> None:
        self.node_id = node_id
        self._owns = owns
        self._status_owns = status_owns or owns
        self.ledger = ledger
        self.owner_push = owner_push
        self.owner_receipt = owner_receipt
        self.logger = logger
        self._lock = threading.RLock()

    def owns(self, owner: str) -> bool:
        return self._owns(owner)

    def status_owns(self, owner: str) -> bool:
        return self._status_owns(owner)

    def receipt_for_key(self, key: str, *, sender: str) -> UserDeliveryResult | None:
        return self.ledger.get(key)

    def handle(self, request: UserDeliveryRequest) -> UserDeliveryResult:
        with self._lock:
            return self._handle_owned(request)

    def _handle_owned(self, request: UserDeliveryRequest) -> UserDeliveryResult:
        if is_user_id_segment(request.owner):
            prepared = self.prepare_uid(request)
            if prepared.receipt is not None:
                return prepared.receipt
            if prepared.canonical_owner is None:
                return self._refusal(request, code=ipc_errors.TARGET_UNRESOLVED, message="no local UID receiver")
            return self._push_owned(request)
        result = self._deliver_unrecorded(request)
        return self.ledger.record(request.idempotency_key, result)

    def prepare_uid(self, request: UserDeliveryRequest, *, receipt_only: bool = False) -> DeliveryPrepared:
        """Reconcile the signed operation in this home before claiming a new UID delivery."""
        try:
            previous = self.owner_receipt(request) if self.owner_receipt is not None else None
        except Exception:  # noqa: BLE001 - an unreadable receipt cannot authorize a new delivery
            previous = None
            receipt_only = True
        if previous is not None and previous.message_id == request.message_id:
            return DeliveryPrepared(request.owner, replace(previous, duplicate=True))
        if not self.owns(request.owner):
            return DeliveryPrepared(None)
        if (receipt_only or previous is not None or self.owner_receipt is None
                or self.ledger.get(request.idempotency_key) is not None):
            unknown = UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)
            return DeliveryPrepared(request.owner, unknown)
        return DeliveryPrepared(request.owner)

    def _deliver_unrecorded(self, request: UserDeliveryRequest) -> UserDeliveryResult:
        """Stateless flow used after UserDeliveryActor claims the idempotency key."""

        previous = self.ledger.get(request.idempotency_key)
        if previous is not None:
            duplicate = self.ledger.mark_duplicate(request.idempotency_key)
            assert duplicate is not None
            return duplicate
        return self._push_owned(request)

    def _push_owned(self, request: UserDeliveryRequest) -> UserDeliveryResult:
        pushed = (
            self.owner_push(request)
            if self.owner_push is not None and self.owns(request.owner)
            else None
        )
        if pushed is None:
            return self._refusal(
                request, code=ipc_errors.TARGET_UNRESOLVED, message=NO_USER_AGENT_TARGET_MESSAGE
            )
        if is_user_id_segment(request.owner) and pushed.message_id != request.message_id:
            return UserDeliveryResult(request.message_id, False, code=ipc_errors.SUBMIT_OUTCOME_UNKNOWN)
        self._log_path("user-delivery.proxy", request, accepted=pushed.accepted)
        return pushed

    def _log_path(
        self, event: str, request: UserDeliveryRequest, **fields: object
    ) -> None:
        if self.logger is None:
            return
        self.logger(
            "info",
            event,
            messageId=request.message_id,
            conversationId=request.conversation_id,
            sender=request.sender,
            owner=request.owner,
            **fields,
        )

    def _refusal(
        self, request: UserDeliveryRequest, *, code: str, message: str,
        definitely_not_sent: bool = True,
    ) -> UserDeliveryResult:
        return UserDeliveryResult(
            message_id=request.message_id,
            accepted=False,
            code=code,
            message=message,
            definitely_not_sent=definitely_not_sent,
        )
