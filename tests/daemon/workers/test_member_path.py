"""A member's ``mobe`` is the daemon's own build (#1584).

The member inherits PATH from the daemon, so before this change a session ran
whichever ``mobe`` came first there: on a developer or mixed install that was
another build than the daemon's, with other flags and wire version. The daemon
now puts the directory of its own ``mobe`` entry point (the console script
beside the interpreter it runs on) first on every member's PATH. The check is
in the one composition every harness launch uses, so Claude, Pi and Codex get
the same answer. An interpreter without a ``mobe`` beside it leaves PATH as
the daemon has it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from mobe.core.domain.cells.kinds.agent import AgentRegistry
from mobe.core.runtime.agent.home.environment import compose_worker_child_launch
from mobe.core.runtime.harness.worker_channel import build_worker_channel

AMBIENT = os.pathsep.join(("/opt/other/bin", "/usr/bin", "/bin"))


@pytest.fixture
def registry(tmp_path):
    registry = AgentRegistry(
        tmp_path / "state" / "agents.sqlite3", owner="owner", machine="node", mobe_home=tmp_path / "home"
    )
    registry.create("worker")
    yield registry
    registry.close()


def _interpreter_with(tmp_path: Path, *, mobe: bool) -> Path:
    bin_dir = tmp_path / "daemon-venv" / "bin"
    bin_dir.mkdir(parents=True)
    interpreter = bin_dir / "python"
    interpreter.write_text("", encoding="utf-8")
    if mobe:
        entry = bin_dir / "mobe"
        entry.write_text("#!/bin/sh\n", encoding="utf-8")
        entry.chmod(0o755)
    return bin_dir


def _member_path(tmp_path: Path, registry, harness: str, path: str = AMBIENT) -> list[str]:
    (tmp_path / "state").mkdir(exist_ok=True)
    channel = build_worker_channel(
        actor="agent:owner:node:worker", session_ref="sess-1", mobe_home=tmp_path / "home",
        state_dir=tmp_path / "state", node_id="node", owner="owner",
    )
    environment = compose_worker_child_launch(
        registry=registry, mobe_home=tmp_path / "home", channel=channel,
        environ={"PATH": path}, agent_name="worker", harness=harness,
    ).environment.for_exec()
    return environment["PATH"].split(os.pathsep)


@pytest.mark.parametrize("harness", ["claude", "pi", "codex"])
def test_every_harness_member_finds_the_daemons_own_mobe_first(tmp_path, registry, monkeypatch, harness):
    bin_dir = _interpreter_with(tmp_path, mobe=True)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    assert _member_path(tmp_path, registry, harness) == [str(bin_dir), *AMBIENT.split(os.pathsep)]


def test_the_daemon_directory_appears_once_even_when_already_on_path(tmp_path, registry, monkeypatch):
    bin_dir = _interpreter_with(tmp_path, mobe=True)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    ambient = os.pathsep.join(("/usr/bin", str(bin_dir), "/bin"))
    assert _member_path(tmp_path, registry, "pi", ambient) == [str(bin_dir), "/usr/bin", "/bin"]


def test_an_interpreter_without_mobe_beside_it_leaves_path_unchanged(tmp_path, registry, monkeypatch):
    bin_dir = _interpreter_with(tmp_path, mobe=False)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    assert _member_path(tmp_path, registry, "pi") == AMBIENT.split(os.pathsep)
