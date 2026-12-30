#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - Codex runs in a terminal like every Agent. What is special to Codex is checked here: the arguments mobe gives it,
#   and that Codex's own session file holds the messages from before and after a daemon restart.
# - The expected arguments are written out, not imported, so a changed default turns this red.
"""E2E-012: Codex starts in a terminal, answers, and goes on in the same session after a daemon restart.

Needs ``codex`` on PATH, MOBE_E2E_MAGPIE and DEEPSEEK_API_KEY. ``--scripted-model`` needs no key.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _codex_first_turn import explain, keep_codex_log, note, server_facts
from _daemon_runner import IsolatedDaemon, mobe_executable, short_temp_root, teardown_guard
from _fake_provider import FakeProvider
from _terminal_agents import (
    ModelPrerequisite,
    end_private_hc,
    missing_programs,
    model_under_test,
    stage_private_hc,
    stop_agents,
)
from _terminal_checks import AGENT_CHECKS, AgentUnderTest, Report, process_command, require_arguments

DRIVER = "e2e012-driver"
CODEX_ARGUMENTS = (
    "--ask-for-approval on-request", "--sandbox workspace-write", 'approvals_reviewer="auto_review"', "--no-alt-screen",
)
CHECKS = (*AGENT_CHECKS, "arguments", "resumed-thread")


def codex_arguments(agent: AgentUnderTest) -> str:
    require_arguments(process_command(agent.pid), CODEX_ARGUMENTS)
    return "Codex asks its own reviewer and writes only in the workspace"


def resumed_thread(agent: AgentUnderTest) -> str:
    """Codex names its session file after the session, so the file proves which conversation got the messages."""

    files = [path for path in agent.daemon.root.rglob("rollout-*.jsonl") if agent.session in path.name]
    text = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in files)
    missing = [nonce for nonce in agent.nonces if nonce not in text]
    if not files or missing:
        raise AssertionError(f"session {agent.session}: {len(files)} files, messages not in them: {missing}")
    return f"session {agent.session} holds the messages from before and after the daemon restart"


def observe(agent: AgentUnderTest, provider: FakeProvider) -> None:
    """Print what explains the first turn; a failure here is a note and changes no result."""

    try:
        if agent.pid and not agent.session:
            explain(agent.daemon, agent.sender, agent.nickname, provider)
        note(f"tool-server {server_facts(keep_codex_log(agent.daemon.root, provider.log.parent))}")
    except Exception as error:  # noqa: BLE001
        note(f"not observed: {type(error).__name__}: {error}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scripted-model", action="store_true", help="Use a scripted model instead of DeepSeek.")
    scripted = parser.parse_args(argv).scripted_model
    report = Report("E2E-012", "codex-worker")
    everything = [f"codex.{check}" for check in CHECKS]
    if missing_programs(("codex",)):
        report.block(everything, "codex is not on PATH")
        return report.exit_code()
    executable = mobe_executable()
    with tempfile.TemporaryDirectory(prefix="mobe-e2e-012-", dir=short_temp_root()) as temporary:
        root = Path(temporary)
        daemon = IsolatedDaemon(executable, root, "codex-e2e012-node")
        try:
            with model_under_test(daemon, scripted=scripted) as model, teardown_guard(
                lambda: stop_agents(daemon), daemon.stop, daemon.wait_stopped, lambda: end_private_hc(daemon),
                record=lambda detail: report.add("FAIL", "teardown", detail),
            ):
                stage_private_hc(daemon)
                daemon.start()
                daemon.command("agent", "create", "--name", DRIVER, "--json")
                agent = AgentUnderTest(
                    daemon, DRIVER, "codex", "e2e-codex-worker", "e2e-codex", root / "workspace", model.name
                )
                steps = list(agent.steps())
                steps.insert(2, ("arguments", lambda: codex_arguments(agent)))
                steps.append(("resumed-thread", lambda: resumed_thread(agent)))
                report.run("codex", steps, independent=("arguments", "desired-state", "same-session"))
                if scripted:
                    observe(agent, model.provider)
        except ModelPrerequisite as error:
            report.block(everything, str(error))
    return report.exit_code()


if __name__ == "__main__":
    raise SystemExit(main())
