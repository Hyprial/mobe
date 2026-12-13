"""Post-turn session plugin layer (public face).

Session plugins are post-turn conversation writers only. Delivery intercepts
and existing quota/reply-reminder hook lanes stay in ``hooks`` and
``biz_hooks`` respectively.
"""

from .impl.binding import resolve_turn_bindings
from .impl.config import (
    DEFAULT_MAX_INPUT_MESSAGES,
    MAX_INPUT_MESSAGES_CAP,
    SETTINGS_KEY,
    SessionPluginConfigReader,
    read_session_plugin_config,
)
from .impl.contracts import (
    ConversationBlockPort,
    EditOwnBlock,
    ReadOwnBlock,
    ReadVisibleMessages,
    ResolveConversationId,
    SessionBlock,
    SessionBlockPermissionError,
    SessionContext,
    SessionPlugin,
    SessionPluginConfig,
    SessionPluginTransientError,
    TurnCompletion,
    VisibleMessage,
    WriteBlock,
)
from .impl.host import SESSION_PLUGIN_EVENTS, SessionPluginHost, require_active_turn
from .impl.wiring import (
    SESSION_PLUGIN_CONSUMER_NAME,
    close_app_session_plugins,
    wire_app_session_plugins,
)

__all__ = [
    "ConversationBlockPort",
    "DEFAULT_MAX_INPUT_MESSAGES",
    "EditOwnBlock",
    "MAX_INPUT_MESSAGES_CAP",
    "ReadOwnBlock",
    "ReadVisibleMessages",
    "ResolveConversationId",
    "SESSION_PLUGIN_CONSUMER_NAME",
    "SESSION_PLUGIN_EVENTS",
    "SETTINGS_KEY",
    "SessionBlock",
    "SessionBlockPermissionError",
    "SessionContext",
    "SessionPlugin",
    "SessionPluginConfig",
    "SessionPluginConfigReader",
    "SessionPluginHost",
    "SessionPluginTransientError",
    "TurnCompletion",
    "VisibleMessage",
    "WriteBlock",
    "close_app_session_plugins",
    "read_session_plugin_config",
    "require_active_turn",
    "resolve_turn_bindings",
    "wire_app_session_plugins",
]
