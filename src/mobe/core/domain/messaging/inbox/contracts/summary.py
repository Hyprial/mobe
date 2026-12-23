"""The summary contract: the only sender-written text a carrier may inject.

Design: docs/design/design-send-links-2026-10-14.md §7.  A message is split
into a required ``summary`` (at most ``SUMMARY_MAX_BYTES`` UTF-8 bytes) and a
body (the payload, read on demand by message id). This module re-exports the
shared summary rules and provides the body readers for ``message.pending.list``
and ``message.read_body``.
"""

from __future__ import annotations

import json

from mobe.kernel import SUMMARY_MAX_BYTES as SUMMARY_MAX_BYTES
from mobe.kernel import check_summary, summary_from_text

from mobe.core.domain.messaging.inbox.contracts.api import InboxMessage

__all__ = ["body_bytes", "body_text", "check_summary", "readable_text", "summary_from_text"]


def readable_text(text: str) -> str:
    """Text that can always be written as UTF-8."""

    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return "".join(
            "\ufffd" if 0xD800 <= ord(char) <= 0xDFFF else char for char in text
        )
    return text


def body_text(message: InboxMessage) -> str:
    """The message body: the payload's ``message`` string, else decoded bytes."""

    try:
        body = json.loads(message.payload)
    except (ValueError, RecursionError):
        body = None
    if isinstance(body, dict):
        text = body.get("message")
        if isinstance(text, str):
            return readable_text(text)
    return message.payload.decode("utf-8", errors="replace")


def body_bytes(message: InboxMessage) -> int:
    """UTF-8 byte length of :func:`body_text`; the one size all readers share."""

    return len(body_text(message).encode("utf-8"))
