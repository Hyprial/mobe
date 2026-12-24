"""What a Claude member terminal may do without asking, and what today's launch is, word for word."""

import json
import sys

import pytest

from mobe.kernel import child_state_environment
from tests.daemon.harnesses.interactive.claude_connector.test_launch import prepare

PROMPT = (
    "Harness Network is connected through the mobe MCP server. When a Harness channel "
    "notification arrives, call harness_read and handle pending messages in FIFO order. "
    "Use harness_reply for requests and harness_ack when no reply is required. "
    "Read the message body from harness_read."
)


def expected_argv(launch, tmp_path, *policy):
    return (
        str(tmp_path / "claude"), *policy, "--model", "demo", "--session-id", launch.session_ref,
        "--name", "Editor", "--strict-mcp-config", "--mcp-config", str(launch.directory / "mcp.json"),
        "--settings", str(launch.directory / "settings.json"),
        "--dangerously-load-development-channels", "server:mobe", "--append-system-prompt", PROMPT,
    )


def expected_settings(launch, **extra):
    def hook(module, *args, **options):
        return [{"type": "command", "command": sys.executable, "args": ["-m", module, *args], **options}]

    recover = hook("fixture.channel", "claude-channel-recover", "--signal-path", str(launch.directory / "recover"))
    turns = launch.directory / "turns"
    return json.dumps({
        "permissions": {"allow": ["mcp__mobe__harness_read"], "deny": ["Bash"]},
        "hooks": {
            "SessionStart": [{"matcher": "startup|resume|clear|compact", "hooks": recover}],
            "UserPromptSubmit": [{"hooks": hook("fixture.pulse", "--signal-dir", str(turns / "start"), timeout=5)}],
            "Stop": [{"hooks": hook("fixture.pulse", "--signal-dir", str(turns), timeout=5)}],
            "StopFailure": [{"hooks": recover}],
        },
        **extra,
    }).encode()


def test_todays_launch_is_unchanged_word_for_word(tmp_path):
    launch = prepare(tmp_path)
    assert launch.argv == expected_argv(launch, tmp_path)
    assert (launch.directory / "settings.json").read_bytes() == expected_settings(launch)
    assert launch.environment == {
        **child_state_environment(tmp_path, tmp_path / "state"), "MOBE_MANAGED_WORKER": "1",
        "MOBE_WORKER_ACTOR": "agent-a", "MOBE_WORKER_SESSION_REF_FILE": str(launch.directory / "session-ref"),
    }
    assert not list(tmp_path.rglob(".claude.json"))


@pytest.mark.parametrize("args", [
    ("--dangerously-skip-permissions",), ("--allow-dangerously-skip-permissions",),
    ("--permission-mode", "bypassPermissions"), ("--permission-mode=dontAsk",), ("--permission-mode", "acceptEdits"),
    ("--setting-sources", "user"), ("--settings", '{"skipDangerousModePermissionPrompt":true}'),
    ("--allowed-tools", "Bash"), ("--disallowedTools", "Read"),
])
def test_a_typed_permission_flag_is_refused(tmp_path, args):
    with pytest.raises(ValueError):
        prepare(tmp_path, args=args)
    assert not (tmp_path / "state").exists()
