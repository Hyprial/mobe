# Decision record (file header; no inline comments by repository rule):
# - Core boundary slice 1 (#1332): these four pure session command dataclasses
#   are named by the transport network SessionRouteCoordinator request union
#   and carry no implementation state. Moving them to runtime ports removes
#   the edge.adapters.transport -> core/app dependency while core/app's
#   operations.session_ports retains a thin compatibility re-export.
"""Session command shapes named by the route coordinator."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RegisterSessionCommand:
    correlation_id: str
    actor: str
    cwd: str
    command: tuple[str, ...]
    source: str
    session_ref: str
    runtime: str = "claude_interactive"
    channel_confirmed: bool = False
    channel_build_version: str | None = None
    channel_protocol_version: int | None = None
    owner_fence: bool | None = None
    channel_lease_token: str | None = None
    process_pid: int | None = None
    process_identity: str | None = None
    manage_agent: bool = True
    refuse_live_incumbent: bool = False


@dataclass(frozen=True, slots=True)
class RefreshSessionCommand:
    correlation_id: str
    actor: str
    session_ref: str
    channel_lease_token: str | None = None
    manage_agent: bool = True
    force_bind: bool = False


@dataclass(frozen=True, slots=True)
class HeartbeatSessionCommand:
    correlation_id: str
    actor: str
    session_ref: str
    channel_lease_token: str | None = None
    manage_agent: bool = True
    force_bind: bool = False


@dataclass(frozen=True, slots=True)
class UnregisterSessionCommand:
    correlation_id: str
    actor: str
    session_ref: str
    manage_agent: bool = True


__all__ = [
    "HeartbeatSessionCommand",
    "RefreshSessionCommand",
    "RegisterSessionCommand",
    "UnregisterSessionCommand",
]
