"""File-descriptor and thread stability across repeated transport lifecycles.

Decision record (file header; no inline comments by repository rule):
- Each cycle opens a connected loopback pair through ``open_session``,
  declares a query handler, liveliness token, subscriber, and liveliness
  observer, verifies live query traffic, calls ``reconfigure_connect``,
  verifies post-reconfigure query traffic, and closes registrations and
  sessions cleanly.
- Counts are compared against cycle 2 rather than before cycle 1 so any
  one-time runtime initialization on the first session pair settles before the
  baseline snapshot is recorded.
- On Linux, ``/proc/self/status`` is also read so native worker threads are
  counted alongside Python's ``threading.active_count()``.
- zenoh's runtime threads that become idle end by themselves after 10 seconds.
  A cycle may use one more of them than the cycles before it, so a reading right
  after a cycle can differ by one without a leak. The baseline is therefore read
  12 seconds after cycle 2, when only lasting threads are left. The last reading
  waits up to 13 seconds for exactly that count: a leaked thread never ends, so
  the counts then never become equal. "At most the baseline" is not enough: the
  idle threads that end would hide a leak from a baseline that still has them.
"""

from __future__ import annotations

import gc
import os
import stat
import threading
import time

from mobe.core.runtime.ports import KeySpace

from ..conftest import open_session
from ..support import Collector, free_endpoint, unique_actor

CYCLES = 5
BASELINE_CYCLE = 2
IDLE_THREADS_GONE = 12.0


def _fd_count() -> int:
    if os.name == "nt":
        return 0
    count = 0
    for entry in os.listdir("/dev/fd"):
        try:
            mode = os.fstat(int(entry)).st_mode
        except OSError:
            continue
        if not stat.S_ISDIR(mode):
            count += 1
    return count


def _os_thread_count() -> int | None:
    status_path = "/proc/self/status"
    if not os.path.isfile(status_path):
        return None
    with open(status_path, encoding="utf-8") as handle:
        for line in handle:
            if line.startswith("Threads:"):
                return int(line.split()[1])
    return None


def _snapshot() -> tuple[int, int, int | None]:
    gc.collect()
    return (_fd_count(), threading.active_count(), _os_thread_count())


def _settled_baseline() -> tuple[int, int, int | None]:
    time.sleep(0.15 if _os_thread_count() is None else IDLE_THREADS_GONE)
    return _snapshot()


def _settled_snapshot(
    expected: tuple[int, int, int | None], *, timeout: float = IDLE_THREADS_GONE + 1.0
) -> tuple[int, int, int | None]:
    deadline = time.monotonic() + timeout
    current = _snapshot()
    while current != expected and time.monotonic() < deadline:
        time.sleep(0.05)
        current = _snapshot()
    return current


def _wait_query(peer, key: str, payload: bytes, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        samples = peer.query(key, payload, timeout=0.5)
        if len(samples) == 1 and samples[0].payload == payload:
            return
        time.sleep(0.01)
    raise AssertionError(f"query on {key} did not return {payload!r} within {timeout}s")


def _run_lifecycle_cycle(impl: str, index: int) -> None:
    keys = KeySpace()
    endpoint = free_endpoint()
    actor = unique_actor(f"cycle{index}")
    query_key = f"{keys.prefix}/feed-read/{actor}"
    live_key = keys.actor_liveliness(actor)
    inbox_key = keys.inbox_all(actor)

    owner = open_session(impl, listen=(endpoint,))
    peer = open_session(impl, connect=(endpoint,))
    registrations = []
    try:
        registrations.append(
            owner.declare_query_handler(
                query_key, lambda _selector, payload: [(query_key, payload or b"")]
            )
        )
        registrations.append(owner.declare_liveliness(live_key))
        registrations.append(owner.subscribe(inbox_key, Collector()))
        registrations.append(peer.observe_liveliness(live_key, Collector()))

        _wait_query(peer, query_key, b"before-reconfigure")
        peer.reconfigure_connect((endpoint,))
        _wait_query(peer, query_key, b"after-reconfigure")
    finally:
        for registration in reversed(registrations):
            try:
                registration.close()
            except Exception:
                pass
        peer.close()
        owner.close()


def test_repeated_open_query_reconfigure_close_keeps_fd_and_thread_counts_flat(
    impl: str,
) -> None:
    baseline = None
    for index in range(1, CYCLES + 1):
        _run_lifecycle_cycle(impl, index)
        if index == BASELINE_CYCLE:
            baseline = _settled_baseline()
    assert baseline is not None
    final = _settled_snapshot(baseline)
    assert final == baseline, (
        f"{impl} resource counts drifted between cycle {BASELINE_CYCLE} "
        f"({baseline}) and cycle {CYCLES} ({final})"
    )
