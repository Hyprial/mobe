# Decision record (file header; no inline comments by repository rule):
# - One rule is tested from every side: the stop is proven only when every
#   program the member is known to have had ended, and at least one is known.
# - Each case that must answer no has a twin, or a second half, in which the
#   same programs do end and the answer is yes, so a proof that always refuses
#   fails here too.
"""The proof that a terminal agent's programs ended on the source."""

from __future__ import annotations

import errno
from pathlib import Path
from typing import Any

import pytest

import mobe.core.engine.teleport as teleport_pkg
from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.engine.teleport.source import SourceRefusal
from mobe.core.engine.teleport.wiring import source_ops, source_proof
from mobe.core.engine.teleport.wiring.source_proof import TerminalProof
from mobe.core.runtime.agent.desired_state import DesiredState
from mobe.core.runtime.ports.interface import TerminalEvidence
from mobe.kernel import DaemonRequestError, HarnessLaunchSpec, ipc_errors

from .support import held_by_connector, running_member


def _quiesce(app: Any) -> tuple[bool, TerminalProof]:
    (spec,) = app.desired_state.load().harnesses
    proof = TerminalProof(app, spec, roles=source_ops.required_roles(spec))
    with proof.watching():
        _, quiescent = source_ops.quiesce(app, "w1", spec.harness, "op-1", proof)
    return quiescent, proof


@pytest.mark.parametrize("harness", ["claude", "codex", "pi"])
def test_switch_on_resolves_a_terminal_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    app, _world = running_member(tmp_path, monkeypatch, harness=harness)
    state = app.desired_state.load()
    target = source_ops.resolve_source_target(state, name="w1")
    assert target.entrypoint == source_ops.ENTRYPOINT_TERMINAL
    assert source_ops.desired_spec(app, "w1", harness) == state.harnesses[0]


def test_switch_on_still_refuses_agy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(teleport_pkg, "TERMINAL_AGENT_TELEPORT_ENABLED", True)
    app, _world = running_member(tmp_path, monkeypatch)
    spec = HarnessLaunchSpec("agy", "w1", False, session_ref="sess-1")
    monkeypatch.setattr(
        app.desired_state, "load", lambda: DesiredState(harnesses=(spec,))
    )
    with pytest.raises(DaemonRequestError) as caught:
        source_ops.desired_spec(app, "w1", "agy")
    assert caught.value.code == ipc_errors.INVALID_ARGUMENT


def test_normal_stop_is_proven_after_the_core_stopped_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, probes_left=3)
    quiescent, _proof = _quiesce(app)
    assert quiescent is True
    assert app.kinds == [LifecycleKind.DEACTIVATE]
    assert world.core is None
    assert world.programs[101].gone and world.programs[101].probes_left == 0


def test_both_codex_programs_must_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, harness="codex", held=False)
    server = world.run("app-server", "s1", 102, dies_when_killed=False)
    held_by_connector(app, world, world.rows[0], server)
    quiescent, proof = _quiesce(app)
    assert quiescent is False
    assert world.programs[101].gone
    assert proof.open_programs() == ((102, "birth-102"),)
    world.end(102)
    assert proof.settled() is True


def test_program_that_outlives_its_terminal_is_not_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, dies_when_killed=False)
    quiescent, _proof = _quiesce(app)
    assert quiescent is False
    assert world.core is None


def test_child_left_in_the_process_group_is_not_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, children=1)
    quiescent, proof = _quiesce(app)
    assert quiescent is False
    assert world.programs[101].gone
    world.programs[101].children = 0
    assert proof.settled() is True


def test_group_that_cannot_be_read_is_not_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, children=1)
    world.group_table_readable = False
    quiescent, _proof = _quiesce(app)
    assert quiescent is False


@pytest.mark.parametrize("dies", [False, True])
def test_restarted_core_with_an_empty_list_proves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dies: bool
) -> None:
    app, world = running_member(tmp_path, monkeypatch, held=False)

    def core_restarts() -> None:
        world.restart_core_empty()
        world.programs[101].gone = dies

    app.before_stop = core_restarts
    quiescent, _proof = _quiesce(app)
    assert world.core == "core-2" and world.rows == []
    assert quiescent is dies


@pytest.mark.parametrize("core", ["empty", "dead"])
def test_nothing_is_stopped_when_hc_shows_no_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, core: str
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    if core == "empty":
        world.restart_core_empty()
    else:
        world.core = None
    before = app.desired_state.load().harnesses
    with pytest.raises(SourceRefusal) as caught:
        _quiesce(app)
    assert "start the agent first with `mobe agent start claude --name w1`" in (
        caught.value.message
    )
    assert app.kinds == []
    assert app.desired_state.load().harnesses == before


def test_program_of_a_lost_terminal_blocks_until_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    world.run("tui", "t0", 100)
    world.rows.pop()
    world.row("tui", "t0", 100, TerminalEvidence.HOST_LOST)
    for _attempt in range(2):
        with pytest.raises(SourceRefusal) as caught:
            _quiesce(app)
        assert "process or process group 100" in caught.value.message
        assert "only if it belongs to this agent" in caught.value.message
        assert app.kinds == []
        assert [row.ref for row in world.rows] == ["t1", "t0"]
    world.end(100)
    quiescent, _proof = _quiesce(app)
    assert quiescent is True
    assert world.removed == ["t1", "t0"]


@pytest.mark.parametrize(
    "evidence", [TerminalEvidence.HOST_LOST, TerminalEvidence.UNKNOWN]
)
def test_row_that_turns_unclear_and_vanishes_is_not_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, evidence: TerminalEvidence
) -> None:
    app, world = running_member(tmp_path, monkeypatch, held=False)
    world.other_terminals = 1
    looks: list[int] = []
    look = world.member_roles_snapshot

    def becomes_unclear() -> None:
        world.end(101)
        world.rows = []
        world.run("tui", "t2", 103)
        world.rows = []
        world.row("tui", "t2", 103, evidence)

    def vanishes_on_the_third_look(keys: Any) -> Any:
        looks.append(1)
        if len(looks) == 3:
            world.rows = []
        return look(keys)

    app.before_stop = becomes_unclear
    monkeypatch.setattr(world, "member_roles_snapshot", vanishes_on_the_third_look)
    quiescent, proof = _quiesce(app)
    assert len(looks) > 3 and world.rows == [] and world.removed == []
    assert quiescent is False
    assert proof.open_programs() == ((103, "birth-103"),)
    world.end(103)
    assert proof.settled() is True


@pytest.mark.parametrize("dies", [False, True])
def test_terminal_that_appears_during_the_stop_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dies: bool
) -> None:
    app, world = running_member(tmp_path, monkeypatch)

    def relaunched() -> None:
        held_by_connector(
            app, world, world.run("tui", "t2", 104, dies_when_killed=dies)
        )

    app.before_stop = relaunched
    quiescent, proof = _quiesce(app)
    assert "t2" in world.removed and world.core is None
    assert (104, "birth-104") in proof.programs
    assert quiescent is dies


def _launch_begins(app: Any) -> None:
    app._member_terminal_connector._launching["w1", "w1"] += 1


def test_launch_in_flight_is_refused_before_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    _launch_begins(app)
    with pytest.raises(SourceRefusal, match="is being started"):
        _quiesce(app)
    assert app.kinds == []


def test_launch_that_begins_during_the_stop_is_not_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.before_stop = lambda: _launch_begins(app)
    quiescent, _proof = _quiesce(app)
    assert quiescent is False


def test_launch_that_fails_during_the_stop_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    (spec,) = app.desired_state.load().harnesses

    def failing_launch() -> None:
        with pytest.raises(RuntimeError, match="requires a worker channel"):
            app._member_terminal_connector(spec, None, None, {})

    app.before_stop = failing_launch
    quiescent, _proof = _quiesce(app)
    assert quiescent is False


def test_another_members_launch_does_not_matter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app._member_terminal_connector._launching["w2", "w2"] += 1
    quiescent, _proof = _quiesce(app)
    assert quiescent is True


def test_terminal_without_a_pid_is_refused_before_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    world.row("tui", "t0", None, TerminalEvidence.HOST_LOST)
    with pytest.raises(SourceRefusal, match="can be identified"):
        _quiesce(app)
    assert app.kinds == []


def test_program_outside_its_own_group_is_refused_before_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch, leads_group=False)
    with pytest.raises(SourceRefusal, match="process group of its own") as caught:
        _quiesce(app)
    assert "starting it again does not change that" in caught.value.message
    assert app.kinds == []


def test_live_program_without_a_readable_birth_is_refused_before_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, held=False)
    world.programs[101].birth_readable = False
    with pytest.raises(SourceRefusal, match="can be identified"):
        _quiesce(app)
    assert app.kinds == []


def test_codex_without_its_app_server_is_refused_before_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch, harness="codex")
    with pytest.raises(SourceRefusal, match="only a part of agent"):
        _quiesce(app)
    assert app.kinds == []


@pytest.mark.parametrize("children", [0, 1])
def test_program_already_gone_when_first_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, children: int
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    world.run("tui", "t0", 100, children=children)
    world.rows.pop()
    world.programs[100].gone = True
    world.row("tui", "t0", 100, TerminalEvidence.HOST_LOST)
    if children:
        with pytest.raises(SourceRefusal, match="can be identified"):
            _quiesce(app)
        assert app.kinds == []
        return
    quiescent, proof = _quiesce(app)
    assert quiescent is True
    assert set(proof.programs) == {(101, "birth-101")}


def test_unrelated_program_with_the_pid_of_an_ended_one_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    world.run("tui", "t0", 100)
    world.rows.pop()
    world.row("tui", "t0", 100, TerminalEvidence.PROGRAM_ENDED)
    quiescent, proof = _quiesce(app)
    assert quiescent is True
    assert world.programs[100].gone is False and world.programs[100].killed is False
    assert set(proof.programs) == {(101, "birth-101")}


@pytest.mark.parametrize("code", [errno.EPERM, errno.EIO])
def test_probe_error_is_not_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    app, world = running_member(tmp_path, monkeypatch, dies_when_killed=False)
    world.probe_error = OSError(code, "probe failed")
    quiescent, _proof = _quiesce(app)
    assert quiescent is False


def test_birth_identity_decides_whether_a_pid_is_the_same_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, world = running_member(tmp_path, monkeypatch)
    ended = source_proof.program_ended
    assert ended(101, "birth-101") is False
    assert ended(101, None) is False
    world.programs[101].birth = "birth-reused"
    assert ended(101, "birth-101") is True
    assert ended(101, None) is False
    world.programs[101].birth = ""
    assert ended(101, "birth-101") is False
    world.end(101)
    assert ended(101, "birth-101") is True
    assert ended(101, None) is True


def test_remembered_program_whose_pid_was_reused_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    world.run("tui", "t0", 100)
    world.rows.pop()
    world.programs[100].birth = "birth-reused"
    world.row("tui", "t0", 100, TerminalEvidence.PROGRAM_ENDED)
    (spec,) = app.desired_state.load().harnesses
    proof = TerminalProof(app, spec, {(100, "birth-100"): True})
    with proof.watching():
        _, quiescent = source_ops.quiesce(app, "w1", "claude", "op-1", proof)
    assert quiescent is True
    assert (100, "birth-reused") not in proof.programs
