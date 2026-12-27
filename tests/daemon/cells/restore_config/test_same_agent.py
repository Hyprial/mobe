"""Updates during a member's own restore converge without another launch."""

import pytest

from tests.daemon.cells.restore_config.rig import A, B, P0, P1, boot, digest


def test_same_agent_adopts_once_and_replays_latest_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    with boot(monkeypatch, hold_alpha=True) as rig:
        rig.wait_for_boot()
        rig.assert_alpha_in_flight()
        assert digest(P0) != digest(P1)
        original = rig.cell(A).revision
        [restoring] = rig.host.processes(A)
        assert restoring.allow == P0 and restoring.policy == digest(P0)
        entered = [("enter", restoring.observed.ref)]
        assert rig.host.history(A) == entered
        target = rig.target(A)

        changed = rig.write_policy(A, P1)
        reverted = rig.write_policy(A, P0)
        assert original < changed < reverted
        rig.assert_alpha_in_flight()
        assert rig.host.history(A) == entered
        assert not any(key == target.key for _, key, _ in rig.settled)
        assert not any(agent_id == target.agent.agent_id for agent_id, _ in rig.effects)

        rig.host.release_alpha.set()
        rig.assert_applied(A, reverted, P0)
        rig.assert_settled()
        assert rig.host.processes(A) == (restoring,)
        assert rig.host.history(A) == [*entered, ("start", restoring.observed.ref)]
        assert rig.host.peak[A] == 1
        assert len(rig.host.processes(B)) == 1
        assert [revision for cell, revision in rig.adoptions if cell == target.agent.cell_id] == [reverted]
        assert all(released for agent_id, released in rig.effects if agent_id == target.agent.agent_id)
