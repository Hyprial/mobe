# Decision record (#2464, 2026-12-25):
# - Every Agent runs in a terminal of the private hc core. This port is the only way the rest of mobe reaches it, and
#   each call is one call of hc: run, kill, the status stream, send and read. A harness adds only its start arguments.
# - The notice carries no message text. It is typed only while hc says that the program is idle (#2827). mobe does not
#   count turns: the Agent reads the inbox and says itself when a message is handled.
# - No state from hc is never "idle". Some programs report nothing while they ask a person something, and the Enter of a
#   notice would answer that.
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
    """``detail`` is the program's own word for a block or error."""

    activity: AgentActivity
    since_ms: int | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class AgentCommand:
    argv: tuple[str, ...]
    cwd: str
    env: Mapping[str, str]


class AgentTerminalError(Exception):
    """hc refused or did not answer; the text is hc's own."""


class AgentBlocked(AgentTerminalError):
    """The program waits for a person; a notice was not typed."""


class AgentNotReady(AgentTerminalError):
    """Not now: the program is not idle, its input box is not certainly empty, or hc gave no answer. Try again."""


class AgentTerminals(Protocol):
    def start(self, key: MemberTerminalKey, command: AgentCommand) -> None: ...

    def stop(self, key: MemberTerminalKey) -> None:
        """Return only after the program has ended."""
        ...

    def state(self, key: MemberTerminalKey) -> AgentTerminalState: ...

    def subscribe(self, changed: Callable[[MemberTerminalKey, AgentTerminalState], None]) -> Callable[[], None]:
        """Report every change until the returned function is called."""
        ...

    def notice(self, key: MemberTerminalKey, line: str, *, ref: str | None = None) -> None:
        """Type one line and press Enter, only into the empty input box of an idle program.

        Raises ``AgentBlocked`` while the program waits for a person, else ``AgentNotReady``. With *ref* only that
        terminal gets the line, not the one of a later start.
        """
        ...

    def screen(self, key: MemberTerminalKey, *, lines: int = 0) -> str: ...


__all__ = [
    "AgentActivity", "AgentBlocked", "AgentCommand", "AgentTerminalError", "AgentTerminalState", "AgentTerminals",
]
