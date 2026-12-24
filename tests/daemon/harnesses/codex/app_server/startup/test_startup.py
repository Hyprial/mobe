from __future__ import annotations
from mobe.core.app.application.wiring.delivery_hooks import python_worker_delivery_gate
from mobe.core.app.actor_custody import standalone_actor_host_registry

import asyncio
import inspect
import os
import signal
import subprocess
import threading
from pathlib import Path
import pytest
from mobe.core.runtime.harness import HarnessLauncher, is_streaming_spec
from mobe.core.edge.adapters.harness.codex import (
    APP_SERVER_STARTUP_MARGIN_SECONDS,
    APP_SERVER_STARTUP_TIMEOUT_SECONDS_DEFAULT,
    REQUEST_TIMEOUT_SECONDS_DEFAULT,
    THREAD_START_TIMEOUT_SECONDS_DEFAULT,
    MOBE_MCP_SERVER_NAME,
    _sandbox_writable_roots_config,
    _server_request_response,
    _worker_channel_config,
    CodexAgentHomeError,
    CodexInteractiveAppServer,
    _OwnedProcessGroup,
    _darwin_group_has_live_members,
    _linux_group_has_live_members,
    _parse_linux_process_stat,
    _process_birth_identity,
)
from mobe.core.runtime.harness.streaming import StreamingTurnProcess

from ..support import (
    _elicitation,
    _git_repo,
    assert_owned_group_gone,
    spawn_owned_group,
    spec,
)


def test_register_identity_failure_cleans_group_not_only_leader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = _OwnedProcessGroup()
    leader, child_pid = spawn_owned_group(tmp_path)
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._process_birth_identity", lambda _pid: None
    )
    try:
        with pytest.raises(ConnectionError, match="identity"):
            owner.register(leader.pid)
        assert_owned_group_gone(leader, child_pid)
        assert owner.stopped()
    finally:
        killpg = getattr(os, "killpg", None)
        try:
            if killpg is None:
                leader.kill()
            else:
                killpg(leader.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        except ProcessLookupError:
            pass


def test_linux_zombie_only_group_is_not_reported_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.sys.platform", "linux")
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.os.killpg", lambda *_args: None)
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._linux_group_has_live_members", lambda _pid: False
    )

    assert not _OwnedProcessGroup._group_has_live_members(4242)


def test_linux_process_stat_parser_handles_spaces_and_closing_parenthesis() -> None:
    fields = ["Z", "1", "4242", *("0" for _ in range(16)), "98765"]

    assert _parse_linux_process_stat(
        f"123 (codex ) tool) {' '.join(fields)}"
    ) == ("Z", 4242, "98765")


def test_linux_process_scan_distinguishes_zombie_only_and_live_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stats = {
        Path("/proc/101/stat"): "101 (zombie) Z 1 4242 "
        + " ".join("0" for _ in range(17)),
        Path("/proc/102/stat"): "102 (worker) S 1 4242 "
        + " ".join("0" for _ in range(17)),
        Path("/proc/103/stat"): "103 (unrelated) R 1 9999 "
        + " ".join("0" for _ in range(17)),
    }
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda _path: iter(path.parent for path in stats),
    )
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda path, **_kwargs: stats[path],
    )

    assert _linux_group_has_live_members(4242)
    del stats[Path("/proc/102/stat")]
    assert not _linux_group_has_live_members(4242)


def test_linux_unreadable_proc_entry_makes_group_liveness_indeterminate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "iterdir", lambda _path: iter((Path("/proc/123"),)))
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError()),
    )

    assert _linux_group_has_live_members(4242) is None


def test_linux_unreadable_group_members_fail_safe_as_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.sys.platform", "linux")
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.os.killpg", lambda *_args: None)
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._linux_group_has_live_members", lambda _pid: None
    )

    assert _OwnedProcessGroup._group_has_live_members(4242)


def test_darwin_process_scan_distinguishes_zombie_only_and_live_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcomes = iter(
        (
            subprocess.CompletedProcess(
                args=[], returncode=0, stdout="Z 4242\nS 9999\n", stderr=""
            ),
            subprocess.CompletedProcess(
                args=[], returncode=0, stdout="Z 4242\nR+ 4242\n", stderr=""
            ),
        )
    )
    monkeypatch.setattr(
        "mobe.kernel.impl.manysys.process.owned_process.subprocess.run", lambda *_args, **_kwargs: next(outcomes)
    )

    assert not _darwin_group_has_live_members(4242)
    assert _darwin_group_has_live_members(4242)


def test_darwin_unreadable_group_members_fail_safe_as_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.sys.platform", "darwin")
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.os.killpg", lambda *_args: None)
    monkeypatch.setattr(
        "mobe.core.edge.adapters.harness.codex.process._darwin_group_has_live_members", lambda _pid: None
    )

    assert _OwnedProcessGroup._group_has_live_members(4242)


def test_linux_birth_identity_fails_safe_when_proc_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.sys.platform", "linux")
    monkeypatch.setattr(
        Path, "read_text", lambda *_a, **_k: (_ for _ in ()).throw(OSError())
    )
    monkeypatch.setattr(
       "mobe.kernel.impl.manysys.process.owned_process.subprocess.run",
       lambda *_a, **_k: pytest.fail("Linux identity must not fall back to ps"),
    )

    assert _process_birth_identity(4242) is None


def test_macos_birth_identity_fails_safe_when_ps_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("mobe.core.edge.adapters.harness.codex.process.sys.platform", "darwin")
    monkeypatch.setattr(
       "mobe.kernel.impl.manysys.process.owned_process.subprocess.run",
       lambda *_a, **_k: (_ for _ in ()).throw(subprocess.TimeoutExpired("ps", 1)),
    )

    assert _process_birth_identity(4242) is None


@pytest.mark.parametrize(
    ("sandbox", "granted"),
    [
        ("workspace-write", True),
        ("read-only", False),
        ("danger-full-access", False),
        (None, True),
    ],
)
def test_sandbox_writable_roots_only_for_workspace_write(
    tmp_path: Path, sandbox: str | None, granted: bool
) -> None:
    repo = _git_repo(tmp_path / "clone")
    execution: dict[str, object] = {}
    if sandbox is not None:
        execution["sandbox"] = sandbox
    config = _sandbox_writable_roots_config(repo, execution)
    if not granted:
        assert config is None
        return
    assert config == {
        "sandbox_workspace_write": {
            "writable_roots": [str((repo / ".git").resolve())]
        }
    }


def test_sandbox_writable_roots_grant_future_git_for_empty_workspace_write(
    tmp_path: Path,
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _sandbox_writable_roots_config(
        plain, {"sandbox": "workspace-write"}
    ) == {
        "sandbox_workspace_write": {
            "writable_roots": [str(plain / ".git")]
        }
    }


@pytest.mark.parametrize("sandbox", ["read-only", "danger-full-access"])
def test_empty_cwd_gets_no_git_grant_outside_workspace_write(
    tmp_path: Path, sandbox: str,
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _sandbox_writable_roots_config(plain, {"sandbox": sandbox}) is None


def test_default_launcher_gives_headless_codex_an_app_server_process() -> None:
    launched = []

    class FakeAppServerProcess:
        running = True

        def wait_ready(self, *, timeout: float | None = None) -> bool:
            return True

        def stop(self) -> None:
            self.running = False

    process = FakeAppServerProcess()
    launcher = HarnessLauncher(
        codex_app_server_factory=lambda launch: launched.append(launch) or process, 
    python_delivery_gate=python_worker_delivery_gate)
    launch = spec(args=("--model", "gpt-5.6-codex"))

    assert is_streaming_spec(launch)
    assert launcher.start(launch) is process
    assert launched == [launch]


def test_launcher_fails_loudly_when_app_server_never_becomes_ready() -> None:
    class UnreadyAppServerProcess:
        running = True
        last_error = "Codex authentication failed"

        def wait_ready(self, *, timeout: float | None = None) -> bool:
            return False

        def stop(self) -> None:
            self.running = False

    process = UnreadyAppServerProcess()
    launcher = HarnessLauncher(
        codex_app_server_factory=lambda _launch: process,
        python_delivery_gate=python_worker_delivery_gate)

    with pytest.raises(Exception, match="authentication failed"):
        launcher.start(spec())
    assert process.running is False


def test_codex_client_configuration_error_fails_start_once_and_is_logged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0
    backoffs: list[float] = []
    backoff_started = threading.Event()
    release_backoff = threading.Event()

    async def controlled_backoff(_stop_wakeup: object, delay: float) -> None:
        backoffs.append(delay)
        backoff_started.set()
        await asyncio.to_thread(release_backoff.wait)

    monkeypatch.setattr(
        StreamingTurnProcess, "_wait_for_backoff", staticmethod(controlled_backoff)
    )

    class RecordingLogger:
        def __init__(self) -> None:
            self.entries: list[tuple[str, str, dict[str, object]]] = []

        def error(self, event: str, **fields: object) -> None:
            self.entries.append(("error", event, fields))

    logger = RecordingLogger()

    def refusing_factory():
        nonlocal attempts
        attempts += 1
        raise CodexAgentHomeError("fixture CODEX_HOME is invalid")

    process = StreamingTurnProcess(
        harness="codex",
        label="Codex app-server",
        client_factory=refusing_factory,
        thread_name="codex-permanent-start-test",
        logger=logger,  # type: ignore[arg-type]
        reconnect_delay_seconds=0.25,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert not process.wait_ready(timeout=0.5)
        assert attempts == 1
        assert backoffs == []
        assert process.last_error == "fixture CODEX_HOME is invalid"
        assert logger.entries == [
            (
                "error",
                "worker.start.failed",
                {
                    "harness": "codex",
                    "failure": "fixture CODEX_HOME is invalid",
                },
            )
        ]
    finally:
        release_backoff.set()
        process.stop()


def test_transient_client_construction_error_is_still_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0
    backoffs: list[float] = []

    async def controlled_backoff(_stop_wakeup: object, delay: float) -> None:
        backoffs.append(delay)

    monkeypatch.setattr(
        StreamingTurnProcess, "_wait_for_backoff", staticmethod(controlled_backoff)
    )

    class ReadyClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    def recovering_factory():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("fixture transport is unavailable")
        return ReadyClient()

    process = StreamingTurnProcess(
        harness="codex",
        label="Codex app-server",
        client_factory=recovering_factory,
        thread_name="codex-transient-start-test",
        reconnect_delay_seconds=0.25,
    actor_host_fallback=standalone_actor_host_registry)
    try:
        assert process.wait_ready(timeout=0.5)
        assert attempts == 2
        assert backoffs == [0.25]
        assert process.last_error is None
    finally:
        process.stop()


def test_unattended_client_grants_its_own_mobe_tool_calls() -> None:
    """Card 87dc8276: under -a on-request the approval lands here; -32601
    made codex record "user rejected MCP tool call" and the worker never
    replied natively."""
    answer = _server_request_response(
        7,
        "mcpServer/elicitation/request",
        _elicitation(MOBE_MCP_SERVER_NAME),
    )
    assert answer == {"id": 7, "result": {"action": "accept", "content": {}}}


def test_unattended_client_declines_tool_calls_of_any_other_mcp_server() -> None:
    answer = _server_request_response(
        8, "mcpServer/elicitation/request", _elicitation("probe")
    )
    assert answer == {"id": 8, "result": {"action": "decline"}}


def test_unattended_client_declines_elicitations_that_are_not_tool_call_approvals() -> (
    None
):
    for params in (
        _elicitation(MOBE_MCP_SERVER_NAME, kind="oauth"),
        _elicitation(MOBE_MCP_SERVER_NAME, kind=None),
        None,
    ):
        answer = _server_request_response(9, "mcpServer/elicitation/request", params)
        assert answer == {"id": 9, "result": {"action": "decline"}}, params


@pytest.mark.parametrize(
    "method",
    ["item/commandExecution/requestApproval", "item/fileChange/requestApproval"],
)
def test_unattended_client_declines_v2_command_and_file_approvals(method: str) -> None:
    """Every v2 approval method gets a schema-valid decline, never -32601."""

    answer = _server_request_response(11, method, {"threadId": "t", "turnId": "u"})
    assert answer == {"id": 11, "result": {"decision": "decline"}}


def test_unattended_client_grants_no_permissions_but_answers_the_request() -> None:
    answer = _server_request_response(
        12, "item/permissions/requestApproval", {"threadId": "t", "turnId": "u"}
    )
    assert answer == {"id": 12, "result": {"permissions": {}, "scope": "turn"}}


def test_unattended_client_fails_dynamic_tool_calls_at_the_call() -> None:
    answer = _server_request_response(
        14, "item/tool/call", {"threadId": "t", "turnId": "u", "tool": "probe"}
    )
    assert answer["id"] == 14
    result = answer.get("result")
    assert isinstance(result, dict)
    assert result["success"] is False
    assert isinstance(result["contentItems"], list) and result["contentItems"]


def test_unattended_client_still_names_unknown_server_requests() -> None:
    """Kept for methods this client has never seen; the read loop logs it."""

    answer = _server_request_response(15, "attestation/generate", {})
    assert answer["error"]["code"] == -32601  # type: ignore[index]
    assert "attestation/generate" in str(answer["error"]["message"])  # type: ignore[index]


def test_worker_channel_config_routes_approvals_to_the_client(tmp_path: Path) -> None:
    from mobe.core.runtime.harness.worker_channel import build_worker_channel

    channel = build_worker_channel(
        actor="agent:op:node-1:worker",
        session_ref="ref-1",
        mobe_home=tmp_path / "home",
        state_dir=tmp_path / "home" / "state",
    )
    config = _worker_channel_config(channel)
    assert config["approvals_reviewer"] == "user"
    assert set(config["mcp_servers"]) == {MOBE_MCP_SERVER_NAME}


def test_app_server_startup_budget_composes_from_the_inner_waits() -> None:
    # Card 104164aa / 54158b16: the launcher's wait_ready budget is never an
    # independently chosen number. It is the two sequential stdio waits
    # __aenter__ performs -- initialize (request timeout) then thread/start or
    # thread/resume (thread-start timeout) -- plus a margin for spawn/register/
    # notify. There is no unix-socket wait on this headless path. An outer
    # pinned below the inner sum (20 s < a 9-43 s thread/start) is exactly what
    # failed E2E-006 codex.restart-restore in controlled run 5091.
    assert APP_SERVER_STARTUP_TIMEOUT_SECONDS_DEFAULT == (
        REQUEST_TIMEOUT_SECONDS_DEFAULT
        + THREAD_START_TIMEOUT_SECONDS_DEFAULT
        + APP_SERVER_STARTUP_MARGIN_SECONDS
    )
    assert APP_SERVER_STARTUP_TIMEOUT_SECONDS_DEFAULT >= (
        REQUEST_TIMEOUT_SECONDS_DEFAULT + THREAD_START_TIMEOUT_SECONDS_DEFAULT
    )


def test_launcher_codex_startup_budget_is_the_composed_default() -> None:
    default = (
        inspect.signature(HarnessLauncher.__init__)
        .parameters["codex_startup_timeout_seconds"]
        .default
    )
    assert default == APP_SERVER_STARTUP_TIMEOUT_SECONDS_DEFAULT


def test_interactive_app_server_budgets_cover_provider_prewarm() -> None:
    """Interactive resume performs provider prewarm before thread discovery.

    The OpenAI prewarm round trip can exceed the old 30 s socket / 15 s RPC
    budgets on a slow link, which surfaced as ``Codex exited before
    interactive thread discovery``.  The interactive server owns both waits,
    so its defaults must leave room for that prewarm.
    """

    parameters = inspect.signature(CodexInteractiveAppServer.__init__).parameters
    assert parameters["startup_timeout_seconds"].default == 120.0
    assert parameters["request_timeout_seconds"].default == 120.0
