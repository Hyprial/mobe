"""A retired producer epoch cannot acknowledge a receipt-eviction gap.

Decisions:
- S9 (layer 4): ``_register`` no longer called the removed ``session.register``.
- S9 layer F (2026-12-09): the interactive_sessions table and the session
  actor command ``_register`` sent are deleted, so the cases that needed an
  applied ``session.turn.refresh`` were deleted with them.  The ledger case
  below needs no session and is unchanged.
- S9 layer B (2026-12-09): the published ``session.turn.refresh`` and its tests are
  deleted; the capability flags this ledger case passes are spelled here.
"""

from mobe.core.domain.cells.observability.projection import RunLedger

CAPABILITIES = {
    "wholeSessionTurns": True,
    "preparation": True,
    "permissionWait": False,
    "producerActivity": False,
}


def test_retired_epoch_does_not_clear_receipt_eviction_gap():
    ledger = RunLedger(capacity=1)
    def refresh(boot, seq=0):
        return ledger.refresh(
            "mount", producer_epoch=boot, seq=seq, runs=[],
            capabilities=CAPABILITIES, at_ms=1, monotonic_ms=1,
        )
    refresh("boot-A", 5)
    refresh("boot-B")
    ledger.record("mount", "r1", "start", at_ms=1, monotonic_ms=1)
    ledger.record("mount", "r2", "start", at_ms=2, monotonic_ms=2)
    assert refresh("boot-A", 6) == (False, False)
    assert ledger.snapshot("mount").resync_required is True
    assert refresh("boot-B", 1) == (True, True)
