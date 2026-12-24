"""Judge a bounded call by events: it must return while another call is parked.

Several tests proved "this call does not wait for that one" with a stopwatch:
the call had to finish in under N seconds.  #1975: the margin between N and
the normal duration was as small as 1.5x, so a busy machine turned a correct
product red.  The property those tests want is not a duration.  It is an
order of events: the call returns while the other call is still parked.

A parked stand-in cannot end on its own, so that order cannot depend on how
fast the machine is: a slow machine changes when the call returns, never
whether the stand-in was still parked when it did.

The other direction needs a bound too.  A product that waits for ever would
hang the test at the call itself, where nothing says what it was waiting for,
so the call runs on its own thread and the wait for it is bounded.

That bound is a constant of this module, not a multiple of the product's own
timeout.  The defect it guards against could be exactly a longer product
timeout, and deriving the guard from the suspect would make the failure
unbounded again: with the product's pane timeout raised to an hour, a
twenty-fold guard waits twenty hours.  The caller still passes the product's
declared patience, for the failure message only, so a report can set the
observed bound next to the bound the product promised.

One shape is the mirror image: not "the call returns while the other is
parked" but "these calls are all parked at the same time".  A restore that
starts three harnesses used to be judged by its wall time, because three
serial starts take three times as long as three overlapping ones.  Parking
every start until the test has seen them all shows the overlap directly, and
a serial product fails by never reaching the last start at all.

The three limits below are constants of this module, each for one wait:

- ``_ABANDONED_PARK_SECONDS`` is how long a stand-in stays parked unless its
  test releases it.  It is a deadman for an abandoned test only; a finished
  test releases its stand-in.
- ``_RELEASE_JOIN_SECONDS`` is how long to wait for a released stand-in to
  report that it returned.
- ``RETURN_LIMIT_SECONDS`` is how long the call under test may take before the
  test fails.  The calls it guards answer in about a second on this machine,
  including the product's own timeout; the rest of the call is synchronous
  work with no bound of its own, so a slow machine stretches it too.  Thirty
  seconds leaves that work an order of magnitude more room than the product's
  patience, and still fails a call that waits for ever.  A caller may raise it
  where the product's normal answer is slower.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

_ABANDONED_PARK_SECONDS = 120.0

_RELEASE_JOIN_SECONDS = 30.0

RETURN_LIMIT_SECONDS = 30.0


class ParkedCall:
    """A stand-in for a call that hangs until the test releases it.

    ``entered`` is set when the product reaches the call, ``returned`` when
    the stand-in leaves.  Between the two the call is parked.
    """

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.returned = threading.Event()

    def __call__(self, *_args: Any, **_kwargs: Any) -> None:
        self.entered.set()
        try:
            self.release.wait(_ABANDONED_PARK_SECONDS)
        finally:
            self.returned.set()

    @property
    def parked(self) -> bool:
        return self.entered.is_set() and not self.returned.is_set()

    def describe(self) -> str:
        return (
            f"entered={self.entered.is_set()} returned={self.returned.is_set()}"
        )


class CallNeverReturned(AssertionError):
    """The call under test overran the bound the test set for it."""


class BoundedCall:
    """A call running on its own thread, so that waiting for it can be bounded.

    Use it directly when the assertion belongs inside the call's own lifetime:
    start the call, observe what it is doing, then ask for the result.
    """

    def __init__(
        self,
        call: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        limit: float,
        patience: float | None,
        patience_name: str,
    ) -> None:
        self._call = call
        self._limit = limit
        self._patience = patience
        self._patience_name = patience_name
        self._done = threading.Event()
        self._outcome: dict[str, Any] = {}

        def run() -> None:
            try:
                self._outcome["value"] = call(*args, **kwargs)
            except BaseException as error:  # noqa: BLE001 - re-raised on the test thread
                self._outcome["error"] = error
            finally:
                self._done.set()

        self._worker = threading.Thread(
            target=run, name="bounded-call-under-test", daemon=True
        )
        self._worker.start()

    def result(self) -> Any:
        """Return the call's value, or fail with its state once the bound passes."""

        if not self._done.wait(self._limit):
            raise CallNeverReturned(
                f"{_name(self._call)} did not return within {self._limit:g}s"
                f"{self._declared()}"
            )
        self._worker.join(_RELEASE_JOIN_SECONDS)
        if "error" in self._outcome:
            raise self._outcome["error"]
        if self._worker.is_alive():
            raise CallNeverReturned(
                f"{_name(self._call)} returned but its thread did not finish within "
                f"{_RELEASE_JOIN_SECONDS:g}s"
            )
        return self._outcome["value"]

    def _declared(self) -> str:
        if self._patience is None:
            return ""
        return f" (the product declares {self._patience_name}={self._patience:g}s)"


def run_bounded(
    call: Callable[..., Any],
    *args: Any,
    limit: float = RETURN_LIMIT_SECONDS,
    patience: float | None = None,
    patience_name: str = "",
    **kwargs: Any,
) -> BoundedCall:
    """Start ``call`` on its own thread and return the handle to its result."""

    return BoundedCall(
        call, args, kwargs, limit=limit, patience=patience, patience_name=patience_name
    )


def returns_while_parked(
    call: Callable[..., Any],
    *args: Any,
    parked: ParkedCall,
    patience: float,
    patience_name: str,
    limit: float = RETURN_LIMIT_SECONDS,
    **kwargs: Any,
) -> Any:
    """Run ``call`` and return its value; it must come back while ``parked`` is parked.

    ``patience`` is the product's own declared bound for the wait under test
    and ``patience_name`` names it; both appear in the failure message only.
    ``limit`` bounds how long the call itself may take, so a product that
    waits for ever fails here with the stand-in's state instead of hanging
    the run.
    """

    running = run_bounded(
        call, *args, limit=limit, patience=patience, patience_name=patience_name, **kwargs
    )
    try:
        return running.result()
    except CallNeverReturned as error:
        raise CallNeverReturned(
            f"{error}: it waited for a call that is still parked [{parked.describe()}]"
        ) from None


def assert_still_parked(parked: ParkedCall, what: str) -> None:
    """Fail unless the stand-in was reached and has not returned.

    "Reached" is not required at the moment of the call's return: the
    product's worker may be scheduled late on a loaded machine, and a stand-in
    that nobody has reached yet is exactly as hung as a parked one.  Use
    :func:`assert_reached` after the call to show that it was reached at all.
    """

    assert not parked.returned.is_set(), (
        f"{what} ended before the call returned: the product waited for it "
        f"instead of giving up [{parked.describe()}]"
    )


def assert_reached(parked: ParkedCall, what: str) -> None:
    """Fail unless the product reached the stand-in at some point."""

    assert parked.entered.is_set(), f"the product never reached the {what} stand-in"


def release(parked: ParkedCall) -> None:
    """Let a stand-in go and wait until it has returned.

    A stand-in runs on one of the product's fixed worker threads; leaving it
    parked would keep that worker busy for the next test.  A stand-in that was
    never reached has nothing to return from and is not waited for.
    """

    parked.release.set()
    if parked.entered.wait(_RELEASE_JOIN_SECONDS):
        assert parked.returned.wait(_RELEASE_JOIN_SECONDS), (
            "a released stand-in did not return: "
            f"[{parked.describe()}]"
        )


def _name(call: Any) -> str:
    return getattr(call, "__name__", None) or repr(call)


class ParkedGroup:
    """Stand-ins for several calls of one kind, all parked until released together.

    ``peak`` is the largest number of them in flight at the same time, which
    is what "these calls overlap" means without a stopwatch.
    """

    def __init__(self, expected: int) -> None:
        self.expected = expected
        self.release = threading.Event()
        self.all_entered = threading.Event()
        self.peak = 0
        self._lock = threading.Lock()
        self._entered = 0
        self._returned = 0

    def __call__(self, *_args: Any, **_kwargs: Any) -> None:
        with self._lock:
            self._entered += 1
            self.peak = max(self.peak, self._entered - self._returned)
            if self._entered == self.expected:
                self.all_entered.set()
        try:
            self.release.wait(_ABANDONED_PARK_SECONDS)
        finally:
            with self._lock:
                self._returned += 1

    def describe(self) -> str:
        with self._lock:
            return (
                f"{self._entered}/{self.expected} entered, {self._returned} returned, "
                f"peak in flight {self.peak}"
            )


def assert_overlapped(
    group: ParkedGroup, what: str, *, limit: float = RETURN_LIMIT_SECONDS
) -> None:
    """Require that all of the expected calls were in flight at the same time.

    A serial product parks the first call and never reaches the rest, so it
    fails here with the counts rather than with a duration.
    """

    assert group.all_entered.wait(limit), (
        f"the {what} did not all run at once within {limit:g}s: {group.describe()}; "
        "serial execution parks the first call and never reaches the others"
    )
    assert group.peak == group.expected, (
        f"at most {group.peak} of {group.expected} {what} were in flight at once: "
        f"{group.describe()}"
    )


__all__ = [
    "BoundedCall",
    "CallNeverReturned",
    "ParkedCall",
    "ParkedGroup",
    "assert_overlapped",
    "assert_reached",
    "assert_still_parked",
    "release",
    "returns_while_parked",
    "run_bounded",
]
