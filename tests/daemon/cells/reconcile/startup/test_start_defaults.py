"""A member started from its cell runs with the same defaults as one that a user starts."""

from __future__ import annotations

import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.restore import _RestoreMixin
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.startup.test_startup_adopt import _World, _no_template_seed as _no_template_seed
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.inbox.authority.full_writer.support import authority as authority
from tests.support.actor_hosts import module_actor_host_registry


@pytest.fixture
def cell_start(tmp_path_factory, authority):
    """Start one interactive member only by declaring it in the cell; answer its world and its launch."""

    opened = []

    def start(harness):
        home = tmp_path_factory.mktemp("d").resolve()
        paths = {name: home / name for name in ("tool", "native", "sessions", "projection", "sdk", "own")}
        for path in paths.values():
            path.mkdir(mode=0o700)
        (paths["sdk"] / "package.json").write_text('{"name":"@earendil-works/pi-coding-agent"}')
        binary = paths["sdk"] / harness
        binary.touch()
        world = _World(home, barrier=CellReconcileStartBarrier(opened=False), row={
            "harness": harness, "headless": False, "session_ref": str(uuid4()), "command": (str(binary),), "model": None,
        })
        subprocess.run(["git", "init", "-q", world.spec.cwd], check=True)
        app, host = world.app, Supervisor()
        app.state_dir.chmod(0o700)
        app.mobe_home.mkdir(mode=0o700, exist_ok=True)
        app.epoch = "daemon-a"
        app.agents.require = app.agents.get
        app._harness_entry_member = lambda _agent: None
        app._agent_session_domains = SimpleNamespace(agent=SimpleNamespace(resolve_workspace_path=lambda _: paths["own"]))
        connector = MemberTerminalConnector(
            app, inbox=authority[0], supervisor_for=lambda _: host, drain_member_turns=lambda: None)
        app._member_terminal_connector = connector
        opened.append((connector, world))
        context = None if harness != "pi" else SimpleNamespace(harness="pi", roots=SimpleNamespace(
            workspace_root=paths["own"], native_root=paths["native"], projection_root=paths["projection"],
            session_root=paths["sessions"], agent_home=paths["tool"],
        ), environment=lambda: {"HOME": str(paths["tool"]), "PI_CODING_AGENT_DIR": str(paths["native"])})
        world.launcher.start = HarnessLauncher(
            interactive_connectors={harness: connector},
            worker_channel_factory=lambda spec: build_worker_channel(
                actor=world.worker.uri, session_ref=spec.session_ref, mobe_home=app.mobe_home, state_dir=app.state_dir,
                runtime_context=context),
            actor_host_fallback=module_actor_host_registry, python_delivery_gate=python_worker_delivery_gate,
            recorded_codex_versions=recorded_codex_versions).start
        world.declare_member()
        world.barrier.open()
        wait_until(lambda: world.member_phase(ReconcileMemberPhase.READY) or world.member_phase(ReconcileMemberPhase.FAILED))
        assert world.member_phase(ReconcileMemberPhase.READY), world.member().last_error
        assert len(host.launches) == 1 and not host.removed
        return world, host.launches[0][0]

    yield start
    for connector, world in opened:
        connector.close()
        world.close()


def test_a_pi_member_started_from_its_cell_has_its_folder_approved(cell_start):
    world, argv = cell_start("pi")
    assert world.spec.args == ()
    options = json.loads(argv[-1])
    assert argv[2] == "run-tui" and options["projectTrusted"] is True
    assert not any(event == "cell.reconcile.member.adopted_with_difference" for event, _ in world.logged)


def test_a_claude_member_started_from_its_cell_judges_itself_and_may_use_mobes_tools(cell_start):
    _, argv = cell_start("claude")
    assert argv[argv.index("--permission-mode") + 1] == "auto"
    rules = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())["permissions"]
    assert {f"mcp__mobe__{name}" for name in MOBE_MESSAGE_TOOLS} <= {*rules["allow"]}


def test_a_restored_pi_row_is_approved_only_for_the_folder_it_names(cell_start, tmp_path):
    world, _ = cell_start("pi")
    app = world.app
    holder = SimpleNamespace(_effective_harness_args=app._effective_harness_args)
    app._effective_harness_args.__self__._agent_session_domains = app._agent_session_domains
    chosen, link = tmp_path.resolve() / "chosen", tmp_path.resolve() / "link"
    chosen.mkdir()
    link.symlink_to(chosen)

    def restored(**changes):
        return _RestoreMixin._merge_stored_harness_args(holder, (replace(world.spec, **changes),))[0].args

    assert restored(cwd=str(chosen)) == ("--approve",)
    assert restored(cwd=str(chosen), args=("--approve",)) == ("--approve",)
    assert restored(cwd=str(link)) == ()
    assert restored(cwd=str(tmp_path / "gone")) == ()
    assert restored(cwd=str(chosen), headless=True) == ()
