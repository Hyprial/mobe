# Decision record (test_hc_socket_paths, 2026-12-24):
# - Pins byte-for-byte POSIX behavior for hc_core_socket_path,
#   validate_hc_socket_paths, preflight.check_member, and
#   MemberTerminalConnector member relay endpoint paths.
# - Covers Windows per-home named-pipe selection in hc_core_socket_path via
#   hc_session_name, hc holder pipe length budget (<= 256), preflight named-pipe
#   probing without calling Path.exists(), and keeping the member carrier relay
#   file under hc_core_root on all platforms.
"""POSIX parity and Windows named-pipe tests for private ``hc`` endpoints."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
from uuid import UUID

import pytest

from mobe.core.app.application.actors.agent_start import preflight
from mobe.core.app.terminals import HcTransportError
from mobe.core.app.terminals import connector as connector_module
from mobe.core.app.terminals.connector import MemberTerminalConnector
from mobe.core.app.terminals.supervisor import environment as environment_module
from mobe.core.app.terminals.supervisor.environment import (
    HcSocketPathTooLongError,
    build_private_hc_environment,
    validate_hc_socket_paths,
)
from mobe.core.app.terminals.supervisor.naming import member_terminal_labels
from mobe.core.runtime.ports import MemberTerminalKey, ObservedTerminal, TerminalEvidence
from mobe.kernel import (
    DaemonRequestError,
    HarnessLaunchSpec,
    hc_core_root,
    hc_core_socket_path,
    hc_session_name,
    ipc_errors,
)
from mobe.kernel.impl.manysys.process import ports as process_ports
from tests.support.runtime._tmp import mobe_test_tmp_root


class _ForbidExistsPipePath(type(Path())):
    def exists(self, *, follow_symlinks: bool = True) -> bool:
        raise AssertionError("Path.exists() must not be called on a Windows named pipe")


class _FakeSupervisor:
    def __init__(self) -> None:
        self.rows: tuple[ObservedTerminal, ...] = ()
        self.launches: list[tuple[tuple[str, ...], dict[str, object]]] = []

    def ensure_running(self) -> _FakeSupervisor:
        return self

    def member_snapshot(self, key: MemberTerminalKey) -> tuple[ObservedTerminal, ...]:
        return tuple(row for row in self.rows if row.key == key)

    def ensure_running_and_run_terminal(
        self, argv: tuple[str, ...], **kwargs: object
    ) -> SimpleNamespace:
        self.launches.append((argv, kwargs))
        key = MemberTerminalKey(
            str(kwargs["agent_id"]), str(kwargs["member"]), str(kwargs["role"])
        )
        launch_id = kwargs["launch_id"]
        assert isinstance(launch_id, UUID)
        row = ObservedTerminal(
            key,
            str(len(self.launches)),
            TerminalEvidence.LIVE,
            str(kwargs["spec_digest"]),
            "core-1",
            launch_id.hex,
            process_pid=os.getpid(),
        )
        self.rows = (*self.rows, row)
        return SimpleNamespace(address=row.ref)

    def stop_member_terminal(
        self, row: ObservedTerminal, *, ended_only: bool = False
    ) -> None:
        self.rows = tuple(item for item in self.rows if item != row)


@pytest.fixture
def short_home() -> Path:
    root = Path(tempfile.mkdtemp(prefix="hc-", dir=mobe_test_tmp_root()))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _preflight_app(
    home: Path,
    *,
    desired_rows: tuple[HarnessLaunchSpec, ...] = (),
) -> SimpleNamespace:
    return SimpleNamespace(
        mobe_home=home,
        _harnesses=None,
        _agent_registry=SimpleNamespace(
            secret_inventory=lambda _actor: (),
            home_enabled=False,
        ),
        desired_state=SimpleNamespace(
            load=lambda: SimpleNamespace(harnesses=desired_rows)
        ),
    )


def _capture_connector_relay_endpoint(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    fixed_launch_id = UUID("0123456789abcdef0123456789abcdef")
    captured: dict[str, Path] = {}
    app = SimpleNamespace(
        mobe_home=home,
        state_dir=home / "state",
        epoch="epoch-1",
        agents=SimpleNamespace(
            require=lambda _name: SimpleNamespace(agent_id="agent-1", is_main=False)
        ),
        desired_state=SimpleNamespace(
            load=lambda: SimpleNamespace(
                harnesses=(),
                lifecycle_resources=(
                    SimpleNamespace(
                        domain="harness",
                        active=True,
                        resource_key="harness:claude:editor",
                        resource_token="tok-1",
                    ),
                ),
                lifecycle_receipts=(),
            )
        ),
    )
    supervisor = _FakeSupervisor()
    connector = MemberTerminalConnector(
        app,
        inbox=None,
        drain_member_turns=lambda: None,
        supervisor_for=lambda _app: supervisor,
    )
    spec = HarnessLaunchSpec(
        "claude",
        "worker",
        False,
        member="editor",
        cwd=str(home),
        command=(str(home / "claude"),),
    )
    channel = SimpleNamespace(session_ref="sess-1", runtime_context=None)

    def fake_prepare_launch(*_args: object, **kwargs: object) -> SimpleNamespace:
        endpoint = kwargs["endpoint"]
        assert isinstance(endpoint, Path)
        captured["prepare"] = endpoint
        return SimpleNamespace(
            argv=("claude",),
            environment={},
            cleanup=lambda: None,
        )

    def fake_member_process(*args: object) -> SimpleNamespace:
        endpoint = args[7]
        assert isinstance(endpoint, Path)
        captured["process"] = endpoint
        return SimpleNamespace(
            launch_binding=None,
            bind_if_confirmed=lambda: None,
            detach=lambda: None,
        )

    monkeypatch.setattr(connector_module, "uuid4", lambda: fixed_launch_id)
    monkeypatch.setattr(
        connector_module, "_launch_digest", lambda *_args, **_kwargs: "digest-1"
    )
    monkeypatch.setattr(connector_module, "prepare_launch", fake_prepare_launch)
    monkeypatch.setattr(connector_module, "MemberProcess", fake_member_process)
    connector(spec, channel, None, {})
    return captured["prepare"], captured["process"]


@pytest.mark.parametrize("platform_name", ["linux", "darwin"])
def test_posix_hc_core_socket_path_bytes_are_unchanged(
    short_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform_name: str,
) -> None:
    monkeypatch.setattr(process_ports.sys, "platform", platform_name)
    resolved = short_home.resolve()
    expected = resolved / "state" / "hc" / "core" / "hc.sock"
    actual = hc_core_socket_path(short_home)
    assert actual == expected
    assert str(actual) == f"{resolved}/state/hc/core/hc.sock"
    assert os.fsencode(actual) == os.fsencode(resolved) + b"/state/hc/core/hc.sock"

    monkeypatch.setenv("MOBE_HOME", str(short_home))
    assert os.fsencode(hc_core_socket_path()) == os.fsencode(expected)


def test_posix_validate_hc_socket_paths_and_environment_bytes_are_unchanged(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_ports.sys, "platform", "linux")
    resolved = short_home.resolve()
    expected_socket = resolved / "state" / "hc" / "core" / "hc.sock"
    expected_holder = resolved / "state" / "hc" / "core" / "hc.holder.deadbeef.sock"
    holder_len = len(os.fsencode(expected_holder))

    monkeypatch.setattr(
        environment_module, "local_ipc_path_limit", lambda: holder_len
    )
    private = build_private_hc_environment(
        short_home, {"HOME": "/host", "PATH": "/bin"}
    )
    assert private["HC_SOCKET"] == str(expected_socket)
    assert private["HC_SOCKET"].encode("utf-8") == (
        str(resolved).encode("utf-8") + b"/state/hc/core/hc.sock"
    )

    validate_hc_socket_paths(short_home, path_limit=holder_len)
    with pytest.raises(HcSocketPathTooLongError) as failure:
        validate_hc_socket_paths(short_home, path_limit=holder_len - 1)
    assert str(failure.value) == (
        f"hc holder socket path is {holder_len} bytes, limit is {holder_len - 1}"
    )


def test_posix_preflight_check_member_uses_filesystem_socket_existence(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_ports.sys, "platform", "linux")
    monkeypatch.setattr(
        environment_module, "local_ipc_path_limit", lambda: 256
    )
    agent = SimpleNamespace(agent_id="agent-1", actor="worker", entity_token="tok")
    spec = HarnessLaunchSpec("pi", "worker", False, member="editor")
    app = _preflight_app(short_home)

    calls: list[Path] = []
    monkeypatch.setattr(
        preflight,
        "HcClient",
        lambda path: calls.append(path)
        or SimpleNamespace(terminal_list=lambda **_kw: ()),
    )
    preflight.check_member(app, agent, spec, ())
    assert calls == []

    socket = hc_core_socket_path(short_home)
    socket.parent.mkdir(parents=True, exist_ok=True)
    socket.touch()
    live = SimpleNamespace(
        state="live",
        labels=member_terminal_labels("agent-1", "editor", "tui", "digest"),
    )
    monkeypatch.setattr(
        preflight,
        "HcClient",
        lambda path: calls.append(path)
        or SimpleNamespace(terminal_list=lambda **_kw: (live,)),
    )
    with pytest.raises(DaemonRequestError) as finishing:
        preflight.check_member(app, agent, spec, ())
    assert finishing.value.code == ipc_errors.TERMINAL_STILL_FINISHING
    assert calls == [socket]


def test_posix_member_connector_relay_endpoint_bytes_are_unchanged(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_ports.sys, "platform", "linux")
    prepare_ep, process_ep = _capture_connector_relay_endpoint(
        short_home, monkeypatch
    )
    expected = short_home.resolve() / "state" / "hc" / "core" / "m-0123456789abcdef0123"
    assert prepare_ep == expected
    assert process_ep == expected
    assert os.fsencode(prepare_ep) == (
        os.fsencode(short_home.resolve()) + b"/state/hc/core/m-0123456789abcdef0123"
    )


def test_windows_hc_core_socket_path_is_unique_per_home_and_within_holder_limit(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_ports.sys, "platform", "win32")
    first = short_home / "first"
    second = short_home / "second"
    deep = short_home.joinpath(*(["segment-abcdefgh"] * 18))
    first.mkdir()
    second.mkdir()
    deep.mkdir(parents=True)
    assert len(str(deep.resolve())) > 256

    first_pipe = hc_core_socket_path(first)
    second_pipe = hc_core_socket_path(second)
    deep_pipe = hc_core_socket_path(deep)

    assert str(first_pipe) == f"\\\\.\\pipe\\hc-{hc_session_name(first)}.sock"
    assert first_pipe == hc_core_socket_path(Path(str(first) + "/"))
    assert first_pipe != second_pipe
    assert first_pipe != deep_pipe

    for candidate, pipe in ((first, first_pipe), (second, second_pipe), (deep, deep_pipe)):
        session = hc_session_name(candidate)
        holder_base = pipe.with_suffix(".holder.sock")
        holder_instance = pipe.with_suffix(".holder.deadbeef.sock")
        assert str(holder_base) == f"\\\\.\\pipe\\hc-{session}.holder.sock"
        assert str(holder_instance) == f"\\\\.\\pipe\\hc-{session}.holder.deadbeef.sock"
        assert len(os.fsencode(pipe)) == 34
        assert len(os.fsencode(holder_base)) == 41
        assert len(os.fsencode(holder_instance)) == 50
        assert max(len(os.fsencode(pipe)), len(os.fsencode(holder_instance))) <= 256


def test_windows_validate_hc_socket_paths_enforces_pipe_holder_budget(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_ports.sys, "platform", "win32")
    monkeypatch.setattr(environment_module, "local_ipc_path_limit", lambda: None)
    deep = short_home.joinpath(*(["segment-abcdefgh"] * 18))
    deep.mkdir(parents=True)

    private = build_private_hc_environment(deep, {"PATH": "C:\\Windows\\System32"})
    assert private["HC_SESSION"] == hc_session_name(deep)
    assert private["HC_SOCKET"] == f"\\\\.\\pipe\\hc-{hc_session_name(deep)}.sock"

    validate_hc_socket_paths(deep, path_limit=50)
    with pytest.raises(HcSocketPathTooLongError) as tight_failure:
        validate_hc_socket_paths(deep, path_limit=49)
    assert str(tight_failure.value) == "hc holder socket path is 50 bytes, limit is 49"

    oversized = Path("\\\\.\\pipe\\" + ("x" * 235) + ".sock")
    monkeypatch.setattr(
        environment_module, "hc_core_socket_path", lambda _home: oversized
    )
    with pytest.raises(HcSocketPathTooLongError) as default_limit_failure:
        validate_hc_socket_paths(short_home)
    assert "limit is 256" in str(default_limit_failure.value)


def test_windows_preflight_check_member_never_calls_exists_on_named_pipe(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(environment_module, "local_ipc_path_limit", lambda: None)
    pipe = _ForbidExistsPipePath(
        f"\\\\.\\pipe\\hc-{hc_session_name(short_home)}.sock"
    )
    monkeypatch.setattr(preflight, "hc_core_socket_path", lambda _home: pipe)
    monkeypatch.setattr(
        environment_module, "hc_core_socket_path", lambda _home: pipe
    )
    agent = SimpleNamespace(agent_id="agent-1", actor="worker", entity_token="tok")
    interactive_spec = HarnessLaunchSpec("pi", "worker", False, member="editor")
    headless_spec = HarnessLaunchSpec("pi", "worker", True, member="editor")

    def missing_pipe_client(_path: Path) -> SimpleNamespace:
        def fail(**_kwargs: object) -> tuple[object, ...]:
            raise HcTransportError("named pipe not found") from FileNotFoundError(
                2, "named pipe not found"
            )

        return SimpleNamespace(terminal_list=fail)

    monkeypatch.setattr(preflight, "HcClient", missing_pipe_client)
    preflight.check_member(_preflight_app(short_home), agent, interactive_spec, ())
    preflight.check_member(
        _preflight_app(short_home),
        agent,
        headless_spec,
        (interactive_spec,),
    )

    probes: list[Path] = []
    client_calls: list[Path] = []
    monkeypatch.setattr(
        preflight,
        "probe_socket_alive",
        lambda path: probes.append(path) or False,
    )
    monkeypatch.setattr(
        preflight,
        "HcClient",
        lambda path: client_calls.append(path)
        or SimpleNamespace(terminal_list=lambda **_kw: ()),
    )
    preflight.check_member(_preflight_app(short_home), agent, headless_spec, ())
    assert probes == [pipe]
    assert client_calls == []

    def denied_pipe_client(_path: Path) -> SimpleNamespace:
        def fail(**_kwargs: object) -> tuple[object, ...]:
            raise HcTransportError("access denied") from PermissionError(
                13, "named pipe server belongs to another user"
            )

        return SimpleNamespace(terminal_list=fail)

    monkeypatch.setattr(preflight, "HcClient", denied_pipe_client)
    with pytest.raises(DaemonRequestError) as unavailable:
        preflight.check_member(_preflight_app(short_home), agent, interactive_spec, ())
    assert unavailable.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE

    live = SimpleNamespace(
        state="live",
        labels=member_terminal_labels("agent-1", "editor", "tui", "digest"),
    )
    monkeypatch.setattr(
        preflight,
        "HcClient",
        lambda _path: SimpleNamespace(terminal_list=lambda **_kw: (live,)),
    )
    with pytest.raises(DaemonRequestError) as finishing:
        preflight.check_member(_preflight_app(short_home), agent, interactive_spec, ())
    assert finishing.value.code == ipc_errors.TERMINAL_STILL_FINISHING

    running_row = HarnessLaunchSpec(
        "pi", "worker", False, member="editor", status="running"
    )
    with pytest.raises(DaemonRequestError) as already_running:
        preflight.check_member(
            _preflight_app(short_home, desired_rows=(running_row,)),
            agent,
            interactive_spec,
            (running_row,),
        )
    assert already_running.value.code == "AGENT_ALREADY_RUNNING"


def test_windows_member_connector_relay_endpoint_stays_under_core_root(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process_ports.sys, "platform", "win32")
    assert str(hc_core_socket_path(short_home)).startswith("\\\\.\\pipe\\")
    prepare_ep, process_ep = _capture_connector_relay_endpoint(
        short_home, monkeypatch
    )
    expected = hc_core_root(short_home) / "m-0123456789abcdef0123"
    assert prepare_ep == expected
    assert process_ep == expected
    assert prepare_ep.parent == hc_core_root(short_home)
    assert not str(prepare_ep).lower().startswith("\\\\.\\pipe")
