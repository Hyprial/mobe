# Decision record (file header; no inline comments by repository rule):
# - ``TERMINAL_AGENT_TELEPORT_ENABLED`` is the single internal switch gating
#   terminal-agent teleport (step 5, #2468).  It defaults to ``False`` with no
#   CLI flag, GUI option, config setting or environment variable so existing
#   behaviour and refusal text stay unchanged until cutover.
"""Agent teleport slice 2: wire, chunk sender and target staging (library only).

Nothing here is registered into daemon startup, the request catalog, OpenAPI or
the CLI; later slices consume this package.  See ``contract/agent-teleport``.
"""

from mobe.core.engine.teleport.errors import (
    TELEPORT_CHUNK_BYTES,
    TELEPORT_ERROR_CODES,
    TELEPORT_OPS,
    TELEPORT_VERSION,
    TeleportError,
)
from mobe.core.engine.teleport.frames import (
    ChunkRequest,
    Frame,
    decode_chunk_request,
    decode_frame,
    decode_reply,
    encode_chunk_request,
    encode_error_reply,
    encode_frame,
    encode_reply,
)
from mobe.core.engine.teleport.handler import (
    bind_staging_receiver,
    handle_teleport_query,
)
from mobe.core.engine.teleport.keys import TeleportKey, parse_teleport_key
from mobe.core.engine.teleport.sender import SendResult, send_stream
from mobe.core.engine.teleport.staging import StagingReceiver, staging_root

TERMINAL_AGENT_TELEPORT_ENABLED = False


def terminal_agent_teleport_enabled() -> bool:
    """Whether terminal agents may take part in teleport (default off)."""

    return bool(TERMINAL_AGENT_TELEPORT_ENABLED)


__all__ = [
    "ChunkRequest",
    "Frame",
    "SendResult",
    "StagingReceiver",
    "TELEPORT_CHUNK_BYTES",
    "TELEPORT_ERROR_CODES",
    "TELEPORT_OPS",
    "TELEPORT_VERSION",
    "TERMINAL_AGENT_TELEPORT_ENABLED",
    "TeleportError",
    "TeleportKey",
    "bind_staging_receiver",
    "decode_chunk_request",
    "decode_frame",
    "decode_reply",
    "encode_chunk_request",
    "encode_error_reply",
    "encode_frame",
    "encode_reply",
    "handle_teleport_query",
    "parse_teleport_key",
    "send_stream",
    "staging_root",
    "terminal_agent_teleport_enabled",
]
