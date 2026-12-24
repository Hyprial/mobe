from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from mobe.core.runtime.ports.interface import (
    AgentRuntimeContext,
    ChildEnvironmentLaunch,
    WorkerChannel,
)


def _launch_runtime_context(
    worker_channel: WorkerChannel | None,
    complete_launch: "ChildEnvironmentLaunch | None",
) -> AgentRuntimeContext | None:
    """Return the one P22 context shared by channel and complete launch.

    A P2 launch must carry the same object at both boundaries. A one-sided or
    mismatched context is never treated as legacy.
    """

    channel_context = (
        worker_channel.runtime_context if worker_channel is not None else None
    )
    launch_context = (
        complete_launch.runtime_context if complete_launch is not None else None
    )
    if (channel_context is None) != (launch_context is None):
        raise ValueError(
            "Claude runtime context must be present on both the worker channel "
            "and complete child launch"
        )
    if channel_context is not None and channel_context is not launch_context:
        raise ValueError("Claude worker channel and child launch contexts differ")
    if channel_context is not None and worker_channel is not None:
        if channel_context.actor != worker_channel.actor:
            raise ValueError("Claude runtime context actor differs from worker channel")
    return channel_context


def _validate_runtime_context_environment(
    context: AgentRuntimeContext, environment: Mapping[str, str]
) -> None:
    """Consume P22 roots/environment without deriving or rewriting them."""

    roots = context.roots
    for label, root in (
        ("projection", roots.projection_root),
        ("native", roots.native_root),
        ("session", roots.session_root),
    ):
        if not Path(root).is_absolute():
            raise ValueError(f"Claude {label} root must be absolute")
    runtime_environment = context.environment()
    for name, value in runtime_environment.items():
        if environment.get(name) != value:
            raise ValueError(
                f"Claude complete child environment does not match runtime "
                f"context for {name}"
            )
    if environment.get("CLAUDE_CONFIG_DIR") != str(roots.native_root):
        raise ValueError("Claude config directory differs from runtime native root")
