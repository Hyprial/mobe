# Decision record (#2464, 2026-12-25):
# - Every Agent runs in a terminal of the private hc core. This port is the only way the rest of mobe reaches it, and
#   each call is one call of hc: run, kill, the status stream, send and read. A harness adds only its start arguments.
# - The notice carries no message text. The inbox keeps the message, and the caller decides when a notice is due.
# - hc does not know who looks at a terminal. mobe opens every view, so the implementation answers ``viewed`` itself.
# - "Not running" and "cannot tell" are different answers. A caller must not start a second program on the latter.
"""The terminal an Agent member runs in."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from ..member_terminal import MemberTerminalKey


class AgentActivity(Enum):
    STARTING = "starting"
    IDLE = "idle"
    WORKING = "working"
    BLOCKED = "blocked"
    ERROR = "error"
    STOPPED = "stopped"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class AgentTerminalState:
    """``turn`` goes up each time the program stops working; ``detail`` is the program's own word for a block or error."""

    activity: AgentActivity
    turn: int = 0
    since_ms: int | None = None
    detail: str | None = None
    viewed: bool = False


@dataclass(frozen=True, slots=True)
class AgentCommand:
    argv: tuple[str, ...]
    cwd: str
    env: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class NoticeResult:
    """``started`` is None if the program does not report status; ``turn`` is the one the notice went into."""

    started: bool | None
    turn: int


class AgentTerminalError(Exception):
    """hc refused or did not answer; the text is hc's own."""


class AgentTerminals(Protocol):
    def start(self, key: MemberTerminalKey, command: AgentCommand) -> None: ...

    def stop(self, key: MemberTerminalKey) -> None:
        """Return only after the program has ended."""
        ...

    def state(self, key: MemberTerminalKey) -> AgentTerminalState: ...

    def subscribe(self, changed: Callable[[MemberTerminalKey, AgentTerminalState], None]) -> Callable[[], None]:
        """Report every change until the returned function is called."""
        ...

    def notice(self, key: MemberTerminalKey, line: str) -> NoticeResult: ...

    def screen(self, key: MemberTerminalKey, *, lines: int = 0) -> str: ...


__all__ = [
    "AgentActivity", "AgentCommand", "AgentTerminalError", "AgentTerminalState", "AgentTerminals", "NoticeResult",
]
