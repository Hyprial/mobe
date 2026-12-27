# Decision record (test_hc_socket_paths, 2026-12-24):
# - Pins byte-for-byte POSIX behavior for hc_core_socket_path,
#   validate_hc_socket_paths, preflight.check_member, and
#   MemberTerminalConnector member relay endpoint paths.
# - Covers Windows per-home named-pipe selection in hc_core_socket_path via
#   hc_session_name, hc holder pipe length budget (<= 256), and keeping the
#   member carrier relay file under hc_core_root on all platforms.
# - Covers the preflight on a named pipe: no Path.exists(), no liveness probe,
#   and "no member" only when neither the core nor a holder has a pipe. Each
#   refusal names its case; on POSIX the text stays the general one.
# - The implicit home (no argument) is ".mobe" in the account home and does not
#   follow MOBE_HOME. The test sets both, so a change of that source shows.
# - Literal POSIX paths go through _in_host_form: unchanged on POSIX, and with
#   the separator of Path on Windows, where this file runs too.
# - _RecordedProcess stands in for MemberProcess. Like it, it compares and
#   hashes by identity, because the connector keeps its processes in a set.
"""POSIX parity and Windows named-pipe tests for private ``hc`` endpoints."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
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
    ForeignLocalIpcOwnerError,
    HarnessLaunchSpec,
    hc_core_root,
    hc_core_socket_path,
    hc_holder_pipe_present,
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


class _RecordedProcess:
    def __init__(self, endpoint: Path) -> None:
        self.endpoint = endpoint
        self.launch_binding: object | None = None
        self.bind_calls = 0

    def bind_if_confirmed(self) -> None:
        self.bind_calls += 1

    def detach(self) -> None:
        raise AssertionError("a launch that succeeds must not detach its process")


def _in_host_form(posix_text: str) -> str:
    return posix_text.replace("/", os.sep)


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

    def fake_member_process(*args: object) -> _RecordedProcess:
        endpoint = args[7]
        assert isinstance(endpoint, Path)
        captured["process"] = endpoint
        return _RecordedProcess(endpoint)

    monkeypatch.setattr(connector_module, "uuid4", lambda: fixed_launch_id)
    monkeypatch.setattr(
        connector_module, "_launch_digest", lambda *_args, **_kwargs: "digest-1"
    )
    monkeypatch.setattr(connector_module, "prepare_launch", fake_prepare_launch)
    monkeypatch.setattr(connector_module, "MemberProcess", fake_member_process)
    process = connector(spec, channel, None, {})
    assert isinstance(process, _RecordedProcess)
    assert process.endpoint == captured["process"]
    assert process.bind_calls == 1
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
    literal = str(resolved) + _in_host_form("/state/hc/core/hc.sock")
    assert str(actual) == literal
    assert os.fsencode(actual) == os.fsencode(literal)

    account = short_home / "account"
    monkeypatch.setenv("HOME", str(account))
    monkeypatch.setenv("USERPROFILE", str(account))
    monkeypatch.setenv("MOBE_HOME", str(short_home / "selected"))
    implicit = str(resolved) + _in_host_form("/account/.mobe/state/hc/core/hc.sock")
    assert os.fsencode(hc_core_socket_path()) == os.fsencode(implicit)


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
        str(resolved) + _in_host_form("/state/hc/core/hc.sock")
    ).encode("utf-8")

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

    endpoint = hc_core_socket_path(short_home)
    endpoint.parent.mkdir(parents=True, exist_ok=True)
    endpoint.touch()
    live = SimpleNamespace(
        state="live",
        labels=member_terminal_labels("agent-1", "editor", "tui", "digest"),
    )
    monkeypatch.setattr(preflight, "probe_socket_alive", lambda _path: True)
    monkeypatch.setattr(
        preflight,
        "HcClient",
        lambda path: calls.append(path)
        or SimpleNamespace(terminal_list=lambda **_kw: (live,)),
    )
    with pytest.raises(DaemonRequestError) as finishing:
        preflight.check_member(app, agent, spec, ())
    assert finishing.value.code == ipc_errors.TERMINAL_STILL_FINISHING
    assert calls == [endpoint]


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
    assert os.fsencode(prepare_ep) == os.fsencode(
        str(short_home.resolve())
        + _in_host_form("/state/hc/core/m-0123456789abcdef0123")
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


_AGENT = SimpleNamespace(agent_id="agent-1", actor="worker", entity_token="tok")
_INTERACTIVE = HarnessLaunchSpec("pi", "worker", False, member="editor")
_HEADLESS = HarnessLaunchSpec("pi", "worker", True, member="editor")
_MISSING = FileNotFoundError(2, "named pipe not found")
_FOREIGN = ForeignLocalIpcOwnerError(13, "named pipe server belongs to another user")
_DENIED = PermissionError(13, "named pipe access denied")
_BUSY = TimeoutError("named pipe connect timed out")


@pytest.fixture
def named_pipe(short_home: Path, monkeypatch: pytest.MonkeyPatch) -> _ForbidExistsPipePath:
    pipe = _ForbidExistsPipePath(f"\\\\.\\pipe\\hc-{hc_session_name(short_home)}.sock")
    monkeypatch.setattr(environment_module, "local_ipc_path_limit", lambda: None)
    monkeypatch.setattr(preflight, "hc_core_socket_path", lambda _home: pipe)
    monkeypatch.setattr(environment_module, "hc_core_socket_path", lambda _home: pipe)

    def no_probe(_path: Path) -> bool:
        raise AssertionError("the liveness probe must not decide for a named pipe")

    monkeypatch.setattr(preflight, "probe_socket_alive", no_probe)
    return pipe


def _answer(
    monkeypatch: pytest.MonkeyPatch,
    outcome: OSError | tuple[object, ...],
    *,
    holder: bool | OSError = False,
) -> list[Path]:
    searched: list[Path] = []

    def terminal_list(**_kwargs: object) -> tuple[object, ...]:
        if isinstance(outcome, OSError):
            raise HcTransportError(str(outcome)) from outcome
        return outcome

    def holder_present(pipe: Path) -> bool:
        searched.append(pipe)
        if isinstance(holder, OSError):
            raise holder
        return holder

    monkeypatch.setattr(
        preflight, "HcClient", lambda _path: SimpleNamespace(terminal_list=terminal_list)
    )
    monkeypatch.setattr(preflight, "hc_holder_pipe_present", holder_present)
    return searched


@pytest.mark.parametrize(
    ("spec", "previous"),
    [
        pytest.param(_INTERACTIVE, (), id="interactive"),
        pytest.param(_HEADLESS, (), id="headless-no-row"),
        pytest.param(_HEADLESS, (_HEADLESS,), id="headless-after-headless"),
        pytest.param(_HEADLESS, (_INTERACTIVE,), id="headless-after-interactive"),
    ],
)
def test_windows_missing_core_pipe_means_no_member_only_without_a_holder(
    short_home: Path,
    named_pipe: Path,
    monkeypatch: pytest.MonkeyPatch,
    spec: HarnessLaunchSpec,
    previous: tuple[HarnessLaunchSpec, ...],
) -> None:
    app = _preflight_app(short_home)
    assert _answer(monkeypatch, _MISSING) == []
    preflight.check_member(app, _AGENT, spec, previous)

    searched = _answer(monkeypatch, _MISSING, holder=True)
    with pytest.raises(DaemonRequestError) as crashed:
        preflight.check_member(app, _AGENT, spec, previous)
    assert crashed.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
    assert "main process" in str(crashed.value) and "still running" in str(crashed.value)
    assert searched == [named_pipe]

    _answer(monkeypatch, _MISSING, holder=OSError("directory unreadable"))
    with pytest.raises(DaemonRequestError) as unknown:
        preflight.check_member(app, _AGENT, spec, previous)
    assert unknown.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
    assert str(unknown.value) == "The private terminal host is unavailable."


@pytest.mark.parametrize(
    ("cause", "told"),
    [
        (_BUSY, ("does not answer in time",)),
        (_DENIED, ("administrator rights", "another account")),
        (ConnectionResetError("reset"), ("The private terminal host is unavailable.",)),
    ],
    ids=["busy", "denied", "other"],
)
@pytest.mark.parametrize(
    ("spec", "previous"),
    [(_INTERACTIVE, ()), (_HEADLESS, ()), (_HEADLESS, (_INTERACTIVE,))],
    ids=["interactive", "headless", "headless-after-interactive"],
)
def test_windows_busy_or_denied_core_pipe_refuses_every_start(
    short_home: Path,
    named_pipe: Path,
    monkeypatch: pytest.MonkeyPatch,
    spec: HarnessLaunchSpec,
    previous: tuple[HarnessLaunchSpec, ...],
    cause: OSError,
    told: tuple[str, ...],
) -> None:
    searched = _answer(monkeypatch, cause)
    with pytest.raises(DaemonRequestError) as unavailable:
        preflight.check_member(_preflight_app(short_home), _AGENT, spec, previous)
    assert unavailable.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
    assert all(part in str(unavailable.value) for part in told)
    assert searched == []


def test_windows_core_pipe_of_another_user_passes_only_headless_without_a_holder(
    short_home: Path, named_pipe: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _preflight_app(short_home)
    _answer(monkeypatch, _FOREIGN)
    preflight.check_member(app, _AGENT, _HEADLESS, ())
    preflight.check_member(app, _AGENT, _HEADLESS, (_HEADLESS,))
    for spec, previous in ((_INTERACTIVE, ()), (_HEADLESS, (_INTERACTIVE,))):
        with pytest.raises(DaemonRequestError) as refused:
            preflight.check_member(app, _AGENT, spec, previous)
        assert refused.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
        assert str(refused.value).startswith("Another account on this computer")
        assert str(named_pipe) in str(refused.value)
    _answer(monkeypatch, _FOREIGN, holder=True)
    with pytest.raises(DaemonRequestError) as held:
        preflight.check_member(app, _AGENT, _HEADLESS, ())
    assert held.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
    assert str(held.value).startswith("Another account on this computer")


@pytest.mark.parametrize("spec", [_INTERACTIVE, _HEADLESS], ids=["interactive", "headless"])
def test_windows_live_terminal_refuses_the_start(
    short_home: Path,
    named_pipe: Path,
    monkeypatch: pytest.MonkeyPatch,
    spec: HarnessLaunchSpec,
) -> None:
    live = SimpleNamespace(
        state="live",
        labels=member_terminal_labels("agent-1", "editor", "tui", "digest"),
    )
    _answer(monkeypatch, (live,))
    with pytest.raises(DaemonRequestError) as finishing:
        preflight.check_member(_preflight_app(short_home), _AGENT, spec, ())
    assert finishing.value.code == ipc_errors.TERMINAL_STILL_FINISHING

    running = HarnessLaunchSpec("pi", "worker", False, member="editor", status="running")
    with pytest.raises(DaemonRequestError) as already_running:
        preflight.check_member(
            _preflight_app(short_home, desired_rows=(running,)), _AGENT, spec, (running,)
        )
    assert already_running.value.code == "AGENT_ALREADY_RUNNING"


@pytest.mark.parametrize(
    ("leaves", "present"),
    [
        pytest.param(["lsass", "hc-mobe-0123456789ab.sock"], False, id="core-only"),
        pytest.param(["hc-mobe-0123456789ab.holder.deadbeef.sock"], True, id="holder"),
        pytest.param(["HC-Mobe-0123456789AB.Holder.DEADBEEF.Sock"], True, id="case"),
        pytest.param(["hc-mobe-0123456789ab.holder.sock"], True, id="oldest-name"),
        pytest.param(["hc-mobe-0123456789ab.holder." + "a" * 32 + ".sock"], True, id="old-id"),
        pytest.param(["hc-mobe-ffffffffffff.holder.deadbeef.sock"], False, id="other-home"),
        pytest.param(["hc-mobe-0123456789ab.holder.deadbeef.tmp"], False, id="other-suffix"),
    ],
)
def test_holder_pipe_search_matches_only_this_session(
    monkeypatch: pytest.MonkeyPatch, leaves: list[str], present: bool
) -> None:
    listed: list[object] = []
    monkeypatch.setattr(
        process_ports,
        "os",
        SimpleNamespace(listdir=lambda path: listed.append(path) or list(leaves)),
    )
    assert hc_holder_pipe_present(Path(r"\\.\pipe\hc-mobe-0123456789ab.sock")) is present
    assert listed == ["\\\\.\\pipe\\"]


def test_holder_pipe_search_never_turns_a_failure_into_absence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipe = Path(r"\\.\pipe\hc-mobe-0123456789ab.sock")

    def unreadable(_path: object) -> list[str]:
        raise PermissionError(13, "denied")

    for listdir in (unreadable, lambda _path: []):
        monkeypatch.setattr(process_ports, "os", SimpleNamespace(listdir=listdir))
        with pytest.raises(OSError):
            hc_holder_pipe_present(pipe)
    with pytest.raises(ValueError):
        hc_holder_pipe_present(Path("state/hc/core/hc.sock"))


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="POSIX AF_UNIX test")
def test_posix_stale_socket_file_keeps_its_two_answers(
    short_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint = hc_core_socket_path(short_home)
    endpoint.parent.mkdir(parents=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as crashed_core:
        crashed_core.bind(str(endpoint))
    assert endpoint.exists()
    app = _preflight_app(short_home)
    for spec, previous in ((_HEADLESS, ()), (_INTERACTIVE, ())):
        preflight.check_member(app, _AGENT, spec, previous)
    with pytest.raises(DaemonRequestError) as refused:
        preflight.check_member(app, _AGENT, _HEADLESS, (_INTERACTIVE,))
    assert refused.value.code == ipc_errors.TERMINAL_HOST_UNAVAILABLE
    assert str(refused.value) == "The private terminal host is unavailable."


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
