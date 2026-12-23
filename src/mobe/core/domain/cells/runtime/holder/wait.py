"""Conflict attempts are spaced independently for each organization."""

from collections.abc import Callable
from dataclasses import dataclass

Key = tuple[str, str]


@dataclass(slots=True)
class _Attempt:
    duration_ms: int
    until_ms: int
    last_differing_ms: int


class ConflictWait:
    def __init__(self, monotonic_ms: Callable[[], int]) -> None:
        self._now = monotonic_ms
        self._attempts: dict[Key, _Attempt] = {}

    def expire(self) -> None:
        cutoff = self._now() - 1_200_000
        for key, attempt in tuple(self._attempts.items()):
            if attempt.last_differing_ms <= cutoff:
                del self._attempts[key]

    def active(self, key: Key) -> bool:
        attempt = self._attempts.get(key)
        return attempt is not None and self._now() < attempt.until_ms

    def differing(self, key: Key) -> None:
        self._attempts[key].last_differing_ms = self._now()

    def attempted(self, key: Key) -> None:
        now = self._now()
        previous = self._attempts.get(key)
        duration = 5000 if previous is None else min(600_000, 2 * previous.duration_ms)
        self._attempts[key] = _Attempt(duration, now + duration, now)
