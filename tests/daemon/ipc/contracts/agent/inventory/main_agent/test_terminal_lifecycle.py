"""The main Agent runs in a background terminal like every other Agent.

The request, the lifecycle and the terminal connector are the real ones; only the
terminal host is a stand-in.  No start names a run mode: a terminal is the only
way.  Any headless launch is refused by the stand-in, so a start that still falls
back to it fails here instead of opening a program.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from mobe.core.app.actor_custody import standalone_actor_host_registry
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.terminals import members
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports import TerminalEvidence
from tests.daemon.harnesses.actors.authority.support import _wait_for
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor

from ..enumeration import _application

Boot = Callable[[], AbstractContextManager[Any]]


@pytest.fixture
def host() -> Supervisor:
    return Supervisor()


@pytest.fixture
def boot(host, managed_lifecycle, monkeypatch) -> Iterator[Boot]:
    """Open the daemon on one home; opening it again is a restart."""

    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *args, **options: (
        "/fake/bin/claude" if name == "claude" else which(name, *args, **options)))
    monkeypatch.setattr(members, "member_supervisor", lambda _app: host)
    with TemporaryDirectory(prefix="mobe-main-") as directory:

        @contextmanager
        def opened() -> Iterator[Any]:
            app = _application(Path(directory))
            app._bound_inbox_uid = lambda: "u-test"
            connector = MemberTerminalConnector(
                app, inbox=SimpleNamespace(has_pending_work=lambda _: False), drain_member_turns=lambda: None,
                supervisor_for=members.member_supervisor)
            app._member_terminal_connector = connector
            launcher = HarnessLauncher(
                interactive_connectors={"claude": connector},
                worker_channel_factory=lambda spec: build_worker_channel(
                    actor=app.agents.require(spec.name).uri, session_ref=spec.session_ref or str(uuid4()),
                    mobe_home=app.mobe_home, state_dir=app.state_dir),
                actor_host_fallback=standalone_actor_host_registry,
                python_delivery_gate=python_worker_delivery_gate,
                recorded_codex_versions=recorded_codex_versions,
            )

            def start(spec):
                if spec.headless:
                    raise RuntimeError("the main Agent was started without a terminal")
                return launcher.start(spec)

            try:
                with managed_lifecycle(app, start, automatic_restore_allowed=connector.automatic_restore_allowed):
                    yield app
            finally:
                connector.close()
                app._close_home_lease()

        yield opened


def _started(app, host) -> SimpleNamespace:
    main = app._ensure_main_agent()
    result = app.handle("agent.start", {"name": main.actor, "harness": "claude"})
    assert result["running"] is True
    (row,) = app.desired_state.load().harnesses
    (terminal,) = host.rows
    return SimpleNamespace(agent=main, row=row, terminal=terminal, result=result)


def _running(app) -> bool:
    return any(row.get("running") for row in app._harnesses.status())


def test_creating_the_main_agent_opens_no_terminal(boot: Boot, host) -> None:
    with boot() as app:
        main = app._ensure_main_agent()

        assert main.is_main and main.preferred_harness is None
        assert app.desired_state.load().harnesses == ()
        assert host.launches == []


def test_a_start_without_a_run_mode_opens_one_terminal(boot: Boot, host) -> None:
    with boot() as app:
        main = _started(app, host)

        assert len(host.launches) == 1
        assert main.row.headless is False and main.row.status == "running"
        assert main.terminal.key.agent_id == main.agent.agent_id
        assert main.result["sessionRef"] == main.row.session_ref


def test_a_stop_ends_the_terminal(boot: Boot, host) -> None:
    with boot() as app:
        main = _started(app, host)

        assert app.handle("agent.stop", {"name": main.agent.actor})["ok"] is True

        assert host.rows == () and host.removed == [main.terminal]
        assert app.desired_state.load().harnesses == ()


def test_a_reset_ends_the_terminal_and_waits_for_a_new_choice(boot: Boot, host) -> None:
    with boot() as app:
        main = _started(app, host)
        actor = main.agent.actor
        preview = app.handle("agent.reset.preview", {"name": actor}, _trusted_message_origin="ipc")
        assert preview["running"] is True

        app.handle("agent.reset", {"operationId": preview["operationId"]}, _trusted_message_origin="ipc")

        assert host.rows == () and app.desired_state.load().harnesses == ()
        after = app.agents.require(actor)
        assert after.is_main and after.agent_id == main.agent.agent_id and after.preferred_harness is None
        assert len(host.launches) == 1
        assert _started(app, host).terminal.key.agent_id == main.agent.agent_id
        assert len(host.launches) == 2


def test_a_restart_keeps_the_live_terminal(boot: Boot, host) -> None:
    with boot() as app:
        main = _started(app, host)
    assert host.rows == (main.terminal,)

    with boot() as app:
        assert app._ensure_main_agent().agent_id == main.agent.agent_id
        app._restore_harnesses()
        _wait_for(lambda: _running(app))

        assert host.rows == (main.terminal,) and len(host.launches) == 1
        assert app.desired_state.load().harnesses == (main.row,)
        assert app.handle("agent.stop", {"name": main.agent.actor})["ok"] is True
        assert host.rows == ()


def test_a_program_that_ended_while_the_daemon_was_down_stays_stopped(boot: Boot, host) -> None:
    with boot() as app:
        main = _started(app, host)
    host.rows = (replace(main.terminal, evidence=TerminalEvidence.PROGRAM_ENDED),)

    with boot() as app:
        app._restore_harnesses()

        assert app.desired_state.load().harnesses == (replace(main.row, status="stopped"),)
        assert host.rows == () and len(host.launches) == 1
        assert not _running(app)
