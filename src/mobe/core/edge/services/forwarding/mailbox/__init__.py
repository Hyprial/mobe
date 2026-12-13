"""P2 BetterAuth mailbox sidecar stdio adapter and wire mixin."""

from .adapter import (
    ForwardingMailboxMixin,
    SidecarMailboxAdapter,
    _MailboxOpenSidecar,
    _MailboxSealSidecar,
)
from .wire import (
    MAILBOX_CANCELLED,
    MAILBOX_TIMEOUT,
    MailboxWireMixin,
    validate_bound_invite_params,
    validate_open_binding,
    validate_seal_binding,
)

__all__ = [
    "ForwardingMailboxMixin",
    "MAILBOX_CANCELLED",
    "MAILBOX_TIMEOUT",
    "MailboxWireMixin",
    "SidecarMailboxAdapter",
    "_MailboxOpenSidecar",
    "_MailboxSealSidecar",
    "validate_bound_invite_params",
    "validate_open_binding",
    "validate_seal_binding",
]
