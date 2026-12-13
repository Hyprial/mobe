"""Post-turn session plugin layer (public face).

Session plugins are post-turn conversation writers only. Delivery intercepts
and existing quota/reply-reminder hook lanes stay in ``hooks`` and
``biz_hooks`` respectively.
"""

from .impl.binding import TurnBindingResolver, resolve_turn_bindings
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
    RecapDraft,
    RecapGenerationRequest,
    RecapGenerator,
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
from .impl.generation import (
    GatewayRecapGenerator,
    RecapGenerationError,
)
from .impl.host import SESSION_PLUGIN_EVENTS, SessionPluginHost, require_active_turn
from .impl.recap import (
    RECAP_BLOCK_KIND,
    RecapPlugin,
    build_recap_messages,
    parse_recap_response,
)
from .impl.wiring import (
    SESSION_PLUGIN_CONSUMER_NAME,
    build_default_plugins,
    close_app_session_plugins,
    wire_app_session_plugins,
    wire_session_plugins,
)

__all__ = [
    "ConversationBlockPort",
    "DEFAULT_MAX_INPUT_MESSAGES",
    "EditOwnBlock",
    "GatewayRecapGenerator",
    "MAX_INPUT_MESSAGES_CAP",
    "RECAP_BLOCK_KIND",
    "ReadOwnBlock",
    "ReadVisibleMessages",
    "RecapDraft",
    "RecapGenerationError",
    "RecapGenerationRequest",
    "RecapGenerator",
    "RecapPlugin",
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
    "TurnBindingResolver",
    "TurnCompletion",
    "VisibleMessage",
    "WriteBlock",
    "build_default_plugins",
    "build_recap_messages",
    "close_app_session_plugins",
    "parse_recap_response",
    "read_session_plugin_config",
    "require_active_turn",
    "resolve_turn_bindings",
    "wire_app_session_plugins",
    "wire_session_plugins",
]
