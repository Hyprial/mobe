# A scripted process table that stands in for the undecided mechanism. It does
# not model how processes are found; test_real_processes.py states that.
"""Fake leftover mechanism."""

from mobe.core.app.terminals.leftovers import LaunchIdentity, LeftoverProcess

LAUNCH = "launch-1"
LEADER = LaunchIdentity(LAUNCH, 100, "born-100")


class FakeProcesses:
    def __init__(self, *pids: int) -> None:
        self.alive = [LeftoverProcess(pid, f"born-{pid}") for pid in pids]
        self.stubborn = False
        self.unknown = False
        self.end_error: OSError | None = None
        self.finds: list[float] = []
        self.ends: list[float] = []

    def find(self, identity, *, timeout):
        self.finds.append(timeout)
        return None if self.unknown else tuple(self.alive)

    def end(self, processes, *, timeout):
        self.ends.append(timeout)
        if not self.stubborn:
            self.alive = [process for process in self.alive if process not in processes]
        if self.end_error is not None:
            raise self.end_error
