from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate, recorded_codex_versions
from mobe.core.app.actor_custody import standalone_actor_host_registry
from unittest.mock import Mock
import threading

import pytest

from mobe.core.runtime.agent.model_routes.connection import BoundChildEnvironmentLaunch
from mobe.core.edge.adapters.harness.pi.bindings import PiModelBinding
from mobe.core.runtime.harness.protocol.common import HarnessStartError
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import WorkerChannel
from mobe.error import codes
from mobe.identity import ChildEnvironmentLaunch
from mobe.core.runtime.ports import ModelConnection
from mobe.core.runtime.agent.home.environment import (
    CompleteChildEnvironment,
    build_complete_child_environment,
)
from mobe.core.runtime.agent.home.native_imports.launch import NativeAuthLaunch
from mobe.kernel import HarnessLaunchSpec, ipc_errors


@pytest.fixture
def channel(tmp_path):
    return WorkerChannel("agent", "session", tmp_path, tmp_path, {}, ())


@pytest.mark.parametrize(
    ("harness", "factory_name"),
    [
        ("claude", "agent_sdk_factory"), ("pi", "pi_rpc_factory"),
        ("codex", "codex_app_server_factory"), ("agy", "acp_factory"),
        ("jev", "python_worker_factory"),
    ],
)
def test_legacy_headless_factories_still_dispatch_and_wait(harness, factory_name):
    process = Mock(p2_managed=True)
    process.wait_ready.return_value = True
    factory = Mock(return_value=process)
    observer = Mock()
    launcher = HarnessLauncher(actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions, **{factory_name: factory}, process_observer=observer)
    spec = HarnessLaunchSpec(harness, "agent", True)

    assert launcher.start(spec) is process
    factory.assert_called_once_with(spec)
    process.wait_ready.assert_called_once()
    observer.assert_called_once_with(spec, process)


def test_start_with_observer_reports_process_before_readiness() -> None:
    created = threading.Event()
    release = threading.Event()
    process = Mock(p2_managed=True)
    process.wait_ready.side_effect = lambda **_kwargs: release.wait(2.0)
    launcher = HarnessLauncher(
        pi_rpc_factory=lambda _spec: process,
        actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    result: list[object] = []
    worker = threading.Thread(
        target=lambda: result.append(
            launcher.start_with_observer(
                HarnessLaunchSpec("pi", "agent", True),
                lambda _process: created.set(),
            )
        )
    )
    worker.start()

    assert created.wait(1.0)
    assert result == []
    release.set()
    worker.join(2.0)
    assert result == [process]


@pytest.mark.parametrize(
    ("harness", "factory_name", "headless"),
    [
        ("claude", "agent_sdk_factory", True),
        ("pi", "pi_rpc_factory", True),
        ("codex", "codex_app_server_factory", True),
        ("agy", "acp_factory", True),
        ("jev", "python_worker_factory", True),
        ("pi", "interactive_connectors", False),
    ],
)
def test_launch_stops_the_process_when_creation_observer_raises(harness, factory_name, headless):
    process = Mock()
    factory = Mock(return_value=process)
    launcher = HarnessLauncher(
        actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
        **{factory_name: factory if headless else {harness: factory}},
    )
    failure = RuntimeError("creation observer failed")
    observer = Mock(side_effect=failure)

    with pytest.raises(RuntimeError) as caught:
        launcher.start_with_observer(HarnessLaunchSpec(harness, "agent", headless), observer)

    assert caught.value is failure
    observer.assert_called_once_with(process)
    process.stop.assert_called_once_with()


def test_default_python_worker_is_observed_only_at_creation(monkeypatch):
    process = Mock()
    process.wait_ready.return_value = True
    observer = Mock()

    def create(_launcher, _spec, *, on_created):
        on_created(process)
        observer.assert_called_once_with(process)
        return process

    monkeypatch.setattr(HarnessLauncher, "_make_python_process", create)
    launcher = HarnessLauncher(
        actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions,
    )
    assert launcher.start_with_observer(HarnessLaunchSpec("jev", "agent", True), observer) is process
    observer.assert_called_once_with(process)


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
@pytest.mark.parametrize("with_resolution", [True, False])
def test_interactive_dispatch_passes_gateway_environment(harness, with_resolution, channel):
    gateway = {
        "ANTHROPIC_BASE_URL": "http://localhost:3425",
        "OPENAI_BASE_URL": "http://localhost:3425/v1",
        "MOBE_OPENAI_BASE_URL": "http://localhost:3425/v1",
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "no_proxy": "127.0.0.1,localhost,::1",
    }
    native_auth = NativeAuthLaunch(channel.mobe_home, harness, None, ("import", "manifest"))
    runtime = {"HOME": str(channel.mobe_home), "PATH": "/fixture/bin", "TERM": "xterm"}
    excluded = {
        "HTTPS_PROXY": "http://user:synthetic-proxy@localhost:8080",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.https://synthetic-git@example.invalid/.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://example.invalid/",
        "SSH_AUTH_SOCK": "/fixture/socket",
    }
    runtime["MOBE_WORKER_ACTOR"] = channel.actor
    composed = build_complete_child_environment(
        base={key: value for key, value in {**runtime, **gateway, **excluded}.items()
              if key not in {"ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "MOBE_WORKER_ACTOR"}},
        generated={"MOBE_WORKER_ACTOR": channel.actor},
    )
    complete = CompleteChildEnvironment(tuple({
        **composed.for_exec(), **gateway, "CUSTOM_PAYLOAD": "synthetic-custom-value",
    }.items()))
    launch = ChildEnvironmentLaunch(complete, channel.actor, native_auth_launch=native_auth)
    resolve = Mock(return_value=launch)
    connector = Mock()
    launcher = HarnessLauncher(
        worker_channel_factory=Mock(return_value=channel),
        child_environment_factory=resolve if with_resolution else None,
        env=None if with_resolution else {**runtime, **gateway, **excluded},
        interactive_connectors={harness: connector},
    actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions)
    spec = HarnessLaunchSpec(harness, "agent", False)

    assert launcher.start(spec) is connector.return_value
    dispatched_spec, dispatched_channel, dispatched_launch, fallback_env = connector.call_args.args
    assert dispatched_spec is spec and dispatched_channel is channel
    if with_resolution:
        resolve.assert_called_once_with(spec, channel)
        assert dispatched_launch.native_auth_launch is native_auth
        assert dispatched_launch.environment.for_exec() == {**runtime, **gateway}
        assert fallback_env == {}
    else:
        assert dispatched_launch is None
        assert fallback_env == gateway


@pytest.mark.parametrize(
    ("harness", "code"),
    [
        ("claude", "TERMINAL_HOST_UNAVAILABLE"), ("pi", "TERMINAL_HOST_UNAVAILABLE"),
        ("codex", "TERMINAL_HOST_UNAVAILABLE"), ("agy", "UNSUPPORTED"), ("jev", "UNSUPPORTED"),
    ],
)
def test_unavailable_interactive_dispatch_reports_typed_failure(harness, code):
    with pytest.raises(HarnessStartError) as exc:
        HarnessLauncher(actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions).start(HarnessLaunchSpec(harness, "agent", False))
    assert exc.value.harness == harness
    assert exc.value.code == code == getattr(codes, code)
    assert code in ipc_errors.ALL_CODES


@pytest.mark.parametrize(
    "source", ["binding", "pinned", "grant", "complete-env", "explicit-env", "oauth-env", "gateway-url"],
)
def test_interactive_key_material_is_refused_before_connector(source, channel):
    credential = "synthetic-key"
    env = {"ANTHROPIC_API_KEY": credential}
    spec = HarnessLaunchSpec("pi", "agent", False)
    launch = ChildEnvironmentLaunch(CompleteChildEnvironment(()), channel.actor)
    if source == "binding":
        connection = ModelConnection(
            "http://localhost:3425/v1", "openai-completions", "openai-chat-completions/v1", "0" * 32, 1,
        )
        launch = BoundChildEnvironmentLaunch(
            launch.environment, launch.actor, model_binding=PiModelBinding("binding", 1, connection, "model", credential),
        )
    elif source == "pinned":
        spec = HarnessLaunchSpec("pi", "agent", False, model_binding={"bindingRef": "binding", "bindingRevision": 1})
    elif source == "grant":
        launch = ChildEnvironmentLaunch(
            CompleteChildEnvironment((("CUSTOM_NAME", credential),)), channel.actor, grants=(("grant", 1),),
        )
    elif source in {"complete-env", "oauth-env", "gateway-url"}:
        injected = {
            "complete-env": env,
            "oauth-env": {"CLAUDE_CODE_OAUTH_TOKEN": credential},
            "gateway-url": {"MOBE_OPENAI_BASE_URL": f"http://localhost/v1?key={credential}"},
        }[source]
        launch = ChildEnvironmentLaunch(CompleteChildEnvironment(tuple(injected.items())), channel.actor)
    connector = Mock()
    launcher = HarnessLauncher(
        worker_channel_factory=Mock(return_value=channel),
        child_environment_factory=None if source == "explicit-env" else Mock(return_value=launch),
        env=env if source == "explicit-env" else None,
        interactive_connectors={"pi": connector},
    actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions)

    with pytest.raises(HarnessStartError) as exc:
        launcher.start(spec)
    assert exc.value.code == codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    assert exc.value.code in ipc_errors.ALL_CODES
    assert credential not in str(exc.value)
    connector.assert_not_called()


@pytest.mark.parametrize("with_resolution", [True, False])
@pytest.mark.parametrize(
    "unsafe_gateway",
    [
        {"OPENAI_BASE_URL": "https://example.invalid/v1"},
        {"ANTHROPIC_BASE_URL": "http://localhost:invalid/v1"},
        {"MOBE_OPENAI_BASE_URL": "http://127.0.0.1/v1?key=synthetic"},
        {"OPENAI_BASE_URL": "http://localhost/v1/synthetic-secret"},
        {"ANTHROPIC_BASE_URL": "http://localhost:/"},
    ],
)
def test_interactive_gateway_must_be_loopback(with_resolution, unsafe_gateway, channel):
    launch = ChildEnvironmentLaunch(
        CompleteChildEnvironment(tuple(unsafe_gateway.items())), channel.actor,
    )
    connector = Mock()
    observer = Mock()
    launcher = HarnessLauncher(
        worker_channel_factory=Mock(return_value=channel),
        child_environment_factory=Mock(return_value=launch) if with_resolution else None,
        env=None if with_resolution else unsafe_gateway,
        interactive_connectors={"pi": connector},
        process_observer=observer,
    actor_host_fallback=standalone_actor_host_registry, python_delivery_gate=python_worker_delivery_gate, recorded_codex_versions=recorded_codex_versions)

    with pytest.raises(HarnessStartError) as exc:
        launcher.start(HarnessLaunchSpec("pi", "agent", False))
    assert exc.value.code == codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    connector.assert_not_called()
    observer.assert_not_called()


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
@pytest.mark.parametrize("name", ["NO_PROXY", "no_proxy"])
@pytest.mark.parametrize(("value", "passed", "refused"), [
    ("intranet.example, 10.0.0.0/8", "intranet.example,10.0.0.0/8,127.0.0.1,localhost,::1", False),
    ("localhost,intranet.example", "localhost,intranet.example,127.0.0.1,::1", False),
    ("http://user:synthetic-secret@proxy.example", "127.0.0.1,localhost,::1", True),
    ("synthetic-secret@proxy.example", "127.0.0.1,localhost,::1", True),
    (None, None, False),
])
@pytest.mark.parametrize("with_resolution", [True, False])
def test_no_proxy_never_refuses_a_terminal_start(
    harness, name, value, passed, refused, with_resolution, channel, caplog,
):
    environment = {} if value is None else {name: value}
    launch = ChildEnvironmentLaunch(CompleteChildEnvironment(tuple(environment.items())), channel.actor)
    connector = Mock(return_value=Mock(startup_warnings=("earlier",)))
    launcher = HarnessLauncher(
        worker_channel_factory=Mock(return_value=channel),
        child_environment_factory=Mock(return_value=launch) if with_resolution else None,
        env=None if with_resolution else environment,
        interactive_connectors={harness: connector},
        actor_host_fallback=standalone_actor_host_registry,
        python_delivery_gate=python_worker_delivery_gate,
        recorded_codex_versions=recorded_codex_versions)

    process = launcher.start(HarnessLaunchSpec(harness, "agent", False))

    received = (connector.call_args.args[2].environment.for_exec() if with_resolution
                else connector.call_args.args[3])
    assert received == ({} if passed is None else {name: passed})
    assert ("synthetic-secret" in caplog.text) is False
    assert (name in caplog.text) is refused
    if refused:
        assert process.startup_warnings == (
            "earlier",
            f"{name} was not passed to the Agent, because it contains ://, @, ?, # or a line break and may carry a password.",)
