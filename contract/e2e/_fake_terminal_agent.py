# Decisions (#2464, 2026-12-25):
# - For a scenario that needs a started Agent with a session, and neither a model nor a message that the Agent reads.
#   The daemon starts the Agent as in production, on the fake hc core of tests/daemon/terminals/fake_hc.
# - There is no real program in the terminal. This proves that the Agent is registered and online, and nothing about a
#   program that starts or receives a message. A scenario that needs that uses _workflow_agents.py.
# - ``agy`` on PATH only has to be found.
"""A started Agent without a real program, for scenarios that only need its session."""

from __future__ import annotations

import os
import sys
from collections.abc import MutableMapping
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[2])
if _ROOT not in sys.path:
    sys.path.append(_ROOT)

START_TIMEOUT_SECONDS = 90.0


def install_fake_terminals(home: Path, programs: Path, environment: MutableMapping[str, str]) -> None:
    """Give the daemon of *home* the fake hc and an ``agy`` in the new folder *programs*; call it before it starts."""

    from tests.daemon.terminals.fake_hc.core import install_fake_hc

    install_fake_hc(home)
    programs.mkdir(mode=0o700)
    program = programs / "agy"
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    program.chmod(0o700)
    environment["PATH"] = str(programs) + os.pathsep + environment.get("PATH", "")


def start_arguments(name: str, cwd: Path) -> tuple[str, ...]:
    return ("agent", "start", "agy", "--name", name, "--cwd", str(cwd), "--json")


def started_session(answer: object, home: Path) -> str:
    """The session that ``agent start`` printed; fails when the Agent does not run on the fake hc."""

    from tests.daemon.terminals.fake_hc.core import fake_core_pid

    session = answer.get("sessionRef") if isinstance(answer, dict) and answer.get("running") is True else None
    if not isinstance(session, str) or not session:
        raise AssertionError(f"the Agent did not start with a session: {answer}")
    if fake_core_pid(home) is None:
        raise AssertionError("the daemon did not use the fake hc")
    return session


def stop_fake_terminals(root: Path) -> list[str]:
    """End the fake hc cores below *root* once the daemons are stopped; return what went wrong."""

    from tests.daemon.terminals.fake_hc.core import stop_fake_cores

    try:
        stop_fake_cores(root)
    except (AssertionError, OSError) as error:
        return [str(error)]
    return []


__all__ = [
    "START_TIMEOUT_SECONDS",
    "install_fake_terminals",
    "start_arguments",
    "started_session",
    "stop_fake_terminals",
]
