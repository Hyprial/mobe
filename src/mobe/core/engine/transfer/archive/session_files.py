"""Old names of the conversation-file rules, for the old teleport only.

The rules live with each harness, in ``core/edge/adapters/harness/<name>/home``;
other callers use the table in ``core/app/composition/harness_conversations``. This file
goes away together with the old teleport.
"""

from __future__ import annotations

from mobe.core.edge.adapters.harness.claude.interface import conversations as _claude
from mobe.core.edge.adapters.harness.codex.interface import conversations as _codex
from mobe.core.edge.adapters.harness.pi.interface import conversations as _pi
from mobe.core.runtime.ports.interface import (
    SessionFileAmbiguous as SessionFileAmbiguous,
    SessionFileError as SessionFileError,
    SessionFileNotFound as SessionFileNotFound,
    SessionFileOutsideCwd as SessionFileOutsideCwd,
    claude_project_dir_name as claude_project_dir_name,
)

TRANSFERABLE_HARNESSES = frozenset({"pi", "codex", "claude"})

claude_session_file = _claude.claude_session_file
claude_session_file_in_session_root = _claude.claude_session_file_in_session_root
claude_session_target = _claude.claude_session_target
claude_session_target_in_session_root = _claude.claude_session_target_in_session_root
codex_rollout_file = _codex.codex_rollout_file
codex_rollout_file_in_session_root = _codex.codex_rollout_file_in_session_root
codex_rollout_target = _codex.codex_rollout_target
codex_rollout_target_in_session_root = _codex.codex_rollout_target_in_session_root
pi_session_dir_name = _pi.pi_session_dir_name
pi_session_file = _pi.pi_session_file
pi_session_file_in_dir = _pi.pi_session_file_in_dir
pi_session_target = _pi.pi_session_target
rewrite_pi_session_cwd = _pi.rewrite_pi_session_cwd
