"""Session command shapes still named by the route coordinator.

The SessionActor, its projections, events and the lease sweep command are
deleted (S9 layer F, 2026-12-09). The four command dataclasses stay because
the route coordinator types its request union with them.
"""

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
    tmux_session: str | None = None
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
