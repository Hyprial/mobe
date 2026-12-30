"""Which starter the launcher uses for each harness, and what it refuses."""

from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from unittest.mock import Mock
import threading

import pytest

from mobe.core.runtime.harness.protocol.common import HarnessStartError
from mobe.core.runtime.harness.runtime.launcher import HarnessLauncher
from mobe.core.runtime.harness.worker_channel import WorkerChannel
from mobe.error import codes
from mobe.identity import ChildEnvironmentLaunch
from mobe.core.runtime.agent.home.environment import (
    CompleteChildEnvironment,
    build_complete_child_environment,
)
from mobe.core.runtime.agent.home.native_imports.launch import NativeAuthLaunch
from mobe.kernel import HarnessLaunchSpec, ipc_errors


@pytest.fixture
def channel(tmp_path):
    return WorkerChannel("agent", "session", tmp_path, tmp_path, {}, ())


def _launcher(harness, factory, **options):
    """Jev is a worker inside the daemon; every other harness is started by its terminal connector."""

    start = {"python_worker_factory": factory} if harness == "jev" else {"interactive_connectors": {harness: factory}}
    return HarnessLauncher(python_delivery_gate=python_worker_delivery_gate, **start, **options)


def test_jev_is_started_as_a_worker_and_waited_for() -> None:
    process = Mock()
    process.wait_ready.return_value = True
    factory = Mock(return_value=process)
    spec = HarnessLaunchSpec("jev", "agent")

    assert _launcher("jev", factory).start(spec) is process
    factory.assert_called_once_with(spec)
    process.wait_ready.assert_called_once()


def test_a_worker_that_never_became_ready_is_stopped_and_refused() -> None:
    process = Mock(last_error="no model")
    process.wait_ready.return_value = False
    with pytest.raises(HarnessStartError, match="no model"):
        _launcher("jev", Mock(return_value=process)).start(HarnessLaunchSpec("jev", "agent"))
    process.stop.assert_called_once_with()


@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy"])
def test_every_other_harness_is_started_in_a_terminal(harness) -> None:
    connector = Mock()
    spec = HarnessLaunchSpec(harness, "agent")
    assert _launcher(harness, connector).start(spec) is connector.return_value
    assert connector.call_args.args[0] is spec


def test_start_with_observer_reports_process_before_readiness() -> None:
    created = threading.Event()
    release = threading.Event()
    process = Mock()
    process.wait_ready.side_effect = lambda **_kwargs: release.wait(2.0)
    launcher = _launcher("jev", lambda _spec: process)
    result: list[object] = []
    worker = threading.Thread(target=lambda: result.append(launcher.start_with_observer(
        HarnessLaunchSpec("jev", "agent"), lambda _process: created.set(),
    )))
    worker.start()

    assert created.wait(1.0)
    assert result == []
    release.set()
    worker.join(2.0)
    assert result == [process]


@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy", "jev"])
def test_launch_stops_the_process_when_creation_observer_raises(harness):
    process = Mock()
    launcher = _launcher(harness, Mock(return_value=process))
    failure = RuntimeError("creation observer failed")
    observer = Mock(side_effect=failure)

    with pytest.raises(RuntimeError) as caught:
        launcher.start_with_observer(HarnessLaunchSpec(harness, "agent"), observer)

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
        python_delivery_gate=python_worker_delivery_gate,
    )
    assert launcher.start_with_observer(HarnessLaunchSpec("jev", "agent"), observer) is process
    observer.assert_called_once_with(process)


@pytest.mark.parametrize("harness", ["claude", "pi", "codex", "agy"])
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
        python_delivery_gate=python_worker_delivery_gate)
    spec = HarnessLaunchSpec(harness, "agent")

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


@pytest.mark.parametrize("installed", [False, True])
@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy"])
def test_a_missing_program_is_named_whatever_the_terminal_reported(harness, installed, monkeypatch):
    failure = ValueError("terminal inputs must be absolute paths")
    program = f"/fixture/bin/{harness}" if installed else None
    monkeypatch.setattr("shutil.which", lambda _name, **_kwargs: program)
    with pytest.raises(Exception) as exc:
        _launcher(harness, Mock(side_effect=failure)).start(HarnessLaunchSpec(harness, "agent"))
    if installed:
        assert exc.value is failure
    else:
        assert exc.value.code == codes.HARNESS_BINARY_MISSING and exc.value.__cause__ is failure


@pytest.mark.parametrize("harness", ["claude", "codex", "pi", "agy"])
def test_a_harness_without_its_terminal_reports_a_typed_failure(harness):
    with pytest.raises(HarnessStartError) as exc:
        HarnessLauncher(python_delivery_gate=python_worker_delivery_gate).start(HarnessLaunchSpec(harness, "agent"))
    assert exc.value.harness == harness
    assert exc.value.code == codes.TERMINAL_HOST_UNAVAILABLE
    assert exc.value.code in ipc_errors.ALL_CODES


@pytest.mark.parametrize(
    "source", ["pinned", "grant", "complete-env", "explicit-env", "oauth-env", "gateway-url"],
)
def test_interactive_key_material_is_refused_before_connector(source, channel):
    credential = "synthetic-key"
    env = {"ANTHROPIC_API_KEY": credential}
    spec = HarnessLaunchSpec("pi", "agent")
    launch = ChildEnvironmentLaunch(CompleteChildEnvironment(()), channel.actor)
    if source == "pinned":
        spec = HarnessLaunchSpec("pi", "agent", model_binding={"bindingRef": "binding", "bindingRevision": 1})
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
        python_delivery_gate=python_worker_delivery_gate)

    with pytest.raises(HarnessStartError) as exc:
        launcher.start(spec)
    assert exc.value.code == codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    assert exc.value.code in ipc_errors.ALL_CODES
    assert credential not in str(exc.value)
    assert "Magpie model" in str(exc.value) and "default" not in str(exc.value)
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
        python_delivery_gate=python_worker_delivery_gate)

    with pytest.raises(HarnessStartError) as exc:
        launcher.start_with_observer(HarnessLaunchSpec("pi", "agent"), observer)
    assert exc.value.code == codes.INTERACTIVE_KEY_CONNECTION_UNSUPPORTED
    connector.assert_not_called()
    observer.assert_not_called()


@pytest.mark.parametrize("harness", ["claude", "pi", "codex", "agy"])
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
        python_delivery_gate=python_worker_delivery_gate)

    process = launcher.start(HarnessLaunchSpec(harness, "agent"))

    received = (connector.call_args.args[2].environment.for_exec() if with_resolution
                else connector.call_args.args[3])
    assert received == ({} if passed is None else {name: passed})
    assert ("synthetic-secret" in caplog.text) is False
    assert (name in caplog.text) is refused
    if refused:
        assert process.startup_warnings == (
            "earlier",
            f"{name} was not passed to the Agent, because it contains ://, @, ?, # or a line break and may carry a password.",)
