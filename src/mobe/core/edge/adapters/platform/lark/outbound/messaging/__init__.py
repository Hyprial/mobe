"""Lark outbound text messaging adapter implementing ``PlatformMessaging``.

Resolves ``gateway.send_chat`` on each send so post-init test replacements stay
effective. ``LarkApiError`` maps to ``not-sent``; ``NameError``/``ImportError``
propagate; all other exceptions (including ``TimeoutError`` and
``GatewayAdmissionRefused``) map to ``unknown``.
"""

from __future__ import annotations

from typing import Any

from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError
from mobe.core.runtime.ports import OperationFailure, SendReceipt, SendRequest


class LarkMessaging:
    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    def send(self, request: SendRequest) -> SendReceipt | OperationFailure:
        try:
            native_message_id = self._gateway.send_chat(
                request.target.native_id, request.text, idempotency_key=request.operation_id
            )
        except (NameError, ImportError):
            raise
        except LarkApiError as error:
            return OperationFailure("not-sent", error)
        except Exception as error:  # noqa: BLE001
            return OperationFailure("unknown", error)
        return SendReceipt(native_message_id)


__all__ = ["LarkMessaging"]
