"""A member started from its cell runs with the same defaults as one that a user starts.

The launch row is written with ``upsert_harness``, as in the product, because that also records the lifecycle
resource. A terminal start refuses a row without one, and a plain ``save`` of the document records none.
"""

from __future__ import annotations

import json
import subprocess
import tomllib
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from mobe.core.app.application.restore import _RestoreMixin
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.runtime.agent.home.environment import ChildEnvironmentLaunch, build_complete_child_environment
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.core.runtime.ports.interface import MOBE_MESSAGE_TOOLS
from mobe.kernel import secure_private_directory
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.startup.test_startup_adopt import _World, _no_template_seed as _no_template_seed
from tests.daemon.harnesses.interactive.claude_connector.test_production import Supervisor
from tests.daemon.inbox.authority.full_writer.support import authority as authority


@pytest.fixture
def cell_start(tmp_path_factory, authority, monkeypatch):
    """Start one interactive member only by declaring it in the cell; answer its world and its launch."""

    opened = []

    def start(harness):
        home = tmp_path_factory.mktemp("d").resolve()
        paths = {name: home / name for name in ("tool", "native", "sessions", "projection", "programs", "own")}
        for path in paths.values():
            path.mkdir(mode=0o700)
        monkeypatch.setenv("HOME", str(paths["tool"]))
        monkeypatch.setenv("USERPROFILE", str(paths["tool"]))
        for variable in ("CLAUDE_CONFIG_DIR", "PI_CODING_AGENT_DIR", "CODEX_HOME"):
            monkeypatch.delenv(variable, raising=False)
        agent_home = secure_private_directory(paths["tool"], create=True)
        binary = paths["programs"] / harness
        binary.touch(mode=0o700)
        for folder in ("secrets", "secrets/native", "secrets/native/agy"):
            (paths["tool"] / folder).mkdir(mode=0o700)
        world = _World(home, barrier=CellReconcileStartBarrier(opened=False), row={
            "harness": harness, "headless": False, "session_ref": str(uuid4()), "command": (str(binary),), "model": None,
        })
        subprocess.run(["git", "init", "-q", world.spec.cwd], check=True)
        app, host = world.app, Supervisor()
        app.desired_state.upsert_harness(world.spec)
        app.state_dir.chmod(0o700)
        app.mobe_home.mkdir(mode=0o700, exist_ok=True)
        app.epoch = "daemon-a"
        app.agents.require = app.agents.get
        app._harness_entry_member = lambda _agent: None
        app._agent_runtime_launch_custody = lambda _context: nullcontext()
        app._member_terminal_supervisor = world.host = host
        app._agent_session_domains = SimpleNamespace(agent=SimpleNamespace(resolve_workspace_path=lambda _: paths["own"]))
        app._agent_registry = SimpleNamespace(home_receipt=lambda _name: SimpleNamespace(path=agent_home))
        connector = MemberTerminalConnector(
            app, inbox=authority[0], supervisor_for=lambda _: host, drain_member_turns=lambda: None)
        app._member_terminal_connector = connector
        opened.append((connector, world))
        context = None if harness not in ("pi", "codex") else SimpleNamespace(harness=harness, roots=SimpleNamespace(
            workspace_root=paths["own"], native_root=paths["native"], projection_root=paths["projection"],
            session_root=paths["sessions"], agent_home=paths["tool"], tool_home=paths["tool"],
        ), environment=lambda: {"HOME": str(paths["tool"]), "PI_CODING_AGENT_DIR": str(paths["native"])})

        def complete(spec, worker):
            homes = {"HOME": str(paths["tool"]), "CODEX_HOME": str(paths["native"])} if harness == "codex" else {}
            execution = app.model_provider.prepare_model(spec.model) if spec.model_binding else None
            return ChildEnvironmentLaunch(environment=build_complete_child_environment(
                base={"PATH": "/usr/bin:/bin", **homes},
                generated={**worker.identity_environment(), "MOBE_AGENT_DIR": str(paths["tool"])},
            ), actor=worker.actor, model_execution=execution)

        world.launcher.start = HarnessLauncher(
            child_environment_factory=complete,
            interactive_connectors={harness: connector},
            worker_channel_factory=lambda spec: build_worker_channel(
                actor=world.worker.uri, session_ref=spec.session_ref, mobe_home=app.mobe_home, state_dir=app.state_dir,
                runtime_context=context),
            python_delivery_gate=python_worker_delivery_gate).start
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


def test_a_pi_member_started_from_its_cell_has_its_folder_not_approved(cell_start):
    world, argv = cell_start("pi")
    assert world.spec.args == ()
    assert argv[0] == world.spec.command[0] and "--no-approve" in argv and "--approve" not in argv
    assert not any(event == "cell.reconcile.member.adopted_with_difference" for event, _ in world.logged)


def test_a_claude_member_started_from_its_cell_judges_itself_and_may_use_mobes_tools(cell_start):
    _, argv = cell_start("claude")
    assert argv[argv.index("--permission-mode") + 1] == "auto"
    rules = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())["permissions"]
    assert {f"mcp__mobe__{name}" for name in MOBE_MESSAGE_TOOLS} <= {*rules["allow"]}


def test_a_codex_member_started_from_its_cell_reviews_itself_and_may_use_mobes_tools(cell_start):
    _, argv = cell_start("codex")
    given = tomllib.loads("\n".join(argv[index + 1] for index, value in enumerate(argv) if value == "-c"))
    assert argv[argv.index("--ask-for-approval") + 1] == "on-request"
    assert argv[argv.index("--sandbox") + 1] == "workspace-write" and given["approvals_reviewer"] == "auto_review"
    assert given["mcp_servers"]["mobe"]["tools"] == {name: {"approval_mode": "approve"} for name in MOBE_MESSAGE_TOOLS}


def test_an_agy_member_started_from_its_cell_decides_itself_and_may_use_mobes_tools(cell_start):
    world, argv = cell_start("agy")
    home = Path(world.host.launches[0][1]["env"]["HOME"])
    rules = json.loads((home / ".gemini" / "antigravity-cli" / "settings.json").read_text())["permissions"]
    assert argv[argv.index("--mode") + 1] == "auto"
    assert rules == {"allow": [f"mcp(mobe/{name})" for name in MOBE_MESSAGE_TOOLS]}


@pytest.mark.parametrize("harness", ["claude", "pi", "codex", "agy"])
def test_changed_settings_wait_while_hc_has_reported_nothing(cell_start, harness):
    world, _ = cell_start(harness)
    if harness == "agy":
        world.declare_member({"model": "another"})
    else:
        world.save_model("another")
    wait_until(lambda: bool(world.host.removed) or world.member().waiting_for_restart_turn)
    assert not world.host.removed and world.member().waiting_for_restart_turn


def test_a_restored_pi_row_keeps_its_approval_and_gets_none_by_itself(cell_start, tmp_path):
    world, _ = cell_start("pi")
    app = world.app
    holder = SimpleNamespace(_effective_harness_args=app._effective_harness_args)
    app._effective_harness_args.__self__._agent_session_domains = app._agent_session_domains
    chosen, link = tmp_path.resolve() / "chosen", tmp_path.resolve() / "link"
    chosen.mkdir()
    link.symlink_to(chosen)

    def restored(**changes):
        return _RestoreMixin._merge_stored_harness_args(holder, (replace(world.spec, **changes),))[0].args

    assert restored(cwd=str(chosen)) == ("--no-approve",)
    assert restored(cwd=str(chosen), args=("--approve",)) == ("--approve",)
    assert restored(cwd=str(chosen), args=("--no-approve",)) == ("--no-approve",)
    assert restored(cwd=str(link)) == ("--no-approve",)
    assert restored(cwd=str(tmp_path / "gone")) == ("--no-approve",)
    assert restored(cwd=str(app._agent_session_domains.agent.resolve_workspace_path(""))) == ("--approve",)
