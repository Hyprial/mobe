"""Group conversations: entries, membership fold, document log and wake rule (slice GC1).

A pure model and its storage; nothing calls it yet.  The request methods,
the send branch and delivery come in later slices.
"""

from mobe.core.domain.messaging.conversations.groups.index import GroupIndex, has_seat
from mobe.core.domain.messaging.conversations.groups.log import (
    GROUPS_ROOT,
    GroupLog,
    GroupPlacement,
    GroupRead,
)
from mobe.core.domain.messaging.conversations.groups.membership import MemberCheck
from mobe.core.domain.messaging.conversations.groups.model import (
    CLASS_INTERACTION,
    CLASS_SYSTEM,
    EVENT_CREATED,
    EVENT_MEMBER_ADDED,
    EVENT_MEMBER_LEFT,
    EVENT_MEMBER_REMOVED,
    GROUP_RECORD_FORMAT,
    MEMBER_AGENT,
    MEMBER_USER,
    SYSTEM_EVENTS,
    GroupEntry,
    GroupMember,
    GroupState,
    ReplyTo,
    SystemEvent,
    fold_group,
    member_id_for,
    ordered,
)
from mobe.core.domain.messaging.conversations.groups.wake import wake_members

__all__ = [
    "CLASS_INTERACTION",
    "CLASS_SYSTEM",
    "EVENT_CREATED",
    "EVENT_MEMBER_ADDED",
    "EVENT_MEMBER_LEFT",
    "EVENT_MEMBER_REMOVED",
    "GROUPS_ROOT",
    "GROUP_RECORD_FORMAT",
    "MEMBER_AGENT",
    "MEMBER_USER",
    "SYSTEM_EVENTS",
    "GroupEntry",
    "GroupIndex",
    "GroupLog",
    "GroupMember",
    "GroupPlacement",
    "GroupRead",
    "GroupState",
    "MemberCheck",
    "ReplyTo",
    "SystemEvent",
    "fold_group",
    "has_seat",
    "member_id_for",
    "ordered",
    "wake_members",
]
