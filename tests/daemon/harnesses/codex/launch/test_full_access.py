"""Only a full-access channel lifts the Codex sandbox, on start and on resume (#1652).

The main Agent's channel carries ``full_access``; every other launch must keep
the argv and thread params it had before, so those are pinned as literals.
"""

from __future__ import annotations


import pytest

from tests.daemon.harnesses.codex.launch.test_member_terminals import prepare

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
