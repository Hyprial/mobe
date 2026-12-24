"""agent_home_dirs: provider auth scenarios."""

from __future__ import annotations
import threading
import time
from pathlib import Path
from types import SimpleNamespace
import pytest
from mobe.core.domain.cells.kinds.agent.actor._core import AgentActor
from mobe.core.domain.cells.kinds.agent.actor.ports import (
    AcquireAgentRuntimeLaunchCommand,
    AgentRuntimeLaunchLeaseCompleted,
    AgentMutationCompleted,
    CleanupRevokedAgentHomeCommand,
    CreateAgentCommand,
    ReleaseAgentRuntimeLaunchCommand,
)
from mobe.kernel.impl.contracts.ports import PortAdmission, PortCommandRejected
from mobe.core.app.application import DaemonApplication
from mobe.core.app.composition import (
    AgentSessionDomains,
    CorrelatedDomainEvents,
)
from mobe.core.runtime.agent.desired_state import DesiredStateStore

from .support import (
    _AgentEvents,
    _configured_launch_actor,
    _isolated_environment as _isolated_environment,
    _registry,
)
from tests.support.identity.tool_profile import TEST_TOOL_PROFILE
from tests.support.actor_hosts import new_actor_host


def test_agent_settled_call_submits_once_and_retains_its_completion() -> None:
    domain_events = CorrelatedDomainEvents(capacity=1)
    submitted = []

    class AgentPort:
        @staticmethod
        def submit(command):
            submitted.append(command)
            return PortAdmission.ACCEPTED

    domains = object.__new__(AgentSessionDomains)
    domains.agent = AgentPort()
    domains._agent_events = domain_events
    command = AcquireAgentRuntimeLaunchCommand("delayed-acquire", "context")
    results = []

    caller = threading.Thread(
        target=lambda: results.append(
            domains.call_agent_settled(
                command, AgentRuntimeLaunchLeaseCompleted
            )
        )
    )
    caller.start()
    deadline = time.monotonic() + 1.0
    while not submitted:
        assert time.monotonic() < deadline
        time.sleep(0.001)
    domain_events.publish(PortCommandRejected(
        "unrelated", "agent", 1, 1, "UNRELATED", "unrelated"
    ))
    domain_events.publish(AgentRuntimeLaunchLeaseCompleted(
        "delayed-acquire", 1, 1, "worker", "lease", True
    ))
    caller.join(1.0)

    assert not caller.is_alive()
    assert submitted == [command]
    assert len(results) == 1 and results[0].lease_token == "lease"


def test_delayed_acquire_settles_before_body_failure_and_releases() -> None:
    acquire_entered = threading.Event()
    settle_acquire = threading.Event()
    body_entered = threading.Event()
    calls = []

    class Domains:
        @staticmethod
        def call_agent(_command, _expected):
            raise AssertionError("observational Agent call must not be used")

        @staticmethod
        def call_agent_settled(command, _expected):
            calls.append(command)
            if isinstance(command, AcquireAgentRuntimeLaunchCommand):
                acquire_entered.set()
                assert settle_acquire.wait(1.0)
                return AgentRuntimeLaunchLeaseCompleted(
                    command.correlation_id,
                    1,
                    1,
                    "worker",
                    "lease-delayed",
                    True,
                )
            if isinstance(command, ReleaseAgentRuntimeLaunchCommand):
                return AgentRuntimeLaunchLeaseCompleted(
                    command.correlation_id,
                    1,
                    1,
                    "worker",
                    command.lease_token,
                    False,
                )
            raise AssertionError(type(command).__name__)

    application = object.__new__(DaemonApplication)
    application._agent_session_domains = Domains()
    application._log = lambda *_args, **_kwargs: None
    context = SimpleNamespace(authority_prepared=True, launch_token="context")
    failures = []

    def launch() -> None:
        try:
            with application._agent_runtime_launch_custody(context):
                body_entered.set()
                raise RuntimeError("spawn failed before returning a child")
        except RuntimeError as error:
            failures.append(str(error))

    caller = threading.Thread(target=launch)
    caller.start()
    assert acquire_entered.wait(1.0)
    assert not body_entered.is_set()
    settle_acquire.set()
    caller.join(1.0)

    assert not caller.is_alive()
    assert body_entered.is_set()
    assert failures == ["spawn failed before returning a child"]
    assert [type(command) for command in calls] == [
        AcquireAgentRuntimeLaunchCommand,
        ReleaseAgentRuntimeLaunchCommand,
    ]


def test_agent_session_domains_close_preserves_lease_release_then_retries(
    tmp_path: Path,
) -> None:
    source = tmp_path / "personality"
    config_file = source / "native" / "codex" / "config.toml"
    config_file.parent.mkdir(parents=True)
    config_file.write_text('cli_auth_credentials_store = "file"\n')
    desired = DesiredStateStore(tmp_path / "state" / "desired-state.json")
    domains = AgentSessionDomains(
        database=tmp_path / "state" / "agents.sqlite3",
        desired_state=desired,
        owner="owner",
        node_id="node",
        mobe_home=tmp_path / "home",
        worker_running=lambda *_args, **_kwargs: False,
        clock=time.time,
    )
    closed = False
    try:
        domains.call_agent(
            CreateAgentCommand(
                "create-worker",
                "worker",
                cwd=str(tmp_path / "work"),
                config={
                    "sources": [{"path": str(source), "required": True}],
                    "discovery": "explicit-only",
                },
            ),
            AgentMutationCompleted,
        )
        context = domains.agent.prepare_runtime_context(
            "worker", "codex", str(tmp_path / "work"), TEST_TOOL_PROFILE
        )
        assert context is not None and context.launch_token
        lease = domains.call_agent_settled(
            AcquireAgentRuntimeLaunchCommand(
                "composition-acquire", context.launch_token
            ),
            AgentRuntimeLaunchLeaseCompleted,
        )

        assert not domains.close(0.05)
        assert not domains._domains_closed
        assert domains._registry.require("worker").entity_token == context.entity_token

        order = []

        class Harnesses:
            drain_complete = True

            @staticmethod
            def stop():
                order.append("harness.stop")
                released = domains.call_agent_settled(
                    ReleaseAgentRuntimeLaunchCommand(
                        "composition-release",
                        lease.lease_token,
                        "composition-acquire",
                    ),
                    AgentRuntimeLaunchLeaseCompleted,
                )
                assert not released.acquired

        class Finalizer:
            @staticmethod
            def detach():
                order.append("finalizer.detach")

        application = object.__new__(DaemonApplication)
        application._harnesses = Harnesses()
        application._agent_session_domains = domains
        application._agent_domains_finalizer = Finalizer()
        application._close_harnesses_before_agent_domains()

        assert order == ["harness.stop", "finalizer.detach"]
        assert application._harnesses is None
        assert domains._domains_closed
        assert domains.close()
        closed = True
    finally:
        if not closed:
            domains.close(3.0)


def test_agent_session_domains_stay_open_when_agent_drain_is_incomplete() -> None:
    calls = []

    class Agent:
        @staticmethod
        def drain(_timeout):
            calls.append("agent")
            return SimpleNamespace(complete=False)

    class CloseProbe:
        @staticmethod
        def close():
            calls.append("closed")

    class CellsProbe:
        @staticmethod
        def close():
            calls.append("cells")

    domains = object.__new__(AgentSessionDomains)
    domains._domains_closed = False
    domains._close_lock = threading.Lock()
    domains.cells = CellsProbe()
    domains.agent = Agent()
    domains._agent_events = CloseProbe()
    domains._registry = CloseProbe()

    assert not domains.close(0.01)
    assert calls == ["cells", "agent"]
    assert not domains._domains_closed


def test_application_retains_agent_domains_when_retryable_close_is_incomplete() -> None:
    calls = []

    class Domains:
        @staticmethod
        def close(shutdown_hosts=True):
            calls.append("domains.close")
            return False

    class Finalizer:
        @staticmethod
        def detach():
            calls.append("finalizer.detach")

    application = object.__new__(DaemonApplication)
    application._harnesses = None
    application._agent_session_domains = Domains()
    application._agent_domains_finalizer = Finalizer()

    with pytest.raises(RuntimeError, match="session/agent domains did not drain"):
        application._close_harnesses_before_agent_domains()
    assert calls == ["domains.close"]
    assert application._agent_session_domains is not None


def test_agent_commands_freeze_nested_json_at_construction() -> None:
    config = {"nested": {"items": ["first"]}}
    capabilities = {"scope": {"values": ["one"]}}
    command = CreateAgentCommand(
        "immutable-create",
        "worker",
        config=config,
        capabilities=tuple(capabilities.items()),
    )
    config["nested"]["items"].append("mutated")
    capabilities["scope"]["values"].append("mutated")
    assert command.config_payload() == {"nested": {"items": ["first"]}}
    assert command.capabilities_payload() == {"scope": {"values": ["one"]}}


def test_interactive_runtime_preparation_reconciles_custom_codex_auth(
    tmp_path: Path,
) -> None:
    registry, actor, _events, context = _configured_launch_actor(
        tmp_path,
        model_provider="deepseek",
        seeded_codex_auth=b'{"OPENAI_API_KEY":"test-only"}\n',
    )
    try:
        assert context.authority_prepared is True
        assert context.model_provider == "deepseek"
        assert not (context.roots.native_root / "auth.json").exists()
        assert len(context.notices) == 1
        notice = context.notices[0]
        assert notice.actor == registry.require("worker").uri
        assert Path(notice.path).read_bytes() == b'{"OPENAI_API_KEY":"test-only"}\n'
        assert 'cli_auth_credentials_store = "ephemeral"' in (
            context.roots.native_root / "config.toml"
        ).read_text()
    finally:
        assert actor.drain(3.0).complete


def test_revoked_home_cleanup_has_a_typed_agent_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _registry(tmp_path)
    registry.create("worker")
    cleanup = registry.cleanup_home
    monkeypatch.setattr(
        registry,
        "cleanup_home",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("crash")),
    )
    with pytest.raises(RuntimeError, match="crash"):
        registry.destroy("worker")
    monkeypatch.setattr(registry, "cleanup_home", cleanup)
    events = _AgentEvents()
    actor = AgentActor(registry, event_sink=events, actor_host=new_actor_host())
    try:
        command = CleanupRevokedAgentHomeCommand("cleanup-revoked", "worker")
        assert actor.submit(command) is PortAdmission.ACCEPTED
        completed = events.wait("cleanup-revoked", AgentMutationCompleted)
        assert completed.operation == "cleanup-home"
        assert completed.changed
    finally:
        assert actor.drain(3.0).complete
