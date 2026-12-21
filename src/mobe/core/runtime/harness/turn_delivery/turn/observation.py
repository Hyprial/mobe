"""Read only the existing turn owner's locked projection.

``NoticedTurnProjection`` reports to the agent directory (#1543, design §A.3) whenever
the in-flight turn changes: turn start, completion, I/O failure and a failed child
all pass through that one field, so one hook covers the four turn runtime writers.
"""
from mobe.core.domain.cells.observability.model import RunFacts
from mobe.core.runtime.ports import AgentDirectoryNotice, ignore_agent_directory_notice


class NoticedTurnProjection:
    notice: AgentDirectoryNotice = staticmethod(ignore_agent_directory_notice)

    def __setattr__(self, name: str, value: object) -> None:
        changed = name == "in_flight" and value is not getattr(self, "in_flight", None)
        object.__setattr__(self, name, value)
        if changed:
            self.notice()


def read_turn_facts(projection):
    with projection.lock:
        busy = projection.in_flight is not None
        return RunFacts(source_epoch=projection.run_epoch, known=projection.run_known,
                        running=True, open_count=int(busy), resync_required=not projection.run_known,
                        since_ms=projection.run_since_ms if busy else None,
                        since_monotonic_ms=projection.run_since_monotonic_ms if busy else None)
