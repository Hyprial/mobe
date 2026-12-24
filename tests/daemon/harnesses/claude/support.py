"""A registered Claude agent with a private home and a composed launch."""

from __future__ import annotations

import dataclasses
from pathlib import Path


from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.runtime.agent.home.environment import (
    ChildEnvironmentLaunch,
    CompleteChildEnvironment,
    compose_worker_child_launch,
)
from mobe.core.domain.cells.kinds.agent.runtime.context import (
    AgentRuntimeContext,
    resolve_agent_runtime_context,
)
from mobe.core.runtime.harness.worker_channel import WorkerChannel, build_worker_channel
from tests.support.identity.tool_profile import TEST_TOOL_PROFILE


def _configured_claude_launch(
    tmp_path: Path,
) -> tuple[AgentRegistry, AgentRuntimeContext, WorkerChannel, ChildEnvironmentLaunch]:
    personality = tmp_path / "personality"
    work = tmp_path / "work"
    work.mkdir()
    settings = personality / "native" / "claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"model":"p23-unit"}\n', encoding="utf-8")
    instructions = personality / "native" / "claude" / "CLAUDE.md"
    instructions.write_text("P23 unit instructions\n", encoding="utf-8")
    skill = personality / "shared" / "skills" / "p23-unit" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# P23 unit\n", encoding="utf-8")
    mobe_home = tmp_path / "mobe"
    mobe_home.mkdir()
    registry = AgentRegistry(
        tmp_path / "state" / "agents.sqlite3",
        owner="alice",
        machine="mac",
        mobe_home=mobe_home,
    )
    try:
        registry.create(
            "claude-worker",
            cwd=str(work),
            config={
                "sources": [{"path": str(personality), "required": True}],
                "discovery": "explicit-only",
            },
        )
        registry.ensure_home("claude-worker")
        context = resolve_agent_runtime_context(
            registry=registry,
            agent_name="claude-worker",
            harness="claude",
            cwd=str(work),
            tool_profile=TEST_TOOL_PROFILE,
        )
        assert context is not None
        channel = build_worker_channel(
            actor=registry.require("claude-worker").uri,
            session_ref="session-config",
            mobe_home=mobe_home,
            state_dir=tmp_path / "daemon-state",
            runtime_context=context,
        )
        launch = compose_worker_child_launch(
            registry=registry,
            mobe_home=mobe_home,
            channel=channel,
            environ={
                "PATH": "/usr/bin:/bin",
                "HOME": "/ambient/home",
            },
            agent_name="claude-worker",
        )
        environment = launch.environment.for_exec()
        environment["ANTHROPIC_API_KEY"] = "P23_AGENT_KEY_NOT_A_SECRET"
        launch = dataclasses.replace(
            launch,
            environment=CompleteChildEnvironment(tuple(sorted(environment.items()))),
        )
        return registry, context, channel, launch
    except BaseException:
        registry.close()
        raise
