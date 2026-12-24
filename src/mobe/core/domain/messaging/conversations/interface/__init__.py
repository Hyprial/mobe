"""The one public entry to conversations.

Features say what they want to do with a conversation and nothing else: no
document, space, path or stored text appears here.  ``Conversations`` is the
same for private chats, groups and Agent conversations.  The names of its
methods, the types they return and the failures they raise are the interface
table of the design (docs/design/conversation-files-2026-12-24.md); change
that table before changing them.  ``open_conversations`` is for the daemon's
composition only.
"""

from mobe.core.domain.messaging.conversations.shared.entries import Edit, Message, State, Unknown
from mobe.core.domain.messaging.conversations.shared.failures import (
    ConversationError,
    InvalidContent,
    NotAllowed,
    NotFound,
    OutcomeUnknown,
    Unavailable,
)
from mobe.core.domain.messaging.conversations.shared.progress import Delivery
from mobe.core.domain.messaging.conversations.shared.service import (
    Conversations,
    Found,
    Update,
    Watch,
    Written,
    open_conversations,
)

__all__ = [
    "ConversationError",
    "Conversations",
    "Delivery",
    "Edit",
    "Found",
    "InvalidContent",
    "Message",
    "NotAllowed",
    "NotFound",
    "OutcomeUnknown",
    "State",
    "Unavailable",
    "Unknown",
    "Update",
    "Watch",
    "Written",
    "open_conversations",
]
