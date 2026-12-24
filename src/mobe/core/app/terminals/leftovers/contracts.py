# Leftover processes of a finished terminal (design: hc-only agents, section 2
# and step 0; issue 2462).
# - The birth marker is an opaque string. The kernel helpers write different
#   formats, and step 0 has not chosen which one is captured at launch.
# - The marker must be captured while the program is alive. Reading it from the
#   pid after the program ended could describe a stranger.
# - No process group or session field appears here: whether the pid that hc
#   reports leads its own group is not measured yet.
# To settle once step 0 has chosen a mechanism (this interface is provisional):
# - mark a launch when it starts, and capture its birth marker there;
# - give end() the launch, so a container can be ended as a whole;
# - keep time back for the second look;
# - end processes that were started while the others were being ended;
# - forget finished launches, and store the birth identity so that a check is
#   still possible after a daemon restart;
# - refuse a marker made of the pid alone: the kernel's CPU sample falls back to
#   "pid:<pid>", which is not a birth identity.
"""Values and the mechanism port for processes a finished terminal left behind."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


def is_identity_text(value: object) -> bool:
    """Whether ``value`` can name a launch or a birth: text that is not blank."""
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True, slots=True)
class LaunchIdentity:
    """What was recorded about one terminal launch; any part may be missing."""

    launch_id: str | None
    pid: int | None
    birth_marker: str | None

    @property
    def complete(self) -> bool:
        return (is_identity_text(self.launch_id) and is_identity_text(self.birth_marker)
                and type(self.pid) is int and self.pid > 0)


@dataclass(frozen=True, slots=True)
class LeftoverProcess:
    """One process proven to belong to a launch. A bare pid cannot be expressed."""

    pid: int
    birth_marker: str

    def __post_init__(self) -> None:
        if type(self.pid) is not int or self.pid <= 0 or not is_identity_text(self.birth_marker):
            raise ValueError("a leftover process needs a pid and its birth marker")


class LeftoverState(StrEnum):
    CLEAR = "clear"
    ENDED = "ended"
    ALIVE = "alive"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class LeftoverResult:
    """``processes``: ended for ENDED, survivors for ALIVE, and for UNKNOWN
    what the first look found when the end could not be confirmed."""

    state: LeftoverState
    processes: tuple[LeftoverProcess, ...] = ()
    detail: str | None = None


class LeftoverMechanism(Protocol):
    """Platform access to the processes of one launch.

    ``find`` returns every live process proven to descend from the launch, the
    program itself included, and ``None`` when that cannot be proven either
    way. ``end`` signals only processes whose birth marker still matches. Both
    return within ``timeout`` seconds and report failure with ``OSError`` or
    ``ProcessLivenessProbeError``.
    """

    def find(self, identity: LaunchIdentity, *, timeout: float) -> tuple[LeftoverProcess, ...] | None: ...

    def end(self, processes: tuple[LeftoverProcess, ...], *, timeout: float) -> None: ...
