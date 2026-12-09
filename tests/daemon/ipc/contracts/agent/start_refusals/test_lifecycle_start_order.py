"""lifecycle.start answers a pure parameter error before the model binding check.

Decision record (provider retirement, 2026-12-09)
- Coordinator rule: a pure parameter error (INVALID_ARGUMENT) returns before
  the binding check; if the binding check answers first, the check order is
  wrong and the product order is fixed.  agent.start was put in that order in
  the start walk; lifecycle.start, the funnel for restore and routine wakes,
  still pinned the binding before four parameter checks.
- Each case starts an existing agent that has no binding, so a wrong order
  shows up as MODEL_CONFIGURATION_INCOMPLETE.  The control case carries no
  parameter error and must get exactly that refusal, proving the agent is
  unbound and the binding check is live.
"""

from __future__ import annotations

import pytest

from mobe.core.app.composition.cells import cell_runtime
from mobe.kernel import DaemonRequestError

_CASES = {
    "replace-interactive-without-session": (
        "lifecycle.start",
        {"replaceInteractive": True},
    ),
    "foreign-pinned-owner": ("lifecycle.start", {"pinnedOwner": "someone-else"}),
    "effort-twice": (
        "lifecycle.start",
        {"effort": "high", "args": ["--effort", "low"]},
    ),
    "preflight-without-session": ("lifecycle.resume.preflight", {}),
}


def _refusal(app, tmp_path, method, extra):
    work = tmp_path / "work"
    work.mkdir()
    assert cell_runtime(app) is not None
    app.agents.create("worker", cwd=str(work))
    params = {
        "provider": "claude",
        "name": "worker",
        "headless": True,
        "cwd": str(work),
        **extra,
    }
    with pytest.raises(DaemonRequestError) as raised:
        app.handle(method, params)
    return raised.value.code


def test_an_unbound_start_without_a_parameter_error_gets_the_binding_refusal(
    app, tmp_path
):
    assert (
        _refusal(app, tmp_path, "lifecycle.start", {})
        == "MODEL_CONFIGURATION_INCOMPLETE"
    )


@pytest.mark.parametrize("case", sorted(_CASES))
def test_a_parameter_error_is_answered_before_the_binding_check(app, tmp_path, case):
    method, extra = _CASES[case]
    assert _refusal(app, tmp_path, method, extra) == "INVALID_ARGUMENT"
