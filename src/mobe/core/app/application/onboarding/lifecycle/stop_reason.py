# Decision record:
# - Why a serving application stopped is policy, so it is recorded here and
#   not read back from the diagnostic ``_StopRequestTrace`` (whose docstring
#   says it carries no stop policy and whose ``last`` is overwritten by the
#   most recent request).
# - ``logout`` is honoured only when the logout request is the only kind of
#   stop that was ever requested for this run.  Any other source (signal,
#   IPC shutdown, home-ownership loss, restore failure, ...) is sticky and
#   makes the reason ``shutdown`` whatever order the requests arrived in, so a
#   SIGTERM can never be turned into a reopened bootstrap by a later or an
#   earlier logout.  A run that recorded no request at all is ``shutdown``.
# - Independent monotonic flags keep the exit classification independent of
#   arrival order. An involuntary stop overrides deliberate intent as well as
#   logout; neither a signal nor IPC can erase a recorded failure stop.
"""The explicit stop reason a serving ``DaemonApplication`` reports."""

from __future__ import annotations

from collections.abc import Callable

__all__ = ["STOP_LOGOUT", "STOP_SHUTDOWN", "StopFlags"]

STOP_LOGOUT = "logout"
STOP_SHUTDOWN = "shutdown"


class StopFlags:
    """Sticky stop policy of one application run."""

    __slots__ = ("logout", "operator", "unexpected")

    def __init__(self) -> None:
        self.logout = False
        self.operator = False
        self.unexpected = False

    def note(self, source: str) -> None:
        if source == "auth-logout":
            self.logout = True
        elif source in ("ipc-shutdown", "signal"):
            self.operator = True
        else:
            self.unexpected = True

    def bind(self, callback: Callable[[], None], source: str) -> Callable[[], None]:
        def request() -> None:
            self.note(source)
            callback()

        return request

    @property
    def reason(self) -> str:
        return STOP_LOGOUT if self.logout and not (self.operator or self.unexpected) else STOP_SHUTDOWN

    @property
    def deliberate(self) -> bool:
        return (self.logout or self.operator) and not self.unexpected
