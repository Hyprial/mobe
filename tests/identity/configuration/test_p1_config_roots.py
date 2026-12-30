"""P1 keeps the daemon's harness config roots; P2 still owns them.

``environment.py`` states the rule for HOME/XDG: they stay in BASE so the
unconfigured P1 mode preserves the daemon's values, and a P2 composition
strips them and supplies its own.  The harness config roots
(CLAUDE_CONFIG_DIR, CODEX_HOME, PI_CODING_AGENT_DIR) are the same kind of
name but were only GENERATED, so since P1b B2 (13cd01d5) a P1 worker lost
them silently.  Observed: nightly e2e-controlled sets
CLAUDE_CONFIG_DIR=~/.claude-ci for its claude workers; from 2026-09-20 their
transcripts landed in ~/.claude instead, and E2E-006
claude.fresh-session-id was BLOCKED every night.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.runtime.agent.home.environment import (
    apply_runtime_environment_profile,
    compose_worker_child_launch,
    whitelist_replacement_environment,
)
from mobe.core.runtime.harness.worker_channel import build_worker_channel

ROOTS = {
    "CLAUDE_CONFIG_DIR": "/Users/ci/.claude-ci",
    "CODEX_HOME": "/Users/ci/.codex-ci",
    "PI_CODING_AGENT_DIR": "/Users/ci/.pi-ci/agent",
}


def _compose(tmp_path: Path, environ: dict[str, str]) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    registry = AgentRegistry(
        state / "agents.sqlite3",
        owner="new-owner",
        machine="roots-node",
        mobe_home=home,
    )
    try:
        registry.create("worker")
        channel = build_worker_channel(
            actor="agent:roots:node:worker",
            session_ref="sess-1",
            mobe_home=home,
            state_dir=state,
            node_id="roots-node",
            owner="new-owner",
        )
        return compose_worker_child_launch(
            registry=registry,
            mobe_home=home,
            channel=channel,
            environ={"PATH": "/usr/bin:/bin", **environ},
            agent_name="worker",
        ).environment.for_exec()
    finally:
        registry.close()


@pytest.mark.parametrize("name", sorted(ROOTS))
def test_p1_daemon_composition_keeps_the_daemons_config_root(tmp_path, name) -> None:
    environment = _compose(tmp_path, dict(ROOTS))
    assert environment.get(name) == ROOTS[name]


@pytest.mark.parametrize("name", sorted(ROOTS))
def test_p1_whitelist_keeps_the_config_root(name) -> None:
    environment = whitelist_replacement_environment(
        {"PATH": "/usr/bin:/bin", **ROOTS}
    )
    assert environment.get(name) == ROOTS[name]


def test_p1_absent_roots_stay_absent(tmp_path) -> None:
    """Nothing is invented: a daemon without the roots passes none."""

    environment = _compose(tmp_path, {})
    assert not set(ROOTS).intersection(environment)


def test_p2_profile_still_owns_the_config_roots() -> None:
    """Control: in P2 the profile's value wins, and an ambient root the
    profile does not set is dropped -- passing the roots through in P1
    must not leak the operator's roots into a P2 worker."""

    environment = apply_runtime_environment_profile(
        {"PATH": "/usr/bin:/bin", **ROOTS},
        {"CLAUDE_CONFIG_DIR": "/agents/worker/native/claude"},
    )
    assert environment["CLAUDE_CONFIG_DIR"] == "/agents/worker/native/claude"
    assert "CODEX_HOME" not in environment
    assert "PI_CODING_AGENT_DIR" not in environment
