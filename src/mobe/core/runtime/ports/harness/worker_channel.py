# Decision record (core boundary slice 3, 2026-12-20, #1334):
# - WorkerAuthorityPolicy, WorkerChannel, and worker_mcp_server_config moved
#   from core/runtime/harness/turn_delivery/channel/worker_channel into
#   core/runtime/ports/harness so harness adapters consume them via the
#   runtime.ports public face without importing runtime.harness.impl.
# - MOBE_MESSAGE_TOOLS are the tools of mobe's own MCP server that every start allows by name, in addition to the rules
#   the member already has, so that messages and task results never wait at a permission dialog. Each program adds its
#   own prefix. harness_delegate, harness_admit_member and shell commands are not part of it.
"""Per-worker Harness MCP channel value types."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from mobe.kernel import child_state_environment

from ..agent_runtime import AgentRuntimeContext

__all__ = [
    "MOBE_MESSAGE_TOOLS",
    "WorkerAuthorityPolicy",
    "WorkerChannel",
    "worker_mcp_server_config",
]

MOBE_MESSAGE_TOOLS = (
    "harness_read", "harness_read_body", "harness_reply", "harness_ack", "harness_send", "harness_whoami",
    "harness_targets", "harness_progress", "workflow_complete", "workflow_fail",
)


@dataclass(frozen=True, slots=True)
class WorkerAuthorityPolicy:
    """The adapter-produced launch option bundle for one managed worker."""

    launch_options: Mapping[str, object]
    version: int
    digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.launch_options, Mapping):
            raise ValueError("worker authority launch options must be a mapping")
        options = dict(self.launch_options)
        if set(options) - {"allowedTools", "disallowedTools"}:
            raise ValueError(
                "worker authority launch options contain unsupported keys"
            )
        allowed = options.get("allowedTools")
        if not isinstance(allowed, list) or any(
            not isinstance(item, str) or not item for item in allowed
        ):
            raise ValueError(
                "worker authority allowedTools must be a list of non-empty strings"
            )
        denied = options.get("disallowedTools")
        if denied is not None and (
            not isinstance(denied, list)
            or any(not isinstance(item, str) or not item for item in denied)
        ):
            raise ValueError(
                "worker authority disallowedTools must be a list of non-empty strings"
            )
        if type(self.version) is not int or self.version < 1:
            raise ValueError("worker authority version must be a positive int")
        object.__setattr__(self, "launch_options", MappingProxyType(options))


@dataclass(frozen=True, slots=True)
class WorkerChannel:
    """One managed worker's own Harness identity and daemon wiring.

    ``full_access`` lifts the harness's own command sandbox; only the main
    Agent's Codex launches set it (#1652).
    """

    actor: str
    session_ref: str
    mobe_home: Path
    state_dir: Path
    mcp_server: dict[str, object]
    allowed_tools: tuple[str, ...]
    disallowed_tools: tuple[str, ...] = ()
    authority: WorkerAuthorityPolicy | None = None
    node_id: str = ""
    owner: str = ""
    runtime_context: AgentRuntimeContext | None = field(
        default=None, repr=False, compare=False
    )
    full_access: bool = False

    def identity_environment(self) -> dict[str, str]:
        """The worker's daemon-bound identity + daemon pinning as env."""

        environment = {
            "MOBE_WORKER_ACTOR": self.actor,
            "MOBE_WORKER_SESSION_REF": self.session_ref,
            "MOBE_MANAGED_WORKER": "1",
            **child_state_environment(self.mobe_home, self.state_dir),
        }
        if self.node_id:
            environment["MOBE_NODE_ID"] = self.node_id
        if self.owner:
            environment["MOBE_OWNER"] = self.owner
        return environment

    def pi_environment(self) -> dict[str, str]:
        """The pi carrier for this channel: identity + daemon pinning as env."""

        return self.identity_environment()


def worker_mcp_server_config(
    *,
    actor: str,
    session_ref: str,
    mobe_home: Path,
    state_dir: Path,
    python_executable: str | None = None,
) -> dict[str, object]:
    """Compose the worker's mobe stdio MCP server definition."""

    if not actor or not session_ref:
        raise ValueError("worker channel requires actor and session_ref")
    return {
        "type": "stdio",
        "command": python_executable or sys.executable,
        "args": [
            "-P",
            "-m",
            "mobe.core.edge.api.mcp.entry",
            "agent-channel",
            "--actor",
            actor,
        ],
        "env": {
            **child_state_environment(mobe_home, state_dir),
            "MOBE_WORKER_SESSION_REF": session_ref,
        },
    }
