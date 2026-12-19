"""Owner reads bypass lossy hook/progress paths and preserve receipt fences.

Decisions:
- S9 (layer 4): the carrier boundary reports ``session.turn.started`` and
  ``session.turn.ended`` and their ``_record_carrier_turn_*`` recorders were
  removed.  The session's open run now comes from a ``session.turn.refresh``
  report (kept for layer B); the end-before-start receipt ordering those
  recorders kept left with them, so its assertions were deleted.
- S9 layer F (2026-12-09): the interactive_sessions table, its session actor
  command and the carrier turn ledgers are deleted, so the fenced
  session-facts case was deleted with them.
- S9 layer B (2026-12-09): ``session.turn.refresh`` is retired; a member's open run
  comes from ``agent.member.turn.refresh``.  No case here called it.
"""
from mobe.core.app.actor_custody import standalone_actor_host_registry
import time

from mobe.core.runtime.harness.turn_delivery.turn.turn_runtime import TurnRuntime
from mobe.core.runtime.harness.turn_delivery.turn.turn_ports import CloseTurnPumpCommand
from tests.daemon.turns.test_turn_actor_runtime import _enqueue, _wait_until


def test_managed_turn_read_is_owner_current_and_has_monotonic_age():
    runtime = TurnRuntime(name="cell-test", io_submit=lambda *args: None,
                          io_interrupt=lambda *args: None, io_close=lambda *args: None,
                          io_abort=lambda *args: None, io_failure_decision=lambda *args: None, actor_host_fallback=standalone_actor_host_registry)
    try:
        assert runtime.read_run_facts().known
        runtime.submit(_enqueue("one"))
        _wait_until(lambda: runtime.read_in_flight() is not None)
        first = runtime.read_run_facts()
        assert first.open_count == 1 and first.since_ms is not None
        assert first.since_monotonic_ms <= time.monotonic_ns() // 1_000_000
        assert runtime.read_run_facts() == first
    finally:
        runtime.submit(CloseTurnPumpCommand("close-cell-test", deadline_ms=100))
        assert runtime.drain(1)


