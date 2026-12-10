"""The GUI wiring acceptance matrix stays a manifest over existing tests."""

from pathlib import Path

from scripts.verify import gui_wiring_acceptance as matrix

ROOT = Path(__file__).resolve().parents[3]


def test_matrix_has_the_six_flows_and_expected_states() -> None:
    assert [flow.ident for flow in matrix.FLOWS] == [f"ACC-{n}" for n in range(1, 7)]
    states = {flow.ident: flow.state for flow in matrix.FLOWS}
    assert states["ACC-1"] == "BLOCKED"
    assert states["ACC-6"] == "BLOCKED"
    for ident in ("ACC-2", "ACC-3", "ACC-4", "ACC-5"):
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
