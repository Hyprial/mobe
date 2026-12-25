"""Add device-level evidence only to an operator's own visible direct messages."""

from __future__ import annotations

import sqlite3
from typing import Any

from mobe.identity import read_login_generation
from mobe.kernel import canonical_user_uri, is_user_id_segment, parse_user_uri

from .speaker import name_speaker


def operator_binding(app, caller) -> tuple[str, int] | None:
    if caller.via != "operator" or caller.on_behalf_of is not None or caller.sender != caller.subject:
        return None
    uid = app._bound_inbox_uid()
    if uid is None:
        return None
    address = canonical_user_uri(uid)
    if address not in app._consumer_read_keys(caller.subject):
        return None
    generation = read_login_generation(app.mobe_home)
    if generation is not None:
        return address, generation
    return None


class PageReceipts:
    """Hold references to the rows actually emitted by the history pager."""

    def __init__(self, app, caller):
        self.app = app
        self.caller = caller
        self.rows: list[tuple[Any, dict]] = []
        self.reader_keys = app._consumer_read_keys(caller.subject) if caller.via == "operator" else ()
        try:
            self.binding = operator_binding(app, caller)
        except (OSError, RuntimeError, ValueError):
            self.binding = None

    def project(self, render):
        def entry(message):
            row = name_speaker(self.app, self.reader_keys, message, render(message))
            if (
                self.binding
                and row.get("kind") == "message"
                and row.get("messageClass") == "interaction"
                and message.sender == self.binding[0]
                and message.recipient != message.sender
                and is_user_id_segment(parse_user_uri(message.recipient) or "")
                and not getattr(message, "redacted", False)
                and "editedAtMs" not in row
                and not row.get("bodyOmitted")
            ):
                self.rows.append((message, row))
            return row

        return entry

    def apply(self):
        if not self.rows or not self.binding:
            return
        lookup = getattr(self.app._inbox, "history_receipts", None)
        if lookup is None:
            return
        try:
            results = lookup(self.binding[0], tuple(message for message, _ in self.rows))
            if self.binding != operator_binding(self.app, self.caller):
                return
        except (OSError, RuntimeError, ValueError, TypeError, LookupError, sqlite3.Error):
            return
        for message, row in self.rows:
            value = results.get(message.message_id)
            if value in ("delivered", "expired"):
                row["deliveryReceipt"] = value
