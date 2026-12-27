"""An actual Pi reservation refusal crosses lifecycle, registry and AF_UNIX."""
from mobe.core.app.actor_custody import standalone_actor_host_registry

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.processes.orphan_processes import OrphanProcessAuthority
from mobe.core.app.processes.process_owner import own_process
from mobe.core.app.state_persistence.impl.desired_state_io import DesiredStateIoPort
from types import SimpleNamespace

from mobe.core.app.composition import AgentIdentityProjectionView, CorrelatedDomainEvents, HarnessPortClient
from mobe.core.edge.adapters.harness.pi.bindings import launch
from mobe.core.edge.adapters.harness.pi.interface import PI_VERSION_TEXT
from mobe.core.runtime.harness import HarnessLauncher
from mobe.core.runtime.harness.actor.actor import HarnessRuntimeActor
from mobe.kernel import HarnessLaunchSpec
from tests.daemon.harnesses.pi.configuration.test_pi_controlled_loader import _real_p22_context
from tests.daemon.harnesses.pi.connections.test_lifecycle import make_process
from .enumeration import _wire_af_unix


def _serve(app, launcher, spec):
    def registration(*_):
        return SimpleNamespace(close=lambda: None)

    events = CorrelatedDomainEvents()
    actor = HarnessRuntimeActor(launcher, event_sink=events, desired_state=app.desired_state,
                                agent_identity=AgentIdentityProjectionView(app._agent_session_domains), actor_host_fallback=standalone_actor_host_registry, desired_state_io_factory=DesiredStateIoPort, orphan_processes_factory=OrphanProcessAuthority, process_owner_factory=own_process)
    harnesses = HarnessPortClient(actor, events)
    app._harnesses = harnesses
    app._inbox = SimpleNamespace(receive=lambda _: None, has_received=lambda _: False, has_fetched=lambda _: False)
    app._presence = SimpleNamespace(actor_online=lambda _: False, is_blocked=lambda _: False)
    app._start_lifecycle_manager(
        transport=SimpleNamespace(declare_liveliness=registration, subscribe=registration, declare_queryable=registration),
        inbox=app._inbox, local_delivery=SimpleNamespace(register_actor=registration), harnesses=harnesses,
    )
    app.agents.create("alpha")
    app.desired_state.upsert_harness(spec)
    return actor


def test_real_pi_busy_reaches_the_start_wire(app, actor_host, tmp_path):
    registry, _, cwd, context, channel, complete = _real_p22_context(tmp_path / "pi")
    spec = HarnessLaunchSpec("pi", "alpha", True, args=("--approve",), cwd=str(cwd))
    incumbent = make_process(spec, channel, complete, actor_host, shared_session="wire-session")
    refused = []

    class Launcher:
        def start(self, selected):
            child = make_process(selected, channel, complete, actor_host, shared_session="wire-session")
            refused.append(child)
            if not child.wait_ready(timeout=20):
                error = child.last_failure
                child.stop()
                raise error
            return child

    actor = _serve(app, Launcher(), spec)
    try:
        assert incumbent.wait_ready(timeout=20), incumbent.last_error
        response = _wire_af_unix(app, "agent.start", {
            "name": "alpha", "cwd": str(cwd), "approve": True,
        })
        assert "error" in response and "result" not in response, response
        assert response["error"]["code"] == "MODEL_SESSION_BUSY", response
        assert response["error"]["data"] == {"phase": "admission", "reason": "session-reserved"}
        assert refused and all(not child.running for child in refused)
        assert incumbent.running
    finally:
        incumbent.stop()
        for child in refused:
            child.stop()
        app._close()
        actor.close_runtime(15)
        registry.close()


def test_an_unproven_pi_version_reaches_the_start_wire_in_full(app, actor_host, tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "PROVEN_PI_VERSIONS", ("0.0.1",))
    registry, _, cwd, _, channel, complete = _real_p22_context(tmp_path / "pi")
    spec = HarnessLaunchSpec("pi", "alpha", True, args=("--approve",), cwd=str(cwd))
    launcher = HarnessLauncher(
        pi_rpc_factory=lambda selected: make_process(selected, channel, complete, actor_host),
        actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    actor = _serve(app, launcher, spec)
    try:
        error = _wire_af_unix(app, "agent.start", {"name": "alpha", "cwd": str(cwd), "approve": True})["error"]
        assert error["code"] == "MODEL_COMBINATION_UNSUPPORTED"
        assert error["data"] == {"phase": "admission", "reason": "sdk-version"}
        assert error["message"].endswith(PI_VERSION_TEXT)
        rows = _wire_af_unix(app, "agent.list", {})["result"]["agents"]
        failures = [row["startupFailure"]["message"] for row in rows if "startupFailure" in row]
        assert failures == [PI_VERSION_TEXT]
    finally:
        app._close()
        actor.close_runtime(15)
        registry.close()
