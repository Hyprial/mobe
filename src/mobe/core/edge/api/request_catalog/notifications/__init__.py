"""Notifications (通知) for the local operator.

Decision notes (C-methods §2.4, owner #34/#35/#36, confirmed by the GUI
rework line 2026-12-08):

- A notification is a system event the daemon sends its own person, shown
  under the bell.  The first kinds are ``platform-reauth``,
  ``device-offline`` and ``org-member-joined``; ``kind`` is an enum, so a new
  kind is an additive change.  Delivery state of conversation messages is
  never a notification (#35), and neither is the feed.
- ``text`` is the daemon's final wording; the GUI does not compose text from
  ``kind``.  ``target`` says where the GUI goes on a click, one closed shape
  per kind.
- ``seq`` is the daemon's increasing sequence. ``notifications.seen`` accepts
  either one ``eventId`` or a ``throughSeq`` upper bound, never both, and
  answers the unseen count left. A mark below the current one changes
  nothing.
- There are no notification settings (#36 removed them), so no
  ``notifications.settings.*``.
- KP-114 ("the daemon does not notify the user") is narrowed by owner #34;
  the known-problems entry is updated when the methods are implemented.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mobe.kernel import IdempotencySpec, MethodSpec
from ...ports import NotificationsPort

from ..daemon.declared import (
    AT_MS,
    COUNT,
    CURSOR,
    INVALID_ERROR,
    LIMIT,
    STRING,
    UNAVAILABLE_ERROR,
    NO_IDENTITY_HTTP,
    obj,
    page,
    text,
)
from ..onboarding.schemas import DEVICE_ID

OWNER = "daemon.notifications"
KINDS = ["platform-reauth", "device-offline", "org-member-joined"]
SEQ = {"type": "integer", "minimum": 1}
EVENT_ID = {"type": "string", "minLength": 1}
UNSEEN_ONLY = {"type": "boolean"}

TARGET = {
    "oneOf": [
        obj(kind={"const": "device"}, deviceId=DEVICE_ID, section={"const": "platforms"}),
        obj(kind={"const": "device"}, deviceId=DEVICE_ID),
        obj(kind={"const": "org"}, org=STRING, tab={"const": "members"}),
    ],
    "description": "Where a click goes: a device (its platforms section) or an organisation's members.",
}
NOTIFICATION = obj(
    id=STRING,
    seq=SEQ,
    kind={"enum": KINDS},
    text=text(500, "The daemon's final wording."),
    atMs=AT_MS,
    unseen={"type": "boolean"},
    target=TARGET,
)
UNSEEN = obj(unseenCount=COUNT)
_ERRORS = (INVALID_ERROR, UNAVAILABLE_ERROR)


def _spec(name: str, params: dict, result: dict, *, mutates: bool = False):
    retry = "never" if mutates else "safe"
    return MethodSpec(
        name=name, owner=OWNER, params_schema=params, result_schema=result, errors=_ERRORS,
        mode="unary", mutates=mutates, retry=retry, audience=("local-operator",),
        http_exposed=True, http_binding=NO_IDENTITY_HTTP, confirmation="none",
        idempotency=IdempotencySpec(mode=retry, scope="notifications"),
    )


def _handler(method: str):
    def handle(
        app: NotificationsPort, params: Mapping[str, Any], *, trusted_message_origin: str | None = None
    ) -> dict[str, Any]:
        return app.dispatch_notification(method, params)

    return handle


LIST_SPEC = _spec(
    "notifications.list",
    obj("cursor", "limit", "unseenOnly", cursor=CURSOR, limit=LIMIT, unseenOnly=UNSEEN_ONLY),
    page("items", NOTIFICATION),
)
SEEN_SPEC = _spec(
    "notifications.seen",
    {"type": "object", "properties": {"throughSeq": SEQ, "eventId": EVENT_ID},
     "additionalProperties": False,
     "oneOf": [
         {"type": "object", "required": ["throughSeq"], "not": {"type": "object", "required": ["eventId"]}},
         {"type": "object", "required": ["eventId"], "not": {"type": "object", "required": ["throughSeq"]}},
     ]},
    UNSEEN, mutates=True,
)
STATUS_SPEC = _spec("notifications.status", obj(), UNSEEN)

SPECS = (LIST_SPEC, SEEN_SPEC, STATUS_SPEC)
BINDINGS = tuple((spec, _handler(spec.name)) for spec in SPECS)

__all__ = ["BINDINGS", "NOTIFICATION", "SPECS"]
