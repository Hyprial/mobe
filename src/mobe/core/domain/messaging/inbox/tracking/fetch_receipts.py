"""Advisory fetch-receipt publication, backed by the durable fetched projection.

The inbox commit is the authority. Failed/overloaded push hints do not undo a
fetch; senders reconcile against the committed receipt queryable (#891).

Sending waits for the transport, so it runs on an effect lane and never inside
an actor turn. One worker keeps the receipts in admission order. The lane counts
the receipt being sent, so it holds one more than ``capacity``; until its worker
takes the first receipt, a burst can have that one extra waiting. A native panic
arrives as a ``BaseException``; it counts as a failed hint like any other error.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from uuid import uuid4

from mobe.kernel import AdmissionResult, EffectCompleted, EffectRequest
from mobe.core.runtime.ports.interface import KeySpace


@dataclass(frozen=True, slots=True)
class PublishFetchReceipt:
    sender: str
    message_id: str


@dataclass(frozen=True, slots=True)
class FetchReceiptProjection:
    accepted: int
    published: int
    failed: int
    rejected: int
    closed: bool


class FetchReceiptPublisher:
    def __init__(self, session, *, actor_host=None, capacity=128, keys=None, logger=None):
        if actor_host is None:
            raise ValueError("fetch receipt publisher requires an actor host")
        self._session = session
        self._logger = logger
        self._keys = keys or KeySpace()
        self._guard = threading.Lock()
        self._closed = False
        self._accepted = self._published = self._failed = self._rejected = 0
        self._sends = actor_host.effect_lane(
            name="fetch-receipt-io",
            execute=self._publish,
            complete=self._settle,
            capacity=capacity + 1,
        )

    def submit(self, message) -> AdmissionResult:
        command = PublishFetchReceipt(message.sender, message.message_id)
        with self._guard:
            result = (
                AdmissionResult.CLOSED
                if self._closed
                else self._sends.submit(EffectRequest(uuid4().hex, 1, command))
            )
            if result is AdmissionResult.ACCEPTED:
                self._accepted += 1
            else:
                self._rejected += 1
            return result

    def _publish(self, command):
        try:
            self._session.put(
                self._keys.fetch_receipt(command.sender, command.message_id), b"ack"
            )
        except BaseException as error:
            with self._guard:
                self._failed += 1
            if self._logger is not None:
                self._logger(
                    "warn", "inbox", "inbox.fetch_receipt.publish_failed",
                    messageId=command.message_id, skipped=0,
                    errorType=type(error).__name__, detail=str(error)[:500],
                )
        else:
            with self._guard:
                self._published += 1

    def _settle(self, completed: EffectCompleted[None]) -> AdmissionResult:
        self._sends.acknowledge(completed.operation_id, completed.generation)
        return AdmissionResult.ACCEPTED

    def projection(self):
        with self._guard:
            return FetchReceiptProjection(
                self._accepted,
                self._published,
                self._failed,
                self._rejected,
                self._closed,
            )

    def close(self, timeout=1.0):
        with self._guard:
            self._closed = True
        return self._sends.close(timeout)
