"""``agent.start`` for a row saved as "stopped" whose program is still alive in its terminal (#2951).

This is the way back to a program that nobody looks after: the start should take over the
program in the terminal and open no second one.  Launcher and connector are the production
ones; the terminal host and the program are the stand-ins of the stop case.  No first start
is made: the files a launch leaves behind are written here, and so is the transcript that a
start with a saved session asks for.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import MemberTerminalKey
from mobe.core.runtime.ports.harness.session_files import claude_project_dir_name
from mobe.kernel import (
    DaemonRequestError, HarnessLaunchSpec, hc_core_socket_path, secure_private_directory, write_private_file_atomic,
)

from .test_stop_looks_at_terminal import _Host
from .test_stop_looks_at_terminal import host as host


@pytest.fixture
def connected(app, host, pinned_binary, lifecycle_host, tmp_path, monkeypatch) -> Iterator[None]:
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    secure_private_directory(hc_core_socket_path(app.mobe_home).parent, create=True)
    connector = MemberTerminalConnector(
        app, inbox=None, drain_member_turns=lambda: None, supervisor_for=lambda _: host)

    def channel(spec: HarnessLaunchSpec) -> Any:
        return build_worker_channel(
            actor=app.agents.require(spec.name).uri, session_ref=spec.session_ref or str(uuid4()),
            mobe_home=app.mobe_home, state_dir=app.state_dir)

    launcher = HarnessLauncher(
        interactive_connectors={"claude": connector}, worker_channel_factory=channel,
        actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions)
    lifecycle_host(launcher.start, automatic_restore_allowed=connector.automatic_restore_allowed)
    yield
    connector.close()


def _left_running(app: Any, host: _Host, cwd: Any, session: str) -> Any:
    """A launch as an earlier daemon leaves it: the terminal, its folder, the transcript and the saved row."""

    agent = app.agents.create("writer")
    program = host.open(MemberTerminalKey(agent.agent_id, "editor", "tui"))
    folder = app.state_dir / f"claude-member-{host.rows[0].launch_id}"
    write_private_file_atomic(folder / "session-ref", session.encode())
    write_private_file_atomic(folder / "member-report.sha256", bytes(32))
    transcript = cwd / "user-home" / ".claude" / "projects" / claude_project_dir_name(str(cwd)) / f"{session}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n")
    app.desired_state.upsert_harness(HarnessLaunchSpec(
        "claude", agent.actor, False, member="editor", cwd=str(cwd), session_ref=session, status="stopped"))
    return program


def test_a_start_takes_over_the_program_of_a_row_saved_as_stopped(app, host, connected, tmp_path) -> None:
    session = str(uuid4())
    program = _left_running(app, host, tmp_path, session)

    try:
        answer, refused = app.handle("agent.start", {"name": "writer", "member": "editor"}), None
    except DaemonRequestError as error:
        answer, refused = None, (error.code, str(error), repr(error.__cause__))

    seen = SimpleNamespace(
        refused=refused, answer=answer, alive=program.poll() is None, opened=len(host.launches),
        terminals=[row.process_pid == program.pid for row in host.rows],
        rows=[(row.member, row.status, row.session_ref == session) for row in app.desired_state.load().harnesses])
    print("MEASURED", seen)
    assert refused is None and answer["running"], seen
    assert seen.alive and not seen.opened and seen.terminals == [True], seen
    assert seen.rows == [("editor", "running", True)], seen
