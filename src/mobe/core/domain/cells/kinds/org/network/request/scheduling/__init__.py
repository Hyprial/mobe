"""Schedule periodic mailbox queries on a daemon's worker thread."""

from collections.abc import Callable, Iterable, Set
from dataclasses import dataclass

DEFAULT_GAP_SECONDS = 2.5
IDLE_SECONDS = 75.0
ACTIVE_SECONDS = 20.0
RECENT_SECONDS = 600.0
MIN_PAUSE_SECONDS = 65.0


@dataclass(frozen=True, order=True, slots=True)
class MailboxKey:
    space_id: str
    mailbox_id: str = ""
    operation: str = ""


@dataclass(frozen=True, slots=True)
class MailboxWork:
    key: MailboxKey
    recent_until: float = float("-inf")
    expires_at: float = float("inf")


@dataclass(slots=True)
class _Timing:
    work: MailboxWork
    first_due: float
    last_poll: float | None = None
    retry_at: float | None = None
    failures: int = 0
    request_until: float = float("-inf")
    issued_until: float = float("-inf")
    urgent_at: float | None = None

    def fresh_invitation(self, now: float) -> bool:
        return (
            self.work.key.operation == "invitation"
            and now < min(self.work.expires_at, max(self.work.recent_until, self.issued_until))
        )

    def due(self, now: float, fast: float) -> float:
        if self.retry_at is not None:
            due = self.retry_at
        elif self.last_poll is None:
            due = self.first_due
        else:
            recent = now < max(self.work.recent_until, self.request_until, self.issued_until)
            due = self.last_poll + (fast if recent or not self.work.key.operation else ACTIVE_SECONDS)
        return due if self.urgent_at is None else min(due, self.urgent_at)


class MailboxSchedule:
    def __init__(self, clock: Callable[[], float], *, fast: float, gap: float) -> None:
        self.clock = clock
        self.fast = fast
        self.gap = gap
        self.entries: dict[MailboxKey, _Timing] = {}
        self._query_after = float("-inf")
        self._paused_until = float("-inf")
        self._just_paused = False
        self._resume_first: set[MailboxKey] = set()
        self._expedited: set[MailboxKey] = set()

    def update(self, work: Iterable[MailboxWork]) -> None:
        current = {item.key: item for item in work}
        now = self.clock()
        for key in self.entries.keys() - current.keys():
            del self.entries[key]
        self._resume_first.intersection_update(current)
        self._expedited.intersection_update(current)
        for key, item in current.items():
            if key in self.entries:
                self.entries[key].work = item
            else:
                self.entries[key] = _Timing(item, now)

    def reset_attempts(self) -> None:
        now = self.clock()
        for timing in self.entries.values():
            timing.first_due = now
            timing.last_poll = None
            timing.retry_at = None
            timing.failures = 0
            timing.request_until = float("-inf")

    def invitation_issued(self, key: MailboxKey, recent_until: float) -> None:
        timing = self.entries.get(key)
        if timing is not None:
            timing.issued_until = max(timing.issued_until, recent_until)
            if timing.urgent_at is None:
                timing.urgent_at = self.clock()

    def ready(self, visited: set[MailboxKey]) -> MailboxKey | None:
        now = self.clock()
        if now < max(self._query_after, self._paused_until):
            return None
        if self._just_paused:
            self._just_paused = False
            self._resume_first = {key for key, timing in self.entries.items() if timing.fresh_invitation(now)}
        candidates = []
        for key, timing in self.entries.items():
            due = timing.due(now, self.fast)
            if key not in visited and now >= due and now < timing.work.expires_at:
                priority = 2
                if timing.urgent_at is not None and key not in self._expedited:
                    priority = 0
                elif key in self._resume_first and timing.fresh_invitation(now):
                    priority = 1
                candidates.append((priority, due, key))
        if not candidates:
            return None
        priority, _, key = min(candidates)
        if priority == 0:
            self._expedited.add(key)
        else:
            self._expedited.clear()
        return key

    def delay(self, blocked: Set[MailboxKey] = frozenset()) -> float:
        now = self.clock()
        due = min((timing.due(now, self.fast) for key, timing in self.entries.items()
                   if key not in blocked and now < timing.work.expires_at), default=float("inf"))
        return max(0.0, max(due, self._query_after, self._paused_until) - now)

    def complete(
        self, key: MailboxKey, result: bool | None, *, queried_at: float | None = None,
        refusal: tuple[float, int | None] | None = None, request_until: float | None = None,
    ) -> None:
        now = self.clock()
        timing = self.entries[key]
        timing.urgent_at = None
        self._resume_first.discard(key)
        if queried_at is not None:
            self._query_after = queried_at + self.gap
        if request_until is not None:
            timing.request_until = max(timing.request_until, request_until)
        if refusal is not None:
            refused_at, retry_after_ms = refusal
            try:
                retry_seconds = (retry_after_ms or 0) / 1000
            except OverflowError:
                retry_seconds = float("inf")
            self._paused_until = refused_at + max(MIN_PAUSE_SECONDS, retry_seconds)
            self._just_paused = True
        elif result is False:
            timing.failures = min(timing.failures + 1, 3)
            timing.retry_at = now + self.fast * timing.failures
            return
        timing.last_poll = queried_at if queried_at is not None else now
        timing.failures = 0
        timing.retry_at = None
