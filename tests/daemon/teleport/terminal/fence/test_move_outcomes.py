# Decision record (file header; no inline comments by repository rule):
# - The real service, host adapter, proof, connector watch, fence and store run
#   over the machine model of ``support.World``; the peer is ``FakeLink``.
# - After each outcome the agent is either startable again or closed on purpose,
#   no watch stays open, and the restore marker was cleared only if the agent
#   was stopped.
"""One proof, one fence and one restore marker across a whole move."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mobe.core.app.lifecycle_manager import LifecycleKind, LifecycleOperation
from mobe.core.app.terminals.move_fence import AgentMoving
from mobe.core.engine.teleport import TeleportError
from mobe.core.engine.teleport.source import TeleportRunError
from mobe.core.runtime.ports.interface import AgentRuntimeContext, binding_directory
from mobe.kernel import HarnessLaunchSpec, write_private_file_atomic

from ...source.fakes import TARGET_NODE
from ..support import held_by_connector, running_member
from ..test_source_refusal import START, _asked, _bind, _no_terminal, _refused, _service

STOP, CREATE, REMOVE = (
    LifecycleKind.DEACTIVATE,
    LifecycleKind.CREATE,
    LifecycleKind.REMOVE,
)


def _start(app: Any, operation_id: str = "op-user") -> None:
    spec = HarnessLaunchSpec("claude", "w1", False, session_ref="sess-1")
    app._run_lifecycle_operation(
        LifecycleOperation.create(operation_id, app._lifecycle_spec(spec))
    )


def _assert_closed(app: Any) -> None:
    with pytest.raises(AgentMoving, match="being moved to another machine"):
        _start(app)
    spec = HarnessLaunchSpec("claude", "w1", False)
    with pytest.raises(AgentMoving), app._teleport_fence().starting(app, spec):
        pass


def _assert_open(app: Any) -> None:
    assert app._teleport_fence()._moves == {}
    assert app._member_terminal_connector._watches == []


def test_nobody_starts_the_agent_from_the_stop_to_the_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch, member="editor")
    (recorded,) = app.desired_state.load().harnesses
    service, link = _service(app, monkeypatch)
    tried = []

    def attempt(_request: Any = None) -> None:
        _assert_closed(app)
        tried.append(list(app.kinds))

    app.before_stop = attempt
    export, receive = service._host.export_stream, link.receive
    monkeypatch.setattr(
        service._host, "export_stream", lambda *a, **k: (attempt(), export(*a, **k))[1]
    )
    monkeypatch.setattr(link, "receive", lambda *a: (attempt(), receive(*a))[1])
    assert service.run("w1", to=TARGET_NODE)["ok"] is True
    assert tried == [[STOP], [STOP], [STOP]]
    assert app.kinds == [STOP, REMOVE]
    assert app.removed == [recorded] and recorded.member == "editor"
    assert app.marker_cleared == ["w1"]
    _assert_open(app)


def test_a_start_under_way_refuses_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    service, _link = _service(app, monkeypatch)
    spec = HarnessLaunchSpec("claude", "w1", False)
    with app._teleport_fence().starting(app, spec):
        error = _refused(service)
    assert "is being started right now" in error.message
    assert app.kinds == [] and app.marker_cleared == []
    _assert_open(app)
    assert service.run("w1", to=TARGET_NODE)["ok"] is True


def test_a_dry_run_ends_its_watch_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    service, link = _service(app, monkeypatch)
    watched = []
    link.gate = lambda _request: watched.append(
        len(app._member_terminal_connector._watches)
    )
    assert service.run("w1", to=TARGET_NODE, dry_run=True)["ok"] is True
    assert watched == [1]
    assert app.kinds == [] and app.marker_cleared == []
    _assert_open(app)


@pytest.mark.parametrize("ended", [False, True])
def test_a_program_replaced_during_prepare_must_be_proven_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    app, world = running_member(tmp_path, monkeypatch, dies_when_killed=False)
    service, link = _service(app, monkeypatch)

    def replaced(_request: Any) -> None:
        for process in tuple(app._member_terminal_connector._processes):
            process.stop()
        world.core = "core-2"
        held_by_connector(app, world, world.run("tui", "t2", 105))
        if ended:
            world.end(101)

    link.gate = replaced
    if ended:
        assert service.run("w1", to=TARGET_NODE)["ok"] is True
        return
    error = _refused(service)
    assert error.code == "TELEPORT_SOURCE_NOT_QUIESCED"
    assert "process 101" in error.message
    assert app.kinds == [] and world.programs[105].killed is False
    _assert_open(app)


@pytest.mark.parametrize("answer", ["unresolved", "refused"])
def test_a_stopped_agent_that_stays_here_is_kept_stopped_without_a_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    app, _world = running_member(
        tmp_path, monkeypatch, dies_when_killed=answer == "unresolved"
    )
    failures = (
        {"receive": TeleportError("TELEPORT_UNRESOLVED", "no reply")}
        if answer == "unresolved"
        else {}
    )
    service, _link = _service(app, monkeypatch, **failures)
    error = _refused(service)
    (row,) = app.desired_state.load().harnesses
    assert (row.status, row.session_ref, row.headless) == ("stopped", "sess-1", False)
    assert app.kinds == [STOP] and app.marker_cleared == ["w1"]
    _assert_open(app)
    if answer == "unresolved":
        assert error.code == "TELEPORT_UNRESOLVED"
        check = error.data["manualCheck"]
        assert check.startswith(f"Look at node {TARGET_NODE!r} first")
        assert "do not start it here" in check and START in check
    _start(app)
    assert app.kinds == [STOP, CREATE]


def test_a_launch_that_had_failed_is_not_said_to_be_unproven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    (row,) = app.desired_state.load().harnesses
    app.desired_state.upsert_harness(replace(row, status="failed"))
    service, _link = _service(
        app, monkeypatch, receive=TeleportError("TELEPORT_TARGET_REJECTED", "refused")
    )
    message = _refused(service).message
    assert "it was already failed before the move" in message and START in message
    assert "proven ended" not in message
    assert app.kinds == [STOP]
    _assert_open(app)


def test_a_move_refused_with_the_agent_untouched_leaves_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, held=False)
    service, link = _service(app, monkeypatch)
    link.gate = lambda _request: _no_terminal(world)
    _refused(service)
    assert app.kinds == [] and app.marker_cleared == []
    _assert_open(app)


def test_a_copy_that_could_not_be_removed_stays_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.remove_error = RuntimeError("home was not deleted")
    service, _link = _service(app, monkeypatch)
    error = _refused(service)
    assert error.code == "TELEPORT_SOURCE_CLEANUP_FAILED"
    with pytest.raises(AgentMoving, match="look at the other machine first"):
        _start(app)
    app.record = SimpleNamespace(**{**vars(app.record), "entity_token": "tok-2"})
    _start(app)
    assert app.kinds == [STOP, REMOVE, CREATE]


def _save_pi_conversation(app: Any, bound: bool) -> None:
    (spec,) = app.desired_state.load().harnesses
    home = Path(app._agent_registry.home_receipt("w1").path)
    root = (
        binding_directory(spec, home) / "sessions"
        if bound
        else AgentRuntimeContext.session_root_for(home, "pi")
    )
    header = {"type": "session", "id": "sess-1", "cwd": "/w"}
    write_private_file_atomic(
        root / "2026-12-24_sess-1.jsonl", json.dumps(header).encode() + b"\n"
    )


@pytest.mark.parametrize("bound", [False, True])
def test_pi_without_a_saved_conversation_is_refused_before_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: bool
) -> None:
    app, _world = running_member(tmp_path, monkeypatch, harness="pi")
    if bound:
        _bind(app)
    service, link = _service(app, monkeypatch)
    error = _refused(service)
    assert error.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert "say something to it first" in error.message
    assert "start a new agent on the other machine" in error.message
    assert app.kinds == [] and _asked(link) == []
    _assert_open(app)
    _save_pi_conversation(app, bound)
    assert service.run("w1", to=TARGET_NODE, dry_run=True)["ok"] is True


def test_an_agent_without_a_launch_is_told_how_to_start_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.desired_state.remove_harness("claude", "w1")
    service, _link = _service(app, monkeypatch)
    with pytest.raises(TeleportRunError) as caught:
        service.run("w1", to=TARGET_NODE)
    assert "`mobe agent start <harness> --name w1`" in caught.value.message
    assert "headless" not in caught.value.message
