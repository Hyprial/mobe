"""The GUI wiring acceptance matrix stays a manifest over existing tests."""

from pathlib import Path

import pytest

from scripts.verify import gui_wiring_acceptance as matrix

ROOT = Path(__file__).resolve().parents[4]


def test_matrix_has_the_six_flows_and_the_runnable_feed_slice() -> None:
    assert [flow.ident for flow in matrix.FLOWS] == [f"ACC-{n}" for n in range(1, 7)] + ["ACC-6-feed"]
    states = {flow.ident: flow.state for flow in matrix.FLOWS}
    assert states["ACC-1"] == "BLOCKED"
    assert states["ACC-6"] == "BLOCKED"
    for ident in ("ACC-2", "ACC-3", "ACC-4", "ACC-5", "ACC-6-feed"):
        assert states[ident] == "RUNNABLE"


def test_every_runnable_command_names_an_existing_acceptance_file() -> None:
    for flow in matrix.FLOWS:
        assert flow.state == "RUNNABLE" or not flow.commands
        for command in flow.commands:
            path = ROOT / command[3]
            assert path.is_file(), path
            assert path.suffix == ".mjs"


def test_blocked_flows_have_a_reason() -> None:
    for flow in matrix.FLOWS:
        if flow.state == "BLOCKED":
            assert flow.reason


def _fake(state: str):
    return lambda flow, timeout=1800: {"id": flow.ident, "name": flow.name, "state": state, "reason": "", "commands": []}


def test_all_pass_returns_zero(monkeypatch) -> None:
    monkeypatch.setattr(matrix, "run_flow", _fake("PASS"))
    assert matrix.main(["--all"]) == matrix.PASS


def test_fail_returns_one(monkeypatch) -> None:
    monkeypatch.setattr(matrix, "run_flow", _fake("FAIL"))
    assert matrix.main(["--all"]) == matrix.FAIL


def test_pass_plus_blocked_returns_blocked(monkeypatch) -> None:
    def mixed(flow, timeout=1800):
        return {"id": flow.ident, "name": flow.name, "state": "BLOCKED" if flow.ident == "ACC-1" else "PASS", "reason": "", "commands": []}
    monkeypatch.setattr(matrix, "run_flow", mixed)
    assert matrix.main(["--all"]) == matrix.BLOCKED


def test_missing_build_returns_blocked(monkeypatch) -> None:
    monkeypatch.setattr(matrix, "built", lambda: False)
    result = matrix.run_flow(matrix.by_id("ACC-2"))
    assert result["state"] == "BLOCKED"


def test_blocked_flow_run_returns_blocked() -> None:
    assert matrix.main(["--run", "ACC-1"]) == matrix.BLOCKED


def test_unknown_flow_is_non_zero() -> None:
    with pytest.raises(SystemExit) as error:
        matrix.main(["--run", "ACC-99"])
    assert error.value.code != 0
