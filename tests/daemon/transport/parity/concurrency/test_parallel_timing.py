"""Four queries at once from one session: the Rust transport keeps Python's time.

Decision record (file header; no inline comments by repository rule):
- This is the timing half of the concurrency tests; the proof that does not
  depend on timing is ``test_authority.py::test_four_queries_are_in_their_
  handlers_at_once``. Four queries whose handlers each take half a second are
  sent at once from one session. A transport that serves one query at a time
  takes about four times half a second; one that sends them in parallel takes
  about half a second.
- The two implementations are measured in the same test, alternating, and the
  best of three rounds is compared, because a CI machine is loaded and a single
  slow round says nothing about the transport. The bound is a ratio to the
  Python time measured here, not a number of seconds: 1.5 x.
- It is not parametrised over ``impl``: the Python transport is the reference
  the Rust one is compared with, so both are built by this test through the
  same ``open_session`` the rest of the suite uses.
- Each handler is held for a fixed half a second rather than released by the
  test, because the claim is about time. A handler that never holds longer is
  a weaker claim; so the measured time is only compared with the Python one,
  which pays the same holds.
- Every round's seconds are printed (visible with pytest's ``-s``), and on
  failure they are also in the message: one number without the others cannot
  be judged. A passing run therefore leaves its times in a log kept with ``-s``.
"""

from __future__ import annotations

import time

from ..conftest import open_session
from ..support import free_endpoint
from ._blocked import Result, handler_key

HOLD = 0.5
ROUNDS = 3
BOUND = 1.5


def _one_round(impl: str) -> float:
    """Send four queries at once from one session; return the seconds they took."""

    endpoint = free_endpoint()
    owner = open_session(impl, listen=(endpoint,))
    try:
        peer = open_session(impl, connect=(endpoint,))
    except BaseException:
        owner.close()
        raise
    try:
        keys = [handler_key(f"timing-{index}") for index in range(4)]

        def answering(key: str):
            def handler(selector, payload):
                del selector, payload
                time.sleep(HOLD)
                return [(key, b"answer")]

            return handler

        for key in keys:
            peer.declare_query_handler(key, answering(key))
        _wait_until_served(owner, keys)
        began = time.monotonic()
        results = [
            Result(lambda key=key: owner.query(key, b"ask", timeout=20.0)) for key in keys
        ]
        for result in results:
            result.start()
        for result in results:
            result.wait()
        seconds = time.monotonic() - began
        for result, key in zip(results, keys):
            samples = result.value
            assert [(s.key, s.payload) for s in samples] == [(key, b"answer")], (
                f"a query of the {impl} transport came back as {samples}"
            )
        return seconds
    finally:
        peer.close()
        owner.close()


def _wait_until_served(owner, keys: list[str], *, timeout: float = 10.0) -> None:
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        answers = [owner.query(key, b"ready", timeout=1.0) for key in keys]
        if all(len(answer) == 1 for answer in answers):
            return
        time.sleep(0.02)
    raise AssertionError(f"a handler was never served: {keys}")


def test_four_queries_at_once_take_the_rust_transport_no_longer_than_the_python_one() -> None:
    times: dict[str, list[float]] = {"python": [], "rust": []}
    for round_number in range(ROUNDS):
        for impl in ("python", "rust"):
            seconds = _one_round(impl)
            times[impl].append(seconds)
            print(f"PARALLEL_QUERIES round={round_number} {impl}={seconds:.4f}s", flush=True)

    best = {impl: min(rounds) for impl, rounds in times.items()}
    report = " ".join(f"{impl}={rounds}" for impl, rounds in times.items())
    assert best["rust"] <= best["python"] * BOUND, (
        f"four parallel queries took {best['rust']:.2f} s on the Rust transport and "
        f"{best['python']:.2f} s on the Python one (best of {ROUNDS}, bound "
        f"{BOUND:g} x); all rounds: {report}"
    )

