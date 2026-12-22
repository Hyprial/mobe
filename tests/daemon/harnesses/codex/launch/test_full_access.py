"""Only a full-access channel lifts the Codex sandbox, on start and on resume (#1652).

The main Agent's channel carries ``full_access``; every other launch must keep
the argv and thread params it had before, so those are pinned as literals.
"""

from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from mobe.core.edge.adapters.harness.codex import CodexAppServerProcess
from mobe.core.runtime.harness.worker_channel import build_worker_channel
from tests.daemon.harnesses.codex.app_server.support import (
    FAKE_CODEX,
    read_log,
    recorded_codex_versions,
    spec,
)
from tests.daemon.harnesses.codex.launch.test_member_terminals import prepare
from tests.support.actor_hosts import module_actor_host_registry

TOOL_PROFILE = ("-c", 'shell_environment_policy={inherit="all"}', "-c", "allow_login_shell=false")


def _server(root, *config):
    return ("/bin/codex", "--no-daemon", "app-server", *TOOL_PROFILE, *config, "--listen", f"unix://{root / 'app.sock'}")


def _tui(root, *args):
    return ("/bin/codex", *args, "--no-alt-screen", "-c", "check_for_update_on_startup=false",
            "--remote", f"unix://{root / 'app.sock'}")


def test_an_ordinary_member_keeps_its_exact_argv(tmp_path):
    fresh = prepare(tmp_path)
    assert fresh.server_argv == _server(tmp_path)
    assert fresh.tui_argv == _tui(tmp_path, "--ask-for-approval", "on-request")
    resumed = prepare(tmp_path, resume="thread-1")
    assert resumed.server_argv == _server(tmp_path, "-c", 'approval_policy="on-request"')
    assert resumed.tui_argv == _tui(tmp_path, "resume", "thread-1")


def test_a_full_access_member_starts_and_resumes_without_the_sandbox(tmp_path):
    fresh = prepare(tmp_path, full_access=True)
    assert fresh.server_argv == _server(tmp_path)
    assert fresh.tui_argv == _tui(
        tmp_path, "--ask-for-approval", "on-request", "--sandbox", "danger-full-access")
    resumed = prepare(tmp_path, resume="thread-1", full_access=True)
    assert resumed.server_argv == _server(
        tmp_path, "-c", 'approval_policy="on-request"', "-c", 'sandbox_mode="danger-full-access"')
    assert resumed.tui_argv == _tui(tmp_path, "resume", "thread-1")


@pytest.mark.parametrize("args", [
    ("--sandbox", "read-only"), ("--sandbox=read-only",), ("-s", "workspace-write"), ("--approve-for-me",),
])
def test_a_sandbox_the_user_chose_wins(tmp_path, args):
    assert prepare(tmp_path, args=args, full_access=True).tui_argv == prepare(tmp_path, args=args).tui_argv


def _thread_params(tmp_path, *, session_ref, full_access, args=()):
    channel = replace(
        build_worker_channel(actor="agent:op:node-1:codex-worker", session_ref="s", mobe_home=tmp_path, state_dir=tmp_path),
        full_access=full_access,
    )
    log = tmp_path / "wire.jsonl"
    process = CodexAppServerProcess(
        spec(session_ref=session_ref, cwd=str(tmp_path), args=args), command=(sys.executable, str(FAKE_CODEX)),
        env={"FAKE_CODEX_LOG": str(log)}, worker_channel=channel,
        actor_host_fallback=module_actor_host_registry, recorded_codex_versions=recorded_codex_versions)
    method = "thread/resume" if session_ref else "thread/start"
    try:
        assert process.wait_ready(timeout=5.0)
        return next(item["params"] for item in read_log(log) if item.get("method") == method)
    finally:
        process.stop()


@pytest.mark.parametrize("session_ref", [None, "codex-thread-1"], ids=["start", "resume"])
def test_headless_threads_follow_the_channel(tmp_path, session_ref):
    ordinary = _thread_params(tmp_path, session_ref=session_ref, full_access=False)
    assert not {"sandbox", "approvalPolicy"} & set(ordinary)
    (tmp_path / "wire.jsonl").unlink()
    main = _thread_params(tmp_path, session_ref=session_ref, full_access=True)
    assert (main["sandbox"], main["approvalPolicy"]) == ("danger-full-access", "on-request")
    assert "sandbox_workspace_write" not in main["config"]


def test_headless_keeps_the_user_s_own_policy(tmp_path):
    chosen = _thread_params(tmp_path, session_ref=None, full_access=True, args=("-a", "never", "-s", "read-only"))
    assert (chosen["sandbox"], chosen["approvalPolicy"]) == ("read-only", "never")
