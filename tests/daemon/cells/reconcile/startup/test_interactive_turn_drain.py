"""Drive a real private member relay during a configuration-driven restart."""

import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from mobe.core.app.composition.cells.reconcile import CellReconcileStartBarrier
from mobe.core.app.hooks.service import DaemonHookService
from mobe.core.app.terminals.connector import ClaudeMemberConnector
from mobe.core.domain.cells.reconcile import ReconcileMemberPhase
from mobe.core.edge.api.mcp.unix import UnixDaemonConnection
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from mobe.kernel import HookBus
from tests.daemon.cells.actor.actor_support import wait_until
from tests.daemon.cells.reconcile.startup.test_startup_adopt import (
    _World,
    _no_template_seed as _no_template_seed,
)
from tests.daemon.harnesses.interactive.claude_connector.test_production import (
    Supervisor,
)
from tests.daemon.harnesses.interactive.member_channel.test_reports import (
    CAPS,
    END,
    HANDSHAKE,
    HELLO,
    REFRESH,
    START,
)
from tests.daemon.inbox.authority.full_writer.support import authority as authority


class _TerminalHost(Supervisor):
    def ensure_running_and_run_terminal(self, argv, **kwargs):
        terminal = super().ensure_running_and_run_terminal(argv, **kwargs)
        self.rows = (*self.rows[:-1], replace(self.rows[-1], process_pid=os.getppid()))
        return terminal


def test_config_drift_waits_for_last_reported_turn_before_restarting(
    tmp_path_factory, authority
):
    home = tmp_path_factory.mktemp("d")
    world = _World(
        home,
        barrier=CellReconcileStartBarrier(opened=False),
        row={"headless": False, "session_ref": str(uuid4())},
    )
    app = world.app
    app.state_dir.chmod(0o700)
    app.mobe_home.mkdir(mode=0o700, exist_ok=True)
    app.mobe_home.chmod(0o700)
    app.epoch = "daemon-a"
    app.agents.require = app.agents.get
    app._agent_session_domains = SimpleNamespace(
        agent=SimpleNamespace(resolve_workspace_path=lambda _: home)
    )
    host = _TerminalHost()
    app._member_terminal_supervisor = host
    bus = HookBus(actor_host=world.actor_hosts.host_for("hooks"))
    hooks = DaemonHookService(
        bus=bus,
        config_path_for_agent=lambda _: home / "hooks.json",
        consumers={},
        handler_notifier=lambda *_args, **_kw: None,
        member_turn_inbox=authority[0],
    )
    connector = ClaudeMemberConnector(
        app,
        inbox=authority[0],
        supervisor_for=lambda _: host,
        observe=hooks.observe_carrier_turn,
        drain_member_turns=hooks.drain_member_turns,
    )
    launcher = HarnessLauncher(
        interactive_connectors={"claude": connector},
        worker_channel_factory=lambda spec: build_worker_channel(
            actor=world.worker.uri,
            session_ref=spec.session_ref,
            mobe_home=app.mobe_home,
            state_dir=app.state_dir,
        ),
    )
    app.desired_state.upsert_harness(world.spec)
    world.launcher.start = launcher.start
    try:
        world.harnesses.start(world.spec)
        assert world.harnesses.wait_ready("claude", "worker", 5.0), world.logged
        world.declare_member()
        world.barrier.open()
        wait_until(
            lambda: (
                world.member_phase(ReconcileMemberPhase.READY)
                or world.member_phase(ReconcileMemberPhase.FAILED)
            )
        )
        assert world.member_phase(ReconcileMemberPhase.READY), world.member().last_error
        argv, _ = host.launches[0]
        config = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_bytes())[
            "mcpServers"
        ]["mobe"]
        args = config["args"]
        client = UnixDaemonConnection(Path(args[args.index("--member-relay") + 1]))
        identity = {
            "actor": world.worker.uri,
            "member": args[args.index("--member") + 1],
            "sessionRef": world.spec.session_ref,
            "producerEpoch": "reporter",
            "reportToken": config["env"]["MOBE_MEMBER_REPORT_TOKEN"],
        }

        def report(method, **fields):
            return client._request_sync(method, {**identity, **fields}, None)

        epoch = {"daemonEpoch": report(HELLO, **HANDSHAKE)["daemonEpoch"]}
        assert report(
            REFRESH, **epoch, schemaVersion=1, seq=1, openRuns=[], capabilities=CAPS
        )["applied"]
        for run in ("one", "two"):
            assert report(START, **epoch, reportId=run)["ok"]
        (process,) = connector._processes
        assert process.read_run_facts().open_count == 2
        world.declare_member({"model": "opus"})
        revision = world.runtime.lookup(world.worker.cell_id).revision
        wait_until(
            lambda: (
                world.coordinator.snapshot(world.worker.cell_id).effective_revision
                == revision
            )
        )
        wait_until(
            lambda: bool(host.removed) or world.member().waiting_for_restart_turn
        )
        assert not host.removed, (
            "configuration drift stopped the live launch with two acknowledged open reports"
        )
        assert world.member().waiting_for_restart_turn
        report(END, **epoch, reportIds=["one"])
        assert world.member().waiting_for_restart_turn and not host.removed
        report(END, **epoch, reportIds=["two"])
        wait_until(
            lambda: (
                len(host.launches) == 2
                and world.member_phase(ReconcileMemberPhase.READY)
            )
        )
        assert len(host.removed) == 1 and world.persisted_row().model == "opus"
        assert world.persisted_row().session_ref == world.spec.session_ref
    finally:
        connector.close()
        bus.close()
        world.close()
