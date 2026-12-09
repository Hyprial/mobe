# Deflake (2026-11-03, workflow wf-ff332cef #implDF): _SESSION_EVENT_BUDGET
# was a hand-coded 2.0s guess and test_confirmation_cannot_overwrite_a_
# concurrent_session_takeover went red in CI (run 45309) when the register
# event did not settle within it under shard load (3-CPU cgroup quota).
# Same class the CI workflow declared the MOBE_TEST_WAIT_SECONDS knob for
# (2026-10-09 ruling: deadlines only bound the waits; assertions check state,
# not speed). The budget still waits on the real condition (the correlation's
# settlement event); every caller in this tree waits for an event that IS
# expected to arrive, so widening only adds tolerance, never vacuity.
# S9 layer F (2026-12-09) deleted the SessionActor; its wiring, scripted
# agent commands and register helpers went with it. Only the shared Agent
# test identity and the wait budget remain.
from __future__ import annotations

import os

from tests.support.runtime.waiting_support import Budget

OWNER = "op"
NODE = "node-1"
ACTOR = f"agent:{OWNER}:{NODE}:foo"

_SESSION_EVENT_BUDGET = Budget(
    seconds=float(os.environ.get("MOBE_TEST_WAIT_SECONDS", "5.0")),
    origin="MOBE_TEST_WAIT_SECONDS (CI-declared shard wait budget; was a 2.0s guess)",
)
