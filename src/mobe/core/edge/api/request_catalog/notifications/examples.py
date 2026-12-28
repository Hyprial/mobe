"""Examples for the operator's notifications.

Decision notes (C-methods §2.4, 2026-12-08): alice has three notifications,
one of each first kind, newest first.  Her Lark integration on the studio
host needs authorizing again, her laptop went offline, and bob joined
``group-mobe-dev``; she has seen the oldest.  Notifications raise no domain
error: a seen mark past the newest is simply the newest.
"""

from __future__ import annotations

from mobe.kernel import MethodExampleSet

from ..daemon.declared import empty, invalid_case, success

STUDIO = "host-studio-0001"
LAPTOP = "host-laptop-0002"
_AT_MS = 1790000400000

REAUTH = {
    "id": "notification-0003", "seq": 3, "kind": "platform-reauth",
    "text": "Lark on studio needs authorizing again.", "atMs": _AT_MS,
    "unseen": True, "target": {"kind": "device", "deviceId": STUDIO, "section": "platforms"},
}
OFFLINE = {
    "id": "notification-0002", "seq": 2, "kind": "device-offline",
    "text": "laptop has been offline since 09:12.", "atMs": _AT_MS - 3600000,
    "unseen": True, "target": {"kind": "device", "deviceId": LAPTOP},
}
JOINED = {
    "id": "notification-0001", "seq": 1, "kind": "org-member-joined",
    "text": "bob joined group-mobe-dev.", "atMs": _AT_MS - 7200000,
    "unseen": False, "target": {"kind": "org", "org": "group-mobe-dev", "tab": "members"},
}
_NOT_APPLICABLE = "notifications raise no domain error; the daemon answers the person's own list"

EXAMPLES = (
    MethodExampleSet(
        method="notifications.list",
        cases=(
            success("three-kinds", "one notification of each first kind, newest first", {"limit": 20},
                    {"items": [REAUTH, OFFLINE, JOINED], "nextCursor": None}),
            success("first-page", "two at a time", {"limit": 2},
                    {"items": [REAUTH, OFFLINE], "nextCursor": "notifications-after-2"}),
            success("unseen", "unread rows across the entire inbox", {"unseenOnly": True},
                    {"items": [REAUTH, OFFLINE], "nextCursor": None}),
            empty("no-notifications", "a new home has no notification", {"limit": 50},
                  {"items": [], "nextCursor": None}, "nothing happened yet"),
            invalid_case("zero-limit", "limit is at least 1", {"limit": 0}, "limit is less than 1"),
        ),
        domain_errors_not_applicable=_NOT_APPLICABLE,
    ),
    MethodExampleSet(
        method="notifications.seen",
        cases=(
            success("see-one", "opening the newest event leaves the older one unread",
                    {"eventId": REAUTH["id"]}, {"unseenCount": 1}),
            success("see-all", "alice explicitly marks all events up to seq 3 as seen",
                    {"throughSeq": 3}, {"unseenCount": 0}),
            success("see-some", "a mark at seq 2 leaves the newest unseen",
                    {"throughSeq": 2}, {"unseenCount": 1}),
            invalid_case("zero-seq", "seq starts at 1", {"throughSeq": 0}, "throughSeq is less than 1"),
        ),
        empty_not_applicable="a seen mark answers the unseen count left",
        domain_errors_not_applicable=_NOT_APPLICABLE,
    ),
    MethodExampleSet(
        method="notifications.status",
        cases=(
            success("two-unseen", "the bell shows two", {}, {"unseenCount": 2}),
            empty("all-seen", "nothing unseen", {}, {"unseenCount": 0}, "every notification is seen"),
            invalid_case("unexpected-field", "status takes no params", {"org": "group-mobe-dev"},
                         "unexpected field org"),
        ),
        domain_errors_not_applicable=_NOT_APPLICABLE,
    ),
)

__all__ = ["EXAMPLES", "LAPTOP", "STUDIO"]
