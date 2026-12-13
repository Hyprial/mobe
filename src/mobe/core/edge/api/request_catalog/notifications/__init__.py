"""Notifications (通知): declared ahead of their implementation (GUI rework C).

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
- ``seq`` is the daemon's increasing sequence; ``notifications.seen`` sets
  the person's seen mark to ``throughSeq`` (a target value, no key) and
  answers the unseen count left.  A mark below the current one changes
  nothing.
- There are no notification settings (#36 removed them), so no
  ``notifications.settings.*``.
- KP-114 ("the daemon does not notify the user") is narrowed by owner #34;
  the known-problems entry is updated when the methods are implemented.
"""

from __future__ import annotations

from ..daemon.declared import (
    AT_MS,
    COUNT,
    CURSOR,
    INVALID_ERROR,
    LIMIT,
    STRING,
    UNAVAILABLE_ERROR,
    declared_bindings,
    declared_spec,
    obj,
    page,
    text,
)
from ..onboarding.schemas import DEVICE_ID

OWNER = "daemon.notifications"
KINDS = ["platform-reauth", "device-offline", "org-member-joined"]
SEQ = {"type": "integer", "minimum": 1}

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
    return declared_spec(name, OWNER, params, result, _ERRORS, mutates=mutates, scope="notifications")


LIST_SPEC = _spec(
    "notifications.list",
    obj("cursor", "limit", cursor=CURSOR, limit=LIMIT),
    page("items", NOTIFICATION),
)
SEEN_SPEC = _spec("notifications.seen", obj(throughSeq=SEQ), UNSEEN, mutates=True)
STATUS_SPEC = _spec("notifications.status", obj(), UNSEEN)

SPECS = (LIST_SPEC, SEEN_SPEC, STATUS_SPEC)
BINDINGS = declared_bindings(*SPECS)

__all__ = ["BINDINGS", "NOTIFICATION", "SPECS"]
