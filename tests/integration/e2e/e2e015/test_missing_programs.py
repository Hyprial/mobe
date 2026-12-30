"""A machine without a program that a workflow scenario needs reports BLOCKED (exit code 2), never a pass or a crash."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[4]


@pytest.mark.skipif(os.name == "nt", reason="the stand-in program is a POSIX script")
def test_the_routine_scenario_without_taskwarrior_is_blocked(tmp_path: Path) -> None:
    pi = tmp_path / "pi"
    pi.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    pi.chmod(0o755)
    environment = {
        "PATH": str(tmp_path),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(ROOT / "src"),
        "MOBE_E2E_MAGPIE": str(pi),
    }
    result = subprocess.run(
        [sys.executable, str(ROOT / "contract/e2e/run-selfdrive-routine.py")],
        env=environment, capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 2, result.stderr
    assert result.stdout.strip() == "RESULT BLOCKED E2E-016 task is not on PATH"
