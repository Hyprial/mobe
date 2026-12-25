"""Zenoh delivery link for the transport-neutral durable inbox state machine."""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from uuid import uuid4

from mobe.core.runtime.ports.interface import KeySpace, PresenceView, Registration, TransportSession
from mobe.error.codes import INBOX_CONTENT_INVALID
from mobe.kernel import (
    DaemonRequestError,
    PortAdmission,
    check_summary,
    ipc_errors,
    is_user_id_segment,
    parse_agent_uri,
    parse_user_uri,
)

from mobe.core.domain.messaging.inbox.contracts.api  import DeliveryLifecycle, InboxMessage
from mobe.core.domain.messaging.inbox.contracts.content import ContentRefusalWarnings
from mobe.core.domain.messaging.inbox.envelope.limits import message_overflow
from mobe.core.domain.messaging.inbox.service  import InboxService
from mobe.core.domain.messaging.inbox.links.pull import (
    HoldReason,
    TerminalState,
    check_text,
    query_delivery_status,
    text_field,
    time_field,
)
from mobe.core.domain.messaging.inbox.authority.facade  import DeliveryCustodyFacade
from mobe.core.domain.messaging.inbox.actor.errors  import InboxAuthorityUnavailable
from mobe.core.domain.messaging.inbox.contracts.ports  import (
    ReceiveMessageCommand, AcceptCustodyCommand, ReceiveSystemNoticeCommand,
    ReceiveProgressCommand, RetireOutboxReceiptCommand,
)

_logger = logging.getLogger(__name__)


def publish_fetch_receipt(
    session: TransportSession,
    message: InboxMessage,
    *,
    keys: KeySpace | None = None,
) -> None:
    """Push one idempotent fetch receipt to the sender's daemon."""

    if message.direct_user:
        return
    space = keys or KeySpace()
    session.put(space.fetch_receipt(message.sender, message.message_id), b"ack")


def encode_delivery_frame(message: InboxMessage) -> bytes:
    return json.dumps(
        {
            "schema": "mobe-delivery-frame/v1",
            "message_id": message.message_id,
            "conversation_id": message.conversation_id,
            "sender": message.sender,
            "recipient": message.recipient,
            "intent": message.intent,
            "lifecycle": message.lifecycle.value,
            "idempotency_key": message.idempotency_key,
            "created_at_ms": message.created_at_ms,
            "payload": base64.b64encode(message.payload).decode("ascii"),
            **(
                {"expires_at_ms": message.expires_at_ms}
                if message.expires_at_ms is not None
                else {}
            ),
            # Optional and additive: pre-stamp decoders ignore the key, and
            # pre-stamp frames simply decode to origin_node=None.
            **(
                {"origin_node": message.origin_node}
                if message.origin_node is not None
                else {}
            ),
            # Optional and additive (design-send-links §7): pre-summary
            # decoders ignore the key, pre-summary frames decode to None.
            **(
                {"summary": message.summary}
                if message.summary is not None
                else {}
            ),
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


class _MissingDeliveryIdentity(ValueError):
    def __init__(self, field: str) -> None:
        super().__init__(f"{field} must not be empty")
        self.field = field


def _delivery_identity(value: dict[str, object], field: str) -> str:
    """Read a nonempty identity, as required by the delivery key space."""
    identity = text_field(value, field)
    if not identity:
        raise _MissingDeliveryIdentity(field)
    return identity


def _check_frame_lengths(message: InboxMessage) -> None:
    """Refuse one received frame whose identifier or name is over the shared length limit.

    The warning carries the field name and size, never the value.
    """

    found = message_overflow(message)
    if found is None:
        return
    _logger.warning(
        "delivery.frame_refused field=%s size=%d limit=%d", found.field, found.size, found.limit
    )
    raise ValueError("delivery frame is over the shared length limit")


def _may_publish(message: InboxMessage) -> bool:
    """Whether a new one-shot frame is within the shared length limit."""

    found = message_overflow(message)
    if found is None:
        return True
    _logger.warning(
        "delivery.send_refused field=%s size=%d limit=%d", found.field, found.size, found.limit
    )
    return False


def decode_delivery_frame(frame: bytes) -> InboxMessage:
    value = json.loads(frame)
    check_text(value)
    if not isinstance(value, dict) or value.get("schema") != "mobe-delivery-frame/v1":
        raise ValueError("unsupported delivery frame schema")
    message = InboxMessage(
        message_id=_delivery_identity(value, "message_id"),
        conversation_id=text_field(value, "conversation_id"),
        sender=_delivery_identity(value, "sender"),
        recipient=_delivery_identity(value, "recipient"),
        payload=base64.b64decode(value["payload"], validate=True),
        intent=text_field(value, "intent"),
        lifecycle=DeliveryLifecycle(text_field(value, "lifecycle")),
        idempotency_key=text_field(value, "idempotency_key", optional=True),
        created_at_ms=time_field(value, "created_at_ms"),
        expires_at_ms=time_field(value, "expires_at_ms", optional=True),
        origin_node=text_field(value, "origin_node", optional=True),
        summary=text_field(value, "summary", optional=True),
    )
    _check_frame_lengths(message)
    return message


class ZenohDeliveryTransport:
    def __init__(
        self,
        session: TransportSession,
        presence: PresenceView,
        *,
        keys: KeySpace | None = None,
        receipt_timeout: float = 1.0,
        origin_node: str | None = None,
    ) -> None:
        self._session = session
        self._presence = presence
        self._keys = keys or KeySpace()
        self._receipt_timeout = receipt_timeout
        # Stamped onto every frame this node puts on the wire (when the
        # author did not set one): the physical provenance the inbox
        # persists as origin_node.
        self._origin_node = origin_node

    def _stamp_origin(self, message: InboxMessage) -> InboxMessage:
        if self._origin_node is None or message.origin_node is not None:
            return message
        return replace(message, origin_node=self._origin_node)

    def is_online(self, recipient: str) -> bool:
        return self._presence.actor_online(recipient)

    def online_mailboxes(self) -> tuple[str, ...]:
        return self._presence.online_mailboxes()

    def ack_received(self, message: InboxMessage) -> bool:
        """Return only a recipient-held durable ACK for this exact message."""

        if message.direct_user:
            return False
        parsed = parse_agent_uri(message.recipient)
        if parsed is not None:
            recipient_holder = parsed[1].casefold()
        elif (
            message.reply_device and message.intent == "reply"
            and is_user_id_segment(parse_user_uri(message.recipient) or "")
        ):
            recipient_holder = message.reply_device.casefold()
        else:
            return False
        try:
            report = query_delivery_status(
                self._session,
                message.sender,
                message_id=message.message_id,
                keys=self._keys,
                timeout=self._receipt_timeout,
            )
        except Exception:  # noqa: BLE001 - a missed hint must not replace retry
            return False
        return any(
            record.message_id == message.message_id
            and record.sender == message.sender
            and record.recipient == message.recipient
            and record.state is TerminalState.FETCHED
            and record.reason == HoldReason.ACK_RECEIVED.value
            and record.holder.casefold() == recipient_holder
            for record in report.records
        )

    def deliver(self, message: InboxMessage) -> bool:
        """Send once and wait for the receipt, also after a send that timed out: it may have arrived."""

        if message.direct_user:
            return False
        message = self._stamp_origin(message)
        try:
            self._session.put(
                self._keys.inbox(message.delivery_target, message.message_id),
                encode_delivery_frame(message),
            )
        except TimeoutError:
            _logger.debug("inbox.send_unconfirmed messageId=%s", message.message_id)
        return self._await_receipt(
            self._keys.receipt(message.sender, message.message_id)
        )

    def transfer_custody(self, mailbox: str, message: InboxMessage) -> bool:
        """Send once and wait for the custody receipt.

        Only the ``TimeoutError`` of the send itself leaves this method. That
        send may have arrived, but the receipt cannot tell which mailbox gave
        it, so none is read.
        """

        if message.direct_user:
            return False
        message = self._stamp_origin(message)
        self._session.put(
            self._keys.custody(mailbox, message.message_id),
            encode_delivery_frame(message),
        )
        return self._await_receipt(
            self._keys.custody_receipt(message.sender, message.message_id)
        )

    def deliver_notice(self, node: str, message: InboxMessage) -> bool:
        """Publish once to the sender daemon, deliberately without a receipt."""

        if not self._presence.actor_online(node):
            return False
        if message.direct_user:
            return False
        message = self._stamp_origin(message)
        if not _may_publish(message):
            return False
        self._session.put(
            self._keys.system_notice(node, message.message_id),
            encode_delivery_frame(message),
        )
        return True

    def deliver_progress(self, node: str, message: InboxMessage) -> bool:
        """Publish one progress event, deliberately without a receipt.

        Same fire-and-forget contract as ``deliver_notice``: presence-gated,
        offered once, and a silent miss is normal loss the consumer must
        tolerate (the publish hop is one of the two sanctioned sources of
        ``seq`` gaps).
        """

        if not self._presence.actor_online(node):
            return False
        if message.direct_user:
            return False
        message = self._stamp_origin(message)
        if not _may_publish(message):
            return False
        self._session.put(
            self._keys.progress(node, message.message_id),
            encode_delivery_frame(message),
        )
        return True

    def _await_receipt(self, key: str) -> bool:
        """Poll until the receipt deadline; a poll that timed out has only seen no receipt yet."""

        deadline = time.monotonic() + self._receipt_timeout
        while time.monotonic() < deadline:
            timeout = min(0.2, max(0.01, deadline - time.monotonic()))
            try:
                samples = self._session.get(key, timeout=timeout)
            except TimeoutError:
                continue
            if any(sample.payload == b"ack" for sample in samples):
                return True
        return False


def _log_frame_refusal(_level: str, event: str, *, code: str, field: str) -> None:
    _logger.warning("%s code=%s field=%s", event, code, field)


class ZenohInboxEndpoint:
    """Recipient-owned subscriber that signs receipts only after SQLite commit."""

    def __init__(
        self,
        session: TransportSession,
        service: InboxService,
        actor: str,
        *,
        mailbox_node: str | None = None,
        notice_node: str | None = None,
        progress_node: str | None = None,
        bound_uid: Callable[[], str | None] | None = None,
        declare_receipts: bool = True,
        consume_fetch_receipts: bool = False,
        keys: KeySpace | None = None,
    ) -> None:
        self._session = session
        self._service = service
        self._actor = actor
        self._bound_uid = bound_uid
        self._mailbox_node = mailbox_node
        self._content_warnings = ContentRefusalWarnings(_log_frame_refusal)
        self._keys = keys or KeySpace()
        self._registrations: list[Registration] = [
            session.subscribe(self._keys.inbox_all(actor), self._on_inbox)
        ]
        if declare_receipts:
            self._registrations.extend(
                (
                    session.declare_queryable(self._keys.receipt_any(), self._receipt),
                    session.declare_queryable(
                        self._keys.fetch_receipt_any(), self._fetch_receipt
                    ),
                )
            )
        if consume_fetch_receipts:
            self._registrations.append(
                session.subscribe(
                    self._keys.fetch_receipt_any(), self._on_fetch_receipt
                )
            )
        if mailbox_node is not None:
            self._registrations.extend(
                [
                    session.subscribe(
                        self._keys.custody_all(mailbox_node), self._on_custody
                    ),
                    session.declare_queryable(
                        self._keys.custody_receipt_any(), self._custody_receipt
                    ),
                ]
            )
        if notice_node is not None:
            self._registrations.append(
                session.subscribe(
                    self._keys.system_notice_all(notice_node),
                    self._on_system_notice,
                )
            )
        if progress_node is not None:
            self._registrations.append(
                session.subscribe(
                    self._keys.progress_all(progress_node),
                    self._on_progress_event,
                )
            )

    def _decode_received(self, payload: bytes, subscriber: str) -> InboxMessage | None:
        try:
            return decode_delivery_frame(payload)
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            field = error.field if isinstance(error, _MissingDeliveryIdentity) else "frame"
            self._content_warnings.warn(subscriber, INBOX_CONTENT_INVALID, field)
            return None

    def _decode_agent_delivery(self, payload: bytes, subscriber: str) -> InboxMessage | None:
        message = self._decode_received(payload, subscriber)
        if message is None or message.direct_user:
            return None
        try:
            check_summary(message.summary, required=False)
        except DaemonRequestError as error:
            if error.code != ipc_errors.SUMMARY_REQUIRED:
                raise
            self._content_warnings.warn(subscriber, INBOX_CONTENT_INVALID, "summary")
            return None
        return message

    def _on_inbox(self, sample: object) -> None:
        message = self._decode_agent_delivery(sample.payload, "inbox")
        if message is None:
            return
        returning = message.recipient != self._actor
        if returning:
            uid = parse_user_uri(message.recipient)
            if (
                self._bound_uid is None or message.intent != "reply"
                or not is_user_id_segment(uid or "") or self._bound_uid() != uid
            ):
                return
        if isinstance(self._service, DeliveryCustodyFacade):
            self._admit(ReceiveMessageCommand(uuid4().hex, message, require_original=returning))
        elif returning:
            self._service.receive(message, require_original=True)
        else:
            self._service.receive(message)

    def _on_custody(self, sample: object) -> None:
        assert self._mailbox_node is not None
        message = self._decode_agent_delivery(sample.payload, "custody")
        if message is None:
            return
        if isinstance(self._service, DeliveryCustodyFacade):
            self._admit(AcceptCustodyCommand(uuid4().hex, message, self._mailbox_node))
        else:
            self._service.accept_custody(message, mailbox_node=self._mailbox_node)

    def _on_system_notice(self, sample: object) -> None:
        message = self._decode_received(sample.payload, "system_notice")
        if message is None:
            return
        if isinstance(self._service, DeliveryCustodyFacade):
            self._admit(ReceiveSystemNoticeCommand(uuid4().hex, message))
        else:
            self._service.receive_system_notice(message)

    def _on_progress_event(self, sample: object) -> None:
        message = self._decode_received(sample.payload, "progress")
        if message is None:
            return
        if isinstance(self._service, DeliveryCustodyFacade):
            self._admit(ReceiveProgressCommand(uuid4().hex, message))
        else:
            self._service.receive_progress_event(message)

    def _on_fetch_receipt(self, sample: object) -> None:
        if sample.payload != b"ack":
            return
        key = str(sample.key).split("?", 1)[0]
        prefix = f"{self._keys.prefix}/fetch-receipt/"
        if not key.startswith(prefix):
            return
        segments = key[len(prefix) :].split("/")
        if len(segments) != 2 or not all(segments):
            return
        sender, message_id = (
            self._keys.decode_identity(segment) for segment in segments
        )
        if isinstance(self._service, DeliveryCustodyFacade):
            self._admit(RetireOutboxReceiptCommand(uuid4().hex, sender, message_id))
        else:
            self._service.retire_outbox_receipt(sender, message_id)

    def _admit(self, command: object) -> None:
        result = self._service.admit_ingress(command)
        if result is not PortAdmission.ACCEPTED:
            raise InboxAuthorityUnavailable(f"inbox ingress rejected: {result.value}")

    def _receipt(self, selector: str) -> bytes | None:
        message_id = self._message_id(selector)
        return b"ack" if self._service.has_received(message_id) else None

    def _custody_receipt(self, selector: str) -> bytes | None:
        message_id = self._message_id(selector)
        return b"ack" if self._service.has_custody(message_id) else None

    def _fetch_receipt(self, selector: str) -> bytes | None:
        message_id = self._message_id(selector)
        return b"ack" if self._service.has_fetched(message_id) else None

    def _message_id(self, selector: str) -> str:
        key = selector.split("?", 1)[0]
        return self._keys.decode_identity(key.rsplit("/", 1)[-1])

    def close(self) -> None:
        for registration in reversed(self._registrations):
            registration.close()
