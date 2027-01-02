"""Native startup checkpoints, one graph definition and conservative routine probes.

Decision record (S6 slice A5, 2026-12-22):
- ``_start_native_runtime`` guards ``endpoints.build_native_transport`` instead
  of ``ZenohConfig.build`` so the loopback/isolation assertions run on both
  python and rust transports without importing ``ZenohConfig``.
- ``test_native_startup_keeps_actor_checkpoint_order_without_late_forwarding``
  runs explicitly on both python and rust via ``MOBE_TRANSPORT_IMPL``.
"""
from __future__ import annotations

import ast
from dataclasses import fields, is_dataclass
import inspect
import json
import socket

import pytest

from mobe.core.app.application import DaemonApplication
from mobe.core.app.application.netendpoints import endpoints as endpoints_module
from mobe.core.app.application.wiring import graph as graph_module
from mobe.core.app.user_key import ipc as signing_ipc
from mobe.identity import DeviceRecord, UserKey, write_device_record
from mobe.kernel import DaemonRequestError, DaemonStartupPhase, atomic_json_write, ipc_errors
from mobe.core.app.daemon_wiring import daemon_dependencies
from tests.support.runtime.environment import UNIT_USER_ID
from tests.support.runtime.native_transport import warm_native_transport_runtime
from tests.support.runtime.native_transport.sessions import (
    IMPLEMENTATIONS,
    require_transport_impl,
)
from tests.support.pac import TIER_LAUNCHES


@pytest.fixture(scope="module", autouse=True)
def _warm_native_transport() -> None:
    warm_native_transport_runtime()


@pytest.fixture
def application(tmp_path, own_daemon_application):
    home = tmp_path / "home"
    state = home / "state"
    state.mkdir(parents=True)
    return own_daemon_application(DaemonApplication(
        state_dir=state, socket_path=state / "daemon.sock",
        node_id="wiring-ownership", owner="wiring-owner", user_id=UNIT_USER_ID, mobe_home=home,
        **daemon_dependencies(),
    ))


def _guard_native_transport(application, monkeypatch):
    """Restrict both embedded startup paths to isolated native loopback sessions."""
    application.network_isolated = True
    application.zenoh_connect = ()
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        application.zenoh_listen = (
            f"tcp/127.0.0.1:{reservation.getsockname()[1]}",
        )
    native_build = endpoints_module.build_native_transport

    def guarded_build(config, **options):
        assert not config.gossip_scouting
        assert not config.multicast_scouting
        assert config.listen
        for endpoint in (*config.listen, *config.connect):
            host = endpoint.partition("/")[2].rsplit(":", 1)[0].strip("[]")
            assert host in {"127.0.0.1", "::1", "localhost"}
        return native_build(config, **options)

    monkeypatch.setattr(endpoints_module, "build_native_transport", guarded_build)


def _start_native_runtime(application, monkeypatch):
    _guard_native_transport(application, monkeypatch)
    application._home_guard.claim()
    application._migrate_logs_at_startup()
    application._startup_step(
        application._start_runtime, DaemonStartupPhase.ACTOR_RUNTIME,
    )


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
@pytest.mark.parametrize("failure_site", ["phase-end", "open-result", "orgfs-bind", "publisher"])
def test_run_rolls_back_open_transport_before_fixture_cleanup(application, monkeypatch, impl, failure_site):
    from traceback import walk_tb
    from types import SimpleNamespace

    from mobe.core.app.application.wiring import transport as wiring

    require_transport_impl(impl)
    monkeypatch.setenv("MOBE_TRANSPORT_IMPL", impl)
    _guard_native_transport(application, monkeypatch)
    failure = RuntimeError(f"injected {failure_site}")
    opened = []
    closed = []
    completed = []
    rescued = []
    factory = wiring._open_transport
    shutdown = application._close
    backend = application._forwarding_backend
    trace = application._log_trace
    stop = wiring.DaemonEventBridge.stop

    def capture(*args, **kwargs):
        result = factory(*args, **kwargs)
        session = result[0]
        opened.append((session, session.transport_info()["impl"]))
        close = session.close

        def record_close(*args, **kwargs):
            closed.append(session)
            completed.append("session.close")
            return close(*args, **kwargs)

        monkeypatch.setattr(session, "close", record_close)
        if failure_site == "open-result":
            monkeypatch.setattr(application, "_forwarding_backend", lambda: SimpleNamespace(last_poll={"peers": {}}))
            monkeypatch.setattr(session, "set_endpoint_peers", fail)
        return result

    def close_with_leak_guard(*, final=False):
        """Record missing owners before rescuing them while the shared hosts are alive."""
        monkeypatch.setattr(application, "_close", shutdown)
        if opened and application._transport is None and not closed:
            rescued.append("transport")
            application._transport = opened[0][0]
        if failure_site == "publisher" and application._runtime is None:
            rescued.append("runtime")
            for frame, _ in walk_tb(failure.__traceback__):
                if frame.f_code is application._startup_compose_runtime_bridge.__code__:
                    frame.f_locals["retain_runtime_composition"]()
        if failure_site == "orgfs-bind" and application._directory is None:
            rescued.append("directory")
            for frame, _ in walk_tb(failure.__traceback__):
                if frame.f_code is application._startup_compose_delivery_plane.__code__:
                    application._directory = frame.f_locals["directory"]
        return shutdown(final=final)

    def observe(level, event, **fields):
        trace(level, event, **fields)
        if event == "daemon.close.end":
            completed.append(fields["resource"])
        if (failure_site == "phase-end" and event == "daemon.start.end"
                and fields["phase"] == DaemonStartupPhase.ACTOR_RUNTIME_TRANSPORT.value):
            raise failure

    def record_stop(runtime, *args, **kwargs):
        result = stop(runtime, *args, **kwargs)
        completed.append("runtime.stop")
        return result

    def fail(*args, **kwargs):
        if failure_site == "open-result":
            monkeypatch.setattr(application, "_forwarding_backend", backend)
        raise failure

    monkeypatch.setattr(application, "_close", close_with_leak_guard)
    monkeypatch.setattr(wiring, "_open_transport", capture)
    monkeypatch.setattr(application, "_log_trace", observe)
    monkeypatch.setattr(wiring.DaemonEventBridge, "stop", record_stop)
    monkeypatch.setattr(application, "_start_server", lambda: pytest.fail("fault injection missed startup"))
    if failure_site == "orgfs-bind":
        monkeypatch.setattr(application, "_bind_orgfs_transport", fail)
    elif failure_site == "publisher":
        monkeypatch.setattr(wiring, "FetchReceiptPublisher", fail)

    with pytest.raises(RuntimeError) as raised:
        application.run()
    assert raised.value is failure
    ((session, observed_impl),) = opened
    assert observed_impl == impl
    assert rescued == [], (failure_site, rescued)
    assert closed == [session]
    assert session.projection().closed
    assert application._transport is None
    before_close = completed[:completed.index("session.close")]
    if failure_site in {"orgfs-bind", "publisher"}:
        assert "directory" in before_close
    if failure_site == "publisher":
        for resource in ("runtime.stop", "dispatch-runtime", "recipient-wakes", "inbox", "duplicate_watch", "endpoint"):
            assert before_close.count(resource) == 1, (resource, completed)
        assert application._runtime is None
    application._close()
    assert closed == [session]


def _closed_records(application):
    application._close()
    return [
        json.loads(line)
        for line in (application.state_dir / "logs" / "daemon.jsonl").read_text().splitlines()
    ]


@pytest.mark.parametrize("impl", IMPLEMENTATIONS)
def test_native_startup_keeps_actor_checkpoint_order_without_late_forwarding(
    application, monkeypatch, impl: str
):
    require_transport_impl(impl)
    monkeypatch.setenv("MOBE_TRANSPORT_IMPL", impl)
    _start_native_runtime(application, monkeypatch)
    assert application._transport.transport_info()["impl"] == impl
    records = _closed_records(application)
    expected = [
        DaemonStartupPhase.ACTOR_RUNTIME,
        DaemonStartupPhase.ACTOR_RUNTIME_AGENTS_STORE,
        DaemonStartupPhase.ACTOR_RUNTIME_TRANSPORT,
        DaemonStartupPhase.ACTOR_RUNTIME_ORGFS_TRANSPORT,
        DaemonStartupPhase.ACTOR_RUNTIME_INBOX_STORE,
        DaemonStartupPhase.ACTOR_RUNTIME_LIFECYCLE_STORE,
    ]
    begins = [row["phase"] for row in records if row.get("event") == "daemon.start.begin"]
    ends = [row["phase"] for row in records if row.get("event") == "daemon.start.end"]

    # Isolated startup has no forwarding work. Non-isolated forwarding has its
    # own early phase before Zenoh; it is never a later actor-runtime no-op.
    assert DaemonStartupPhase.ACTOR_RUNTIME_FORWARDING_RECONFIGURE not in begins
    assert begins == expected
    assert ends == [*expected[1:], expected[0]]
    assert not [row for row in records if row.get("event") == "daemon.start.failed"]


def test_native_startup_retries_signing_store(application, monkeypatch):
    def unavailable(*args, **kwargs):
        raise UserKey.Error(ipc_errors.USER_KEY_QUARANTINED)

    with monkeypatch.context() as patch:
        patch.setattr(signing_ipc, "compose", unavailable)
        _start_native_runtime(application, monkeypatch)
    assert application._user_key_signer_for().store.subject == ""
    assert getattr(application, "_user_key_signer", None) is None
    home = application.mobe_home
    atomic_json_write(home / "settings.json", {
        "owner": application.owner, "identityMode": "oidc",
        "identityIssuer": "https://issuer.test.invalid", "userId": application.user_id,
    })
    write_device_record(home, DeviceRecord(
        "test-node", application.owner, "nodekey:server", "nodekey:client",
        device_uid="12345678123442348234123456789abc", name="synthetic-device",
    ))
    signer = application._user_key_signer_for()
    assert signer.store.subject == application.user_id
    assert signer is application._user_key_signer
    warnings = [row for row in _closed_records(application) if row["event"] == "identity.signing_store_unavailable"]
    assert len(warnings) == 1
    assert warnings[0]["level"] == "warn"


def test_startup_graph_has_one_canonical_definition():
    tree = ast.parse(inspect.getsource(graph_module))
    definitions = [
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "_StartupGraph"
    ]

    assert len(definitions) == 1
    assert [ast.unparse(item) for item in definitions[0].decorator_list] == ["dataclass"]


def test_startup_graph_preserves_fields_and_mutable_startup_handles():
    graph_type = graph_module._StartupGraph
    required = (
        "transport", "forwarding_listen", "directory", "presence", "local_delivery",
        "delivery", "lark_events", "adapters", "lark_client", "inbox_coordinator",
        "inbox", "shared_inbox_events", "hold_policy", "delivery_hooks",
        "harnesses",
    )
    optional = (
        "endpoint", "status_endpoint", "user_endpoint", "user_delivery", "org_endpoint",
        "recipient_wakes", "stop_recipient_wake_observer", "duplicate_watch",
        "actor_token", "runtime", "recovery", "in_channel_notice_delivery",
    )
    handles = {name: object() for name in required}
    graph = graph_type(**handles)
    runtime = object()
    graph.runtime = runtime

    assert is_dataclass(graph_type)
    assert tuple(field.name for field in fields(graph_type)) == required + optional
    assert graph.runtime is runtime
    assert graph.transport is handles["transport"]
    assert all(getattr(graph, name) is None for name in optional if name != "runtime")
    assert not graph_type.__dataclass_params__.frozen


def test_live_bridge_harnesses_expose_the_steer_port(application, monkeypatch):
    """The real startup graph hands the bridge the steer-capable port.

    The T1 timeout path folds a queued delivery in through
    ``DaemonEventBridge.harnesses`` (``getattr(self.harnesses, "steer", None)``).
    If the graph's port lacks ``steer``, every T1 hit degrades to the fail-loud
    notice instead of steering.  This pins the object the live wiring actually
    passes, and that it is the same one the lifecycle manager owns.
    """
    from mobe.core.app.composition import HarnessPortClient
    from tests.daemon.harnesses.actors.authority.support import _steer_envelope

    _start_native_runtime(application, monkeypatch)
    try:
        harnesses = application._runtime.harnesses
        assert isinstance(harnesses, HarnessPortClient)
        assert callable(getattr(harnesses, "steer", None))
        assert harnesses is application._harnesses
        # Live actor answer, not a stub: an unknown harness is an explicit
        # not-accepted, so the bridge reads a failed steer and notices.
        assert harnesses.steer(
            _steer_envelope("no-such-harness", "no-such-delivery")
        ) is False
    finally:
        application._close()


def test_prestart_routine_probe_declares_unavailable(application):
    with pytest.raises(DaemonRequestError, match="routine runtime is not running") as failure:
        application._assign_routine_probe("missing")

    assert failure.value.code == ipc_errors.ROUTINE_UNAVAILABLE


@pytest.mark.parametrize("unopenable_database,event", [
    ("workflows.sqlite3", "workflow.cutover_failed"),
    ("routines.sqlite3", "routine.recovery_unavailable"),
])
def test_native_degraded_startup_probe_declares_unavailable(
    application, monkeypatch, unopenable_database, event,
):
    # Real SQLite failure, not a fake startup method or replacement factory.
    (application.state_dir / unopenable_database).mkdir()
    _start_native_runtime(application, monkeypatch)

    assert application._routine_service is None
    with pytest.raises(DaemonRequestError, match="routine runtime is not running") as failure:
        application._assign_routine_probe("missing")
    assert failure.value.code == ipc_errors.ROUTINE_UNAVAILABLE
    records = _closed_records(application)
    assert any(row.get("event") == event for row in records)
    assert any(row.get("event") == "service.recovery.completed" for row in records)


@pytest.mark.parametrize("present", [False, True])
def test_real_routine_probe_preserves_presence_facts(application, monkeypatch, present):
    _start_native_runtime(application, monkeypatch)
    assert application._routine_service is not None
    name = "wiring-presence-probe"
    if present:
        from mobe.core.domain.pac.interface import render_template

        text = render_template(
            "agent-home-setup", name=name,
            owner="agent:wiring-owner:wiring-ownership:resident",
            escalate_to="user:wiring-owner",
            tier_launches=TIER_LAUNCHES,
        )
        application._routine_service.add(
            yaml_text=text, owner="user:wiring-owner", enabled=False,
        )

    assert application._assign_routine_probe(name) is present


def test_real_routine_probe_read_failure_remains_unknown(application, monkeypatch):
    from mobe.core.domain.pac.interface import RoutineStore

    _start_native_runtime(application, monkeypatch)
    error = OSError("synthetic routine read failure")

    def fail_read(store, name):
        raise error

    monkeypatch.setattr(RoutineStore, "get_routine", fail_read)
    with pytest.raises(OSError, match="synthetic routine read failure") as failure:
        application._assign_routine_probe("missing")

    assert failure.value is error


def test_the_production_cell_port_admits_a_registered_agent(application, monkeypatch):
    """The real port composition: agent → cell world → admitted envelope.

    Exercises the same ``compose_headless_cell_delivery`` the runtime bridge
    wiring injects, over the app's real cell runtime, registrar and cell
    actor registry: an unknown worker defers, and a created agent's cell
    admits with the agent's own URI as the entry member once its actor has
    published an active snapshot.
    """
    import time as _time

    from mobe.core.runtime.ports import HarnessDelivery
    from mobe.core.app.composition.cell_delivery import (
        compose_headless_cell_delivery,
    )
    from mobe.kernel import HarnessLaunchSpec

    _start_native_runtime(application, monkeypatch)
    try:
        port = compose_headless_cell_delivery(application)
        delivery = HarnessDelivery("m-1", "c", "s", "agent:x", "work")
        assert port.headless_envelope("ghost-worker", delivery) is None
        application.agents.create("cell-worker")
        application.desired_state.upsert_harness(
            HarnessLaunchSpec("claude", "cell-worker", headless=True)
        )
        deadline = _time.monotonic() + 10
        envelope = None
        while envelope is None and _time.monotonic() < deadline:
            envelope = port.headless_envelope("cell-worker", delivery)
            if envelope is None:
                _time.sleep(0.05)
        assert envelope is not None, "the agent cell never admitted headless work"
        agents = {
            str(agent.actor): agent for agent in application.agents.list()
        }
        assert "cell-worker" in agents
        assert envelope.stamp.member == str(agents["cell-worker"].uri)
        assert envelope.stamp.origin_message_ids == ("m-1",)
        registry = getattr(application, "_cell_actor_registry", None)
        assert registry is not None
        published = registry.snapshot(agents["cell-worker"].cell_id)
        assert published is not None
        assert published.active_work is None
        assert published.queued_work == 0
        assert published.completed_work == 0
    finally:
        application._close()
