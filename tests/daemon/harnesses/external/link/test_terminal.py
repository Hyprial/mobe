"""The hc process and the authenticated host have distinct availability."""

from dataclasses import replace
import os
from types import SimpleNamespace
from threading import Event

import pytest

from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.core.runtime.ports import ObservedTerminal, TerminalEvidence, WorkerChannel
from mobe.kernel import DaemonRequestError, connect_local_ipc, hc_core_root

from .test_wire import Host, directory, wait_for
from tests.daemon.application.actors.communications.test_restore import machine as machine


class Core:
    def __init__(self):
        self.rows = ()
        self.launches = []
        self.stops = []
        self.seen = []
        self.status = None

    def member_snapshot(self, key):
        return self.rows

    def ensure_running(self, *, wanted):
        assert wanted()

    def observe_existing_member(self, record):
        self.seen.append(record)

    def member_status(self, record):
        return self.status

    def ensure_running_and_run_terminal(self, argv, **options):
        from mobe.core.runtime.ports import MemberTerminalKey

        assert options["wanted"]()
        self.launches.append((argv, options))
        key = MemberTerminalKey(options["agent_id"], options["member"], options["role"])
        self.rows = (ObservedTerminal(key, "receipt", TerminalEvidence.LIVE, options["spec_digest"],
                                      "core", options["launch_id"].hex, os.getpid()),)
        return SimpleNamespace(address="receipt")

    def stop_member_terminal(self, observed, *, ended_only=False):
        assert self.rows == (observed,)
        self.stops.append(observed)
        self.rows = ()


def forbidden(*args, **kwargs):
    pytest.fail("Native execution resources are not part of a communication launch")


@pytest.fixture
def terminal(machine):
    app, agent, row, _, store, choice = machine
    store.mark_launch(choice, started=True)
    app.stop_event = Event()
    app.epoch = "epoch"
    app.agents.require = app.agents.get
    app._agent_address = lambda *_: agent.uri
    row = replace(row, session_ref="daemon-only-session")
    resource = SimpleNamespace(domain="harness", active=True, resource_token="resource",
                               resource_key="harness:external:pilot")
    desired = SimpleNamespace(harnesses=(row,), lifecycle_resources=(resource,), lifecycle_receipts=())
    app.desired_state.load = lambda: desired
    supervisor = Core()
    owner = MemberTerminalConnector(app, inbox=None, drain_member_turns=None,
                                    supervisor_for=lambda _: supervisor)
    with directory() as root:
        app.mobe_home = root
        hc_core_root(root).mkdir(parents=True, mode=0o700)
        channel = WorkerChannel(agent.uri, row.session_ref, root, app.state_dir, {}, ())
        launcher = HarnessLauncher(
            env={"MAGPIE_API_KEY": "not-inherited"},
            child_environment_factory=forbidden, worker_channel_factory=lambda _: channel,
            python_delivery_gate=None,
            interactive_connectors={"external": owner},
        )
        try:
            yield app, agent, row, launcher, supervisor, owner, channel, store, choice
        finally:
            owner.close()


def test_pending_launch_survives_observation_without_opening_a_listener(terminal):
    app, _, spec, launcher, core, _, _, store, choice = terminal
    store.mark_launch(choice, started=False, launch="pending")
    process = launcher.start(spec)
    process.liveness()
    assert not process._listening and process._identity() is None
    assert not process.relay.path.exists() and not core.stops
    with pytest.raises(PermissionError):
        store.mark_launch(choice, started=True, launch="older")
    assert process._identity() is None
    store.mark_launch(choice, started=True, launch="pending")
    process.liveness()
    with connect_local_ipc(process.relay.path, 3) as stream:
        assert Host(stream, app.signer).ask("open")["result"]["connected"]
    assert len(core.launches) == 1 and not core.stops


def test_one_fixed_command_and_no_host_grant_on_launch(terminal):
    from mobe.core.runtime.ports import external_wire as wire

    app, record, spec, launcher, core, owner, channel, _, _ = terminal
    process = launcher.start(spec)
    assert owner.automatic_restore_allowed(spec)
    assert process is owner.communication(record.uri)
    assert not process.dispatch_ready and not process.reachable()
    assert not process.read_run_facts().contact_current
    (argv, options), = core.launches
    assert argv == wire.command(process.relay.path)
    assert options["cwd"] == spec.cwd and options["env"] == {}
    assert channel.session_ref not in repr(argv) and record.uri not in repr(argv)
    assert channel.session_ref not in repr(options)
    process.detach()
    assert not core.stops
    restored = launcher.start(spec)
    assert core.seen == [process.observed] and len(core.launches) == 1
    assert not restored.reachable()
    restored.stop()
    assert core.stops == [process.observed] and owner.communication(record.uri) is None


@pytest.mark.parametrize("change", ("unavailable", "other", "mismatch", "earlier", "two"))
def test_ambiguous_or_unacknowledged_launch_never_gets_a_second_program(terminal, change):
    _, _, spec, launcher, core, _, _, _, _ = terminal
    process = launcher.start(spec)
    process.detach()
    one, = core.rows
    core.rows = {
        "unavailable": None,
        "other": (replace(one, spec_digest="native"),),
        "mismatch": (replace(one, evidence=TerminalEvidence.UNKNOWN),),
        "earlier": (replace(one, evidence=TerminalEvidence.PROGRAM_ENDED),),
        "two": (one, replace(one, ref="another")),
    }[change]
    with pytest.raises(RuntimeError):
        launcher.start(spec)
    assert not core.stops and not core.seen and len(core.launches) == 1


def test_no_initial_or_recovered_start_after_unconfirmed_stop(terminal):
    app, _, spec, launcher, core, owner, _, store, choice = terminal
    store.withdraw(choice.intent.subject, "stop", choice.version)
    assert not owner.automatic_restore_allowed(spec)
    with pytest.raises((PermissionError, RuntimeError, DaemonRequestError)):
        launcher.start(spec)
    assert not core.launches


@pytest.mark.parametrize("change", ("revoke", "logout", "relogin", "session", "terminal", "epoch"))
def test_lease_cannot_live_past_any_of_its_authorities(terminal, change):
    app, record, spec, launcher, core, _, _, store, choice = terminal
    process = launcher.start(spec)
    with connect_local_ipc(process.relay.path, 3) as stream:
        host = Host(stream, app.signer)
        assert host.ask("open")["result"]["connected"]
        assert process.reachable() and not process.dispatch_ready
        if change == "revoke":
            store.withdraw(choice.intent.subject, "stop", choice.version)
        elif change == "logout":
            app._bound_grantor = lambda _: None
        elif change == "relogin":
            app._bound_grantor = lambda _: ("issuer", "uid", 5)
        elif change == "session":
            app.desired_state.load().harnesses = (replace(spec, session_ref="other"),)
        elif change == "terminal":
            core.rows = (replace(process.observed, core_id="next"),)
        else:
            app.epoch = "new"
        assert not process.reachable()
    wait_for(lambda: not process.relay.online())


@pytest.mark.parametrize("connected", (False, True))
def test_a_live_hc_process_is_not_actor_presence(terminal, connected):
    from mobe.core.app.application.actors.agents_registry import _AgentsRegistryMixin
    from mobe.core.app.application.messaging.status.snapshots import _WorkerSnapshotMixin

    app, agent, spec, launcher, core, owner, *_ = terminal
    app._member_terminal_connector = owner
    app._harnesses = SimpleNamespace(status=lambda: [{"id": "external:pilot", "runtime": "external",
                                                     "name": "pilot", "running": True}])
    app._canonical_harness_uri = lambda *a, **kw: agent.uri
    app._current_worker_snapshot = lambda: None
    process = launcher.start(spec)

    def check(value):
        assert _AgentsRegistryMixin._managed_worker_running(app, "pilot") is value
        assert _AgentsRegistryMixin._managed_worker_running(app, agent.uri) is value
        snapshot = _WorkerSnapshotMixin._build_worker_status_snapshot(app)
        assert snapshot.running_by_actor == {agent.uri: value, "pilot": value}
        assert snapshot.statuses[0]["running"]

    with connect_local_ipc(process.relay.path, 3) as stream:
        host = Host(stream, app.signer)
        if connected:
            assert host.ask("open")["result"]["connected"]
        check(connected)
        app._bound_grantor = lambda _: None
        check(False)


def test_a_message_never_starts_a_stopped_external_member_or_its_saved_model(terminal, monkeypatch):
    from mobe.core.app.terminals.members import start_ended_member
    from mobe.core.app.application.model_binding import waiting

    app, agent, spec, *_ = terminal
    state = app.desired_state.load()
    state.harnesses = (replace(spec, status="stopped"),)
    app._canonical_harness_uri = lambda *_: agent.uri
    seen = []
    app.start_agent = lambda params, **kwargs: seen.append(params)
    app._log = forbidden
    monkeypatch.setattr(waiting, "chosen_program", lambda *_: "claude")
    start_ended_member(app, agent.uri)
    assert seen == []
