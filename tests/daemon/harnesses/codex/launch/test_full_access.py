"""Only a full-access channel lifts the Codex sandbox, on start and on resume (#1652).

The main Agent's channel carries ``full_access``. The arguments of a member
terminal and the headless thread params are pinned as literals.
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

AUTO_REVIEW = ("-c", 'approvals_reviewer="auto_review"')
BY_USER = ("-c", 'approvals_reviewer="user"')
AUTOMATIC = ("--ask-for-approval", "on-request", "--sandbox", "workspace-write", *AUTO_REVIEW)


@pytest.mark.parametrize("resume", [None, "thread-1"], ids=["start", "resume"])
@pytest.mark.parametrize("args, full_access, expected", [
    ((), False, AUTOMATIC),
    (("--approve-for-me",), False, AUTOMATIC),
    (("--approve-for-me",), True, AUTOMATIC),
    (("--sandbox=workspace-write",), True, AUTOMATIC),
    ((), True, ("--ask-for-approval", "on-request", "--sandbox", "danger-full-access", *AUTO_REVIEW)),
    (("-s", "read-only"), True, ("--ask-for-approval", "on-request", "--sandbox", "read-only", *AUTO_REVIEW)),
    (("--approve-for-me", "-s", "read-only"), False,
     ("--ask-for-approval", "on-request", "--sandbox", "read-only", *AUTO_REVIEW)),
    (("-a", "untrusted"), False, ("--ask-for-approval", "untrusted", "--sandbox", "workspace-write", *BY_USER)),
])
def test_a_member_starts_with_automatic_review_in_its_own_sandbox(tmp_path, resume, args, full_access, expected):
    argv = prepare(tmp_path, args=args, full_access=full_access, resume=resume).argv
    end = argv.index("--no-alt-screen")
    assert argv[end - len(expected):end] == expected
    options = [arg for arg in argv if arg in ("--approve-for-me", "--ask-for-approval", "--sandbox")]
    assert options == [arg for arg in expected if arg.startswith("--")]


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
