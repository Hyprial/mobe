"""A start whose work is done must complete, however busy the harness actor is.

The coordinator reads the actor's version, writes to the journal, and hands the
request to the port thread, which reads the version again and stamps the
completion with it.  The router accepts the coordinator's version or the next
one.  Every message the actor handles adds one, so two ordinary messages
between the reads make the router drop a correct completion.  The coordinator
then waits out its timeout and asks again, with the same window.  The first
quiet window ends it: the start is late.  Without one before the deadline, the
start is undone although its work was done.  Both outcomes have a case here.

How to read a failure: a message that starts with ``WRONG REASON`` means the
set-up did not produce this situation.  A message that starts with ``THEORY``
is the defect.  Every case prints its facts; run pytest with ``-rA`` to see
them for passing cases too.

A completion may fall between two asks once, so ``PROMPT_TRIES`` allows a few
asks after the work is done; more than that counts as late.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from mobe.core.app.lifecycle_manager import LifecycleOperation, LifecycleState

from ..support import _spec
from .support import COMPLETION_TIMEOUT, OPERATION_DEADLINE, Facts, Rig

BuildRig = Callable[..., Rig]

PROMPT_TRIES = 3
BUSY_TRIES = 8


@pytest.fixture
def build_rig(tmp_path: Path, actor_host: object) -> Iterator[BuildRig]:
    rigs: list[Rig] = []

    def build(*, launch_seconds: float = 0.0, store_delay: float = 0.0) -> Rig:
        rigs.append(Rig(tmp_path, actor_host, launch_seconds=launch_seconds, store_delay=store_delay))
        return rigs[-1]

    yield build
    for rig in rigs:
        rig.close()


def _assert_completed(facts: Facts) -> None:
    """Report the defect only when the recorded facts show exactly the defect."""

    print(facts)
    assert facts.starts == 1, f"WRONG REASON: the program was not started exactly once: {facts}"
    assert facts.done_after is not None and facts.done_after < OPERATION_DEADLINE * 0.75, (
        f"WRONG REASON: the work was not done well before the deadline: {facts}"
    )
    if facts.state is LifecycleState.COMPLETED:
        if facts.tries_after_done > PROMPT_TRIES:
            assert facts.dropped >= PROMPT_TRIES, f"WRONG REASON: late, but nothing was dropped: {facts}"
            pytest.fail(f"THEORY (late): completions were dropped before one was taken: {facts}")
        return
    assert facts.committed == 0 and facts.dropped >= 3, (
        f"WRONG REASON: the completions were not dropped again and again: {facts}"
    )
    assert "deadline" in (facts.error or ""), f"WRONG REASON: not a deadline: {facts}"
    pytest.fail(f"THEORY (hang): the work was done, every completion was dropped: {facts}")


def test_a_finished_start_completes_although_the_version_moves_on_every_try(
    build_rig: BuildRig,
) -> None:
    """Red today, always: one ordinary maintenance pass falls in every window."""

    rig = build_rig()
    rig.journal.in_window = rig.maintenance_pass
    facts = rig.run(LifecycleOperation.create("busy", _spec()))
    assert facts.windows and min(moved for moved, _ in facts.windows) >= 2, (
        f"WRONG REASON: a window had fewer than two messages: {facts}"
    )
    _assert_completed(facts)


def test_a_finished_start_is_not_late_because_the_first_tries_were_busy(
    build_rig: BuildRig,
) -> None:
    """Red today, always: the same as above, but the ninth window is quiet."""

    rig = build_rig()
    busy = iter(range(BUSY_TRIES))

    def pass_while_busy() -> None:
        if next(busy, None) is not None:
            rig.maintenance_pass()

    rig.journal.in_window = pass_while_busy
    facts = rig.run(LifecycleOperation.create("late", _spec()))
    assert all(moved >= 2 for moved, _ in facts.windows[:BUSY_TRIES]), (
        f"WRONG REASON: a busy window had fewer than two messages: {facts}"
    )
    _assert_completed(facts)


@pytest.mark.parametrize("messages", [0, 1])
def test_the_same_start_completes_at_once_when_the_actor_is_quiet(
    build_rig: BuildRig, messages: int
) -> None:
    """Green control: no message, or the single one that the router allows for."""

    rig = build_rig()

    def send() -> None:
        for _ in range(messages):
            rig.client.drain_readiness_reports()

    rig.journal.in_window = send
    facts = rig.run(LifecycleOperation.create("quiet", _spec()))
    _assert_completed(facts)
    assert facts.elapsed < OPERATION_DEADLINE / 2, facts


def test_a_start_longer_than_one_wait_completes_when_the_actor_is_quiet(
    build_rig: BuildRig,
) -> None:
    """Green control: the first completion may be lost, the next ask gets it."""

    rig = build_rig(launch_seconds=COMPLETION_TIMEOUT * 3)
    _assert_completed(rig.run(LifecycleOperation.create("slow", _spec())))


@pytest.mark.parametrize(
    ("store_delay", "gap"),
    [
        pytest.param(0.0, 0.010, id="store-0ms-gap-100ms"),
        pytest.param(0.005, 0.040, id="store-50ms-gap-400ms"),
        pytest.param(0.030, 0.010, id="store-300ms-gap-100ms"),
        pytest.param(0.030, 0.005, id="store-300ms-gap-50ms"),
    ],
)
def test_a_slow_store_and_steady_traffic_do_not_lose_a_finished_start(
    build_rig: BuildRig, store_delay: float, gap: float
) -> None:
    """Nobody aims at the window here; the ids give the unscaled times.

    The window holds one journal read and one journal write, so it is at least
    twice the store delay.  With the version check, the first two cases pass,
    because fewer than two messages fit, and the last two fail: at least four
    messages fit into every window.  Without it all pass.

    The program needs a seventh of the deadline.  About sixty delayed journal
    accesses come before the work is done, so the slowest cases are ready after
    about 2.8 s of the 5.25 s that ``_assert_completed`` allows, and about six
    asks are left before the deadline.
    """

    rig = build_rig(launch_seconds=OPERATION_DEADLINE / 7, store_delay=store_delay)
    _assert_completed(rig.run(LifecycleOperation.create("paced", _spec()), gap=gap))
