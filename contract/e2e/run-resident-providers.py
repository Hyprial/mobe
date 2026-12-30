#!/usr/bin/env python3
# Decisions (#2464, 2026-12-25):
# - Pi, Codex and Claude each run in a terminal, one after the other, and get the same questions (_terminal_checks.py).
# - Pi loads a skill of its workspace. The skill's description carries a word made for this run. With the scripted
#   model the word must be in what the model was sent; a real model must be able to repeat it.
"""E2E-006: real Pi, Codex and Claude programs in terminals start, answer, and go on after a daemon restart.

Needs the three programs on PATH, MOBE_E2E_MAGPIE and DEEPSEEK_API_KEY. ``--scripted-model`` needs no key.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _daemon_runner import IsolatedDaemon, mobe_executable, teardown_guard
from _resident_evidence import resident_root
from _terminal_agents import (
    HARNESSES,
    GatewayModel,
    ModelPrerequisite,
    end_private_hc,
    git_workspace,
    missing_programs,
    model_under_test,
    stage_private_hc,
    stop_agents,
)
from _terminal_checks import AGENT_CHECKS, AgentUnderTest, Report, roundtrip

DRIVER = "e2e006-driver"
SKILL = Path(__file__).resolve().parent / "fixtures" / "resident-skill" / "SKILL.md"
SKILL_NAME = "e2e-resident-fixture"
SKILL_WORD = "CHECK_WORD"
SKILL_CHECK = "skill-loaded"


def stage_pi_project(workspace: Path) -> str:
    """Give Pi a Git project with the test skill, and return the word that only this copy of the skill has."""

    git_workspace(workspace)
    word = f"SKILL{uuid4().hex[:12]}"
    target = workspace / ".pi" / "skills" / SKILL_NAME / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text(SKILL.read_text(encoding="utf-8").replace(SKILL_WORD, word), encoding="utf-8")
    return word


def skill_loaded(agent: AgentUnderTest, model: GatewayModel, word: str) -> str:
    provider = getattr(model, "provider", None)
    if provider is not None:
        if not any(word in json.dumps(body) for body in provider.request_bodies):
            raise AssertionError(f"Pi never sent the description of {SKILL_NAME} to the model")
        return f"Pi sent the description of {SKILL_NAME} to the model"
    text = roundtrip(
        agent.daemon, agent.sender, agent.nickname,
        f"The description of your skill {SKILL_NAME} ends with a check word. Reply with that word and nothing else.",
        f"resident-pi-skill-{time.time_ns()}",
    )
    if word not in text:
        raise AssertionError(f"Pi does not know the check word of {SKILL_NAME}: {text[:200]!r}")
    return f"Pi knows the check word of {SKILL_NAME}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scripted-model", action="store_true", help="Use a scripted model instead of DeepSeek.")
    scripted = parser.parse_args(argv).scripted_model
    report = Report("E2E-006", "resident-providers")
    checks = {
        harness: [f"{harness}.{check}" for check in (*AGENT_CHECKS, *((SKILL_CHECK,) if harness == "pi" else ()))]
        for harness in HARNESSES
    }
    executable = mobe_executable()
    with resident_root(lambda: report.counts["FAIL"] > 0) as root:
        daemon = IsolatedDaemon(executable, root, "resident-probe-node")
        try:
            with model_under_test(daemon, scripted=scripted) as model, teardown_guard(
                lambda: stop_agents(daemon), daemon.stop, daemon.wait_stopped, lambda: end_private_hc(daemon),
                record=lambda detail: report.add("FAIL", "teardown", detail),
            ):
                stage_private_hc(daemon)
                daemon.start()
                daemon.command("agent", "create", "--name", DRIVER, "--json")
                for harness in HARNESSES:
                    if missing_programs((harness,)):
                        report.block(checks[harness], f"{harness} is not on PATH")
                        continue
                    workspace = root / "work" / harness
                    agent = AgentUnderTest(
                        daemon, DRIVER, harness, f"resident-{harness}-worker", f"resident-{harness}", workspace,
                        model.name, ("--approve",) if harness == "pi" else (),
                    )
                    steps = list(agent.steps())
                    if harness == "pi":
                        word = stage_pi_project(workspace)
                        steps.append((SKILL_CHECK, lambda: skill_loaded(agent, model, word)))
                    report.run(harness, steps, independent=("desired-state", "same-session"))
        except ModelPrerequisite as error:
            for harness in HARNESSES:
                report.block(checks[harness], str(error))
    return report.exit_code()


if __name__ == "__main__":
    raise SystemExit(main())
