# Decision record (file header; no inline comments by repository rule):
# - These cases run the real service, host adapter, connector watch and
#   desired-state store; the machine model is ``support.World`` and the peer is
#   the source tests' ``FakeLink``.
# - After every refusal two things are asserted: how many programs of the agent
#   were started, and what launch row is left.
"""What a refused terminal teleport leaves on the source, and what it says."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from mobe.core.app.lifecycle_manager import LifecycleKind
from mobe.core.engine.teleport import TeleportError
from mobe.core.engine.teleport.source import (
    AgentTeleportService,
    ExportedStream,
    TeleportRunError,
)
from mobe.core.engine.teleport.wiring import source as source_wiring
from mobe.core.runtime.ports.interface import binding_directory
from mobe.kernel import write_private_file_atomic

from ..source.fakes import (
    MANIFEST_DIGEST,
    STREAM_SHA256,
    STREAM_TOTAL,
    TARGET_NODE,
    FakeLink,
)
from .support import World, held_by_connector, running_member

START = "`mobe agent start claude --name w1`"
NEWER = "6f1c9b3e-52a4-4d0e-9d5c-0b7f6d2a8e11"


def _service(
    app: Any, monkeypatch: pytest.MonkeyPatch, **failures: BaseException
) -> tuple[AgentTeleportService, FakeLink]:
    host = source_wiring.AppSourceHost(app)
    monkeypatch.setattr(host, "_adapter_bindings", lambda _record: ())

    def export(agent: Any, *, workdir: Path) -> ExportedStream:
        path = workdir / "bundle.tar"
        path.write_bytes(b"\0" * STREAM_TOTAL)
        return ExportedStream(
            path, STREAM_TOTAL, STREAM_SHA256, MANIFEST_DIGEST, agent.session_ref
        )

    monkeypatch.setattr(host, "export_stream", export)
    link = FakeLink(events=[], failures=failures)
    workdir_root = Path(app.state_dir) / "teleport-work"
    workdir_root.mkdir()
    service = AgentTeleportService(
        host,
        source_wiring.AppSourceRoutines(app),
        link,
        workdir_root=workdir_root,
        new_operation_id=lambda: "op-1",
    )
    return service, link


def _refused(service: AgentTeleportService) -> TeleportRunError:
    with pytest.raises(TeleportRunError) as caught:
        service.run("w1", to=TARGET_NODE)
    return caught.value


def _asked(link: FakeLink) -> list[str]:
    return [event[0] for event in link.events]


def test_program_still_running_keeps_the_row_and_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, dies_when_killed=False)
    service, link = _service(app, monkeypatch)
    error = _refused(service)
    assert error.code == "TELEPORT_SOURCE_NOT_QUIESCED"
    assert "process 101" in error.message and START in error.message
    assert app.kinds == [LifecycleKind.DEACTIVATE]
    (row,) = app.desired_state.load().harnesses
    assert (row.status, row.session_ref, row.headless) == ("stopped", "sess-1", False)
    assert _asked(link) == ["prepare", "abort"]

    world.core = "core-2"
    held_by_connector(app, world, world.run("tui", "t2", 105))
    again = _refused(service)
    assert "process 101" in again.message
    assert app.kinds == [LifecycleKind.DEACTIVATE]
    assert _asked(link) == ["prepare", "abort"]


def test_refusal_after_the_proof_starts_the_agent_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    service, _link = _service(
        app, monkeypatch, receive=TeleportError("TELEPORT_TARGET_REJECTED", "refused")
    )
    error = _refused(service)
    assert (error.code, error.message) == ("TELEPORT_TARGET_REJECTED", "refused")
    assert app.kinds == [LifecycleKind.DEACTIVATE, LifecycleKind.CREATE]
    (row,) = app.desired_state.load().harnesses
    assert (row.status, row.session_ref) == ("running", "sess-1")


def test_failed_start_after_a_refusal_keeps_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    app.create_error = RuntimeError("hc did not start")
    service, _link = _service(
        app, monkeypatch, receive=TeleportError("TELEPORT_TARGET_REJECTED", "refused")
    )
    error = _refused(service)
    assert "could not be restarted" in error.message and START in error.message
    (row,) = app.desired_state.load().harnesses
    assert (row.status, row.session_ref) == ("stopped", "sess-1")


def test_rejected_stop_leaves_the_running_agent_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    before = app.desired_state.load().harnesses

    def rejected() -> None:
        raise RuntimeError("owned by an incomplete lifecycle effect")

    app.before_stop = rejected
    service, _link = _service(app, monkeypatch)
    error = _refused(service)
    assert error.message == "could not stop agent 'w1': operation failed"
    assert app.kinds == [LifecycleKind.DEACTIVATE]
    assert app.desired_state.load().harnesses == before
    assert world.programs[101].killed is False


def _no_terminal(world: World) -> None:
    world.end(101)
    world.rows = []
    world.core = None


@pytest.mark.parametrize("status", ["running", "stopped"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_agent_without_a_terminal_is_told_to_start_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, dry_run: bool
) -> None:
    app, _world = running_member(
        tmp_path, monkeypatch, held=False, configure=_no_terminal
    )
    if status == "stopped":
        app.desired_state.mark_harness_stopped("claude", "w1")
    before = app.desired_state.load().harnesses
    assert before[0].status == status
    service, link = _service(app, monkeypatch)
    with pytest.raises(TeleportRunError) as caught:
        service.run("w1", to=TARGET_NODE, dry_run=dry_run)
    assert caught.value.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert f"start the agent first with {START}" in caught.value.message
    assert app.kinds == [] and _asked(link) == []
    assert app.desired_state.load().harnesses == before


def test_terminal_that_ends_after_the_prepare_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch, held=False)
    before = app.desired_state.load().harnesses
    service, link = _service(app, monkeypatch)
    link.gate = lambda _request: _no_terminal(world)
    error = _refused(service)
    assert error.code == "TELEPORT_SOURCE_NOT_QUIESCED"
    assert f"start the agent first with {START}" in error.message
    assert app.kinds == [] and _asked(link) == ["prepare", "abort"]
    assert app.desired_state.load().harnesses == before


def _start_new_conversation(app: Any) -> None:
    (spec,) = app.desired_state.load().harnesses
    home = Path(app._agent_registry.home_receipt("w1").path)
    path = binding_directory(spec, home) / "claude/projects/-w" / f"{NEWER}.jsonl"
    write_private_file_atomic(path, b"{}\n")


def _bind(app: Any) -> None:
    (spec,) = app.desired_state.load().harnesses
    app.desired_state.remove_harness(spec.harness, spec.name)
    app.desired_state.upsert_harness(
        replace(
            spec,
            model="group/work",
            model_binding={"bindingRef": "source", "bindingRevision": 1},
        )
    )


def test_newer_conversation_is_refused_before_anything_is_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, world = running_member(tmp_path, monkeypatch)
    _bind(app)
    _start_new_conversation(app)
    service, link = _service(app, monkeypatch)
    error = _refused(service)
    assert error.code == "TELEPORT_RUNTIME_UNSUPPORTED"
    assert NEWER in error.message
    assert app.kinds == [] and _asked(link) == []
    assert world.programs[101].killed is False


def test_conversation_begun_after_the_preflight_is_refused_at_the_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _world = running_member(tmp_path, monkeypatch)
    _bind(app)
    export = source_wiring.AppSourceHost.export_stream
    service, link = _service(app, monkeypatch)
    monkeypatch.setattr(
        service._host, "export_stream", partial(export, service._host)
    )
    link.gate = lambda _request: _start_new_conversation(app)
    error = _refused(service)
    assert error.code == "TELEPORT_SOURCE_NOT_QUIESCED"
    assert error.message.startswith("could not export agent 'w1': ")
    assert NEWER in error.message
    assert app.kinds == [LifecycleKind.DEACTIVATE, LifecycleKind.CREATE]
    assert _asked(link) == ["prepare", "abort"]
