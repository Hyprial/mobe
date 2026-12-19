# Decision record (file header; no inline comments by repository rule):
# - Core boundary slice 2 (#1333), 2026-12-20: matrix.diagnose reaches the F2
#   referee through the mobe.core.runtime.harness public face instead of the
#   probe implementation module.  That lazy face binds each export into its own
#   namespace on first access, so a referee patched onto the probe module is no
#   longer the one diagnose calls.  test_diagnose_delegates_to_referee patches
#   the face binding that diagnose uses; the assertion is unchanged.
"""Restored read-only diagnosis shares the F2 probe referee."""

from pathlib import Path

import pytest

from mobe.core.domain.messaging.dispatch import matrix
from mobe.core.runtime import harness as runtime_harness
from mobe.core.runtime.harness import probe


@pytest.mark.parametrize(
    "run",
    [probe.ProbeRun(0, ""), probe.ProbeRun(1, "rate limit"),
     probe.ProbeRun(None, "missing"), probe.ProbeRun(0, "ok", timed_out=True)],
)
def test_diagnose_uses_f2_verdict_without_writing_or_selecting(run, monkeypatch):
    monkeypatch.setattr(matrix, "recorded_capabilities", lambda: ())
    readings = matrix.diagnose("fast", runner=lambda *_: run)
    assert [reading.status for reading in readings] == [
        probe.classify_run(run)[0]
    ] * len(matrix.TIERS["fast"])
    assert matrix.resolve("fast").selected == matrix.TIERS["fast"][0]
    assert matrix.resolve("fast").readings == ()


def test_diagnose_delegates_to_referee(monkeypatch):
    calls = []
    run = probe.ProbeRun(0, "looks alive")

    def referee(observed):
        calls.append(observed)
        return "unavailable", "probe-error", None

    monkeypatch.setattr(matrix, "recorded_capabilities", lambda: ())
    monkeypatch.setattr(runtime_harness, "classify_run", referee)
    readings = matrix.diagnose("super", runner=lambda *_: run)
    assert calls == [run] * len(matrix.TIERS["super"])
    assert all(reading.status == "unavailable" for reading in readings)


def test_tiers_shell_does_not_own_the_store_or_prober():
    from mobe.cli.commands.agent.runtime import tiers

    source = Path(tiers.__file__).read_text()
    assert "RuntimeCapabilityStore" not in source
    assert "RuntimeProber" not in source


def test_shared_tier_report_can_diagnose_without_changing_static_selection(monkeypatch):
    from mobe.cli.commands.workflow.internal import dispatch

    monkeypatch.setattr(matrix, "recorded_capabilities", lambda: ())
    monkeypatch.setattr(matrix, "workflow_reminders", lambda: [])
    report = dispatch.tier_report(
        "super", probe=True, runner=lambda *_: probe.ProbeRun(1, "quota")
    )
    assert report["selection"]["super"]["model"] == matrix.TIERS["super"][0].model
    assert all(row["status"] == "unavailable" for row in report["diagnostics"]["super"])
