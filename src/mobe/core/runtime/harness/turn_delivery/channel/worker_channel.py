"""Per-worker Harness MCP identity for daemon-managed headless harnesses.

A daemon-launched headless worker must reach the Harness daemon as its OWN
canonical actor, not inherit the coordinator's ambient MCP configuration.  This
module mints the worker's mobe MCP server config -- pinned to this
daemon with the worker's identity -- so the worker's ``harness_whoami`` returns
the worker, ``harness_read`` reads the worker's canonical inbox, and
``harness_send`` signs as the worker.  The daemon registers the same
``(actor, sessionRef)`` as a session its fence accepts (see
``DaemonApplication._worker_sessions``).
"""

from __future__ import annotations

from pathlib import Path

from mobe.core.runtime.harness.turn_delivery.channel.templates import (
    load_worker_channel_template,
)
from mobe.core.runtime.ports.interface import (
    AgentRuntimeContext,
    WorkerAuthorityPolicy as WorkerAuthorityPolicy,
    WorkerChannel as WorkerChannel,
    worker_mcp_server_config,
)

WORKER_HARNESS_TOOLS = load_worker_channel_template("managed-worker").harness_tools


def build_worker_channel(
    *,
    actor: str,
    session_ref: str,
    mobe_home: Path,
    state_dir: Path,
    python_executable: str | None = None,
    node_id: str = "",
    owner: str = "",
    runtime_context: AgentRuntimeContext | None = None,
    authority: WorkerAuthorityPolicy | None = None,
    template_name: str = "managed-worker",
    full_access: bool = False,
) -> WorkerChannel:
    """Compose the worker's mobe stdio server pinned to this daemon."""

    server = worker_mcp_server_config(
        actor=actor,
        session_ref=session_ref,
        mobe_home=mobe_home,
        state_dir=state_dir,
        python_executable=python_executable,
    )
    template = load_worker_channel_template(template_name)
    return WorkerChannel(
        actor=actor,
        session_ref=session_ref,
        node_id=node_id,
        owner=owner,
        runtime_context=runtime_context,
        mobe_home=mobe_home,
        state_dir=state_dir,
        mcp_server=server,
        allowed_tools=(
            tuple(authority.launch_options["allowedTools"])
            if authority is not None
            else template.bridge_tools()
        ),
        disallowed_tools=(
            tuple(authority.launch_options.get("disallowedTools", ()))
            if authority is not None
            else ()
        ),
        authority=authority,
        full_access=full_access,
    )
