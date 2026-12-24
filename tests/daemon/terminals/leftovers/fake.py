# A process table that stands in for the undecided mechanism. It records what
# a real one must get right: descent from a launch is remembered independently
# of the parent being alive and of the process group, and a reused pid carries
# another birth marker.
"""Fake leftover mechanism."""

from dataclasses import dataclass

from mobe.core.app.terminals.leftovers import LaunchIdentity, LeftoverProcess

LAUNCH = "launch-1"
LEADER = LaunchIdentity(LAUNCH, 100, "born-100")


@dataclass
class Row:
    marker: str
    launch: str | None
    group: int
    stubborn: bool = False


class FakeProcesses:
    def __init__(self) -> None:
        self.rows: dict[int, Row] = {}
        self.signalled: list[int] = []
        self.finds = 0
        self.unknown = False
        self.end_error: OSError | None = None

    def add(self, pid: int, *, launch: str | None = LAUNCH, group: int = 100,
            marker: str | None = None, stubborn: bool = False) -> LeftoverProcess:
        self.rows[pid] = Row(marker or f"born-{pid}", launch, group, stubborn)
        return LeftoverProcess(pid, self.rows[pid].marker)

    def find(self, identity, *, timeout):
        self.finds += 1
        if self.unknown:
            return None
        return tuple(LeftoverProcess(pid, row.marker) for pid, row in sorted(self.rows.items())
                     if row.launch == identity.launch_id)

    def end(self, processes, *, timeout):
        if self.end_error is not None:
            raise self.end_error
        for process in processes:
            row = self.rows.get(process.pid)
            if row is None or row.marker != process.birth_marker:
                continue
            self.signalled.append(process.pid)
            if not row.stubborn:
                del self.rows[process.pid]
