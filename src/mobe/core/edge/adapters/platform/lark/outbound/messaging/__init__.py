"""Lark outbound messaging adapter implementing ``PlatformMessaging``.

Resolves gateway methods on each send so post-init test replacements stay
effective. Attribution (``转述自 ...``) is rendered here; a file-only attributed
request sends a single attribution-header text first under ``operation_id`` and
records it in the receipt, then posts each attachment in order under
``<operation_id>:resource:<index>``. On any failure, remaining items of the chat
are marked ``unattempted``. ``LarkApiError`` maps to ``not-sent``; ``NameError``
and ``ImportError`` propagate; all other exceptions (including ``TimeoutError``
and ``GatewayAdmissionRefused``) map to ``unknown``.
"""

from __future__ import annotations

from typing import Any

from mobe.core.edge.adapters.platform.lark.outbound.sdk_base import LarkApiError
from mobe.core.runtime.ports import (
    FailureState, OperationFailure, SendItemReceipt, SendReceipt, SendRequest,
    display_sender, items_with_state,
)


def _render_text(request: SendRequest) -> str | None:
    if not request.has_text:
        return None
    if request.attribute and request.sender is not None:
        header = f"转述自 {display_sender(request.sender)}"
        return f"{header}：\n\n{request.text}" if request.text is not None else header
    return request.text


class LarkMessaging:
    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway

    def send(self, request: SendRequest) -> SendReceipt | OperationFailure:
        chat_id = request.target.native_id
        rendered = _render_text(request)
        items: list[SendItemReceipt] = []
        delivered: list[dict[str, Any]] = []
        text_mid: str | None = None

        def primary_id() -> str | None:
            if text_mid is not None:
                return text_mid
            return next(
                (r.native_message_id for r in items if r.state == "confirmed" and r.native_message_id),
                None,
            )

        def fail(
            state: FailureState, error: BaseException, reason: str,
            kind: Any, index: int | None, next_att: int, name: str | None = None,
        ) -> OperationFailure:
            items.append(SendItemReceipt(kind, index, state, reason=reason, file_name=name))
            remaining = items_with_state(request.attachments, "unattempted", start=next_att)
            return OperationFailure(
                state, error, reason=reason, native_message_id=primary_id(),
                items=tuple(items) + remaining, resource_deliveries=tuple(delivered),
            )

        if rendered is None and not request.attachments:
            return OperationFailure("not-sent", ValueError("empty send request"), items=(), reason="empty-request")

        if rendered is not None:
            try:
                text_mid = self._gateway.send_chat(chat_id, rendered, idempotency_key=request.operation_id)
            except (NameError, ImportError):
                raise
            except LarkApiError as error:
                return fail("not-sent", error, "provider-refused", "text", None, 0)
            except Exception as error:  # noqa: BLE001
                return fail("unknown", error, "outcome-unknown", "text", None, 0)
            items.append(SendItemReceipt("text", None, "confirmed", native_message_id=text_mid))

        for index, att in enumerate(request.attachments):
            if request.admitted is not None and not request.admitted():
                return fail(
                    "not-sent", ValueError("copy admission changed"), "admission-changed",
                    att.kind, index, index + 1, att.name,
                )
            send_fn = self._gateway.send_chat_file if att.kind == "file" else self._gateway.send_chat_image
            try:
                row = send_fn(
                    chat_id, att.name, att.data, media_type=att.media_type,
                    idempotency_key=f"{request.operation_id}:resource:{index}",
                )
            except (NameError, ImportError):
                raise
            except LarkApiError as error:
                return fail("not-sent", error, "provider-refused", att.kind, index, index + 1, att.name)
            except Exception as error:  # noqa: BLE001
                return fail("unknown", error, "outcome-unknown", att.kind, index, index + 1, att.name)
            delivered.append(row)
            as_dict = row if isinstance(row, dict) else {}
            native_id = as_dict.get("nativeMessageId")
            file_key = as_dict.get("fileKey")
            image_key = as_dict.get("imageKey")
            items.append(SendItemReceipt(
                att.kind, index, "confirmed", file_name=att.name,
                native_message_id=native_id if isinstance(native_id, str) else None,
                file_key=file_key if isinstance(file_key, str) else None,
                image_key=image_key if isinstance(image_key, str) else None,
            ))

        return SendReceipt(primary_id() or "", items=tuple(items), resource_deliveries=tuple(delivered))


__all__ = ["LarkMessaging"]
