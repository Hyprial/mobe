"""Conversation block edit, publish whitelist and ``feed.blocks.publish`` handlers.

Decision notes (feed/recap Slice 3, #746 §2-§4, 2026-12-13):
- Exposes external IPC handlers (``edit_block``, ``set_member_publish``,
  ``publish_block``) and the internal authenticated-agent own-edit port
  (``edit_own_block_as_agent``, ``read_block_edit``) for session plugins.
"""

from __future__ import annotations

from .edit import edit_block, edit_own_block_as_agent, read_block_edit, read_block_edits
from .publish import publish_block, set_member_publish

__all__ = [
    "edit_block",
    "edit_own_block_as_agent",
    "publish_block",
    "read_block_edit",
    "read_block_edits",
    "set_member_publish",
]
