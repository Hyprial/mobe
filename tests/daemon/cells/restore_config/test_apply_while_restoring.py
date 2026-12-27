"""A different Agent's policy can take effect before the restore round ends."""

import pytest

from mobe.kernel import DaemonRequestError, RequestPortError, ipc_errors
from tests.daemon.cells.restore_config.rig import A, B, P0, P1, Rig, boot, digest


def _assert_one_replacement(rig: Rig) -> None:
    first, second = rig.host.processes(B)
    old, new = first.observed.ref, second.observed.ref
    assert rig.host.history(B) == [
        ("enter", old), ("start", old), ("stop", old), ("enter", new), ("start", new),
    ]
    assert [first.allow, second.allow] == [P0, P1]
    assert not first.running and second.running
    assert rig.host.peak[B] == 1


def _assert_never_gated(rig: Rig) -> None:
    rows = rig.ipc("ps")["connectors"]
    assert {A, B} <= {row["name"] for row in rows}
    agents = rig.ipc("agent.list")["agents"]
    assert {A, B} <= {row["actor"] for row in agents}
    with pytest.raises(RequestPortError) as refusal:
        rig.ipc(
            "message.send", {"from": f"user:{rig.app.owner}", "to": [], "summary": "probe", "message": "probe"},
        )
    assert refusal.value.code == ipc_errors.INVALID_ARGUMENT


def test_b_applies_cell_policy_after_a_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    with boot(monkeypatch, hold_alpha=False) as rig:
        rig.wait_for_boot()
        rig.assert_settled()
        original = rig.cell(B).revision
        rig.assert_applied(B, original, P0)
        assert digest(P0) != digest(P1)

        changed = rig.write_policy(B, P1)
        rig.assert_applied(B, changed, P1)
        _assert_one_replacement(rig)

        with pytest.raises(DaemonRequestError, match="cell revision conflict") as refusal:
            rig.update(B, P0, expected=original)
        assert refusal.value.data == {"expected": original, "current": changed}
        rig.assert_applied(B, changed, P1)
        _assert_one_replacement(rig)


def test_b_applies_cell_policy_before_a_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    with boot(monkeypatch, hold_alpha=True) as rig:
        rig.wait_for_boot()
        rig.assert_alpha_in_flight()
        assert digest(P0) != digest(P1)
        _assert_never_gated(rig)

        changed = rig.write_policy(B, P1)
        rig.assert_alpha_in_flight()
        try:
            rig.assert_applied(B, changed, P1)
        except Exception as error:
            rig.note_old_barrier_evidence(error, changed)
            raise
        _assert_one_replacement(rig)
        rig.assert_alpha_in_flight()

        rig.host.release_alpha.set()
        rig.assert_settled()
        _assert_one_replacement(rig)
        assert len(rig.host.processes(A)) == 1
