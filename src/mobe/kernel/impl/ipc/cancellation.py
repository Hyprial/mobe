"""Cooperative cancellation scoped to one explicitly cancellable request.

Transport disconnect is never a rollback for durable mutations. Callers and
handlers opt in only for the parked sign-in status read, whose wait ends
when its client goes away. Context propagation follows the carrier's worker task.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import threading


class RequestCancellation:
    def __init__(self) -> None:
        self._cancelled = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self) -> None:
        self._cancelled.set()


_CURRENT: ContextVar[RequestCancellation | None] = ContextVar('request_cancellation', default=None)


def current_request_cancellation() -> RequestCancellation | None:
    return _CURRENT.get()


@contextmanager
def request_cancellation(cancellation: RequestCancellation) -> Iterator[None]:
    token = _CURRENT.set(cancellation)
    try:
        yield
    finally:
        _CURRENT.reset(token)
