"""Errors for agent tool profiles and their git-author resolution.

AgentRuntimeError moved to mobe.core.runtime.ports.agent_runtime so runtime
ports and harness adapters share the error type without importing domain.cells.
"""

from __future__ import annotations

from mobe.core.runtime.ports.interface import (
    AgentRuntimeError,
    GitAuthorUnresolvedError,
)

__all__ = ["AgentRuntimeError", "GitAuthorUnresolvedError"]
