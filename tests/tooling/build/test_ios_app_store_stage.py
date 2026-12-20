"""The App Store stage reads the Xcode version without piping xcodebuild into a reader that stops early.

Decisions (2026-12-20, mobile-guard runs 50577921284 and 50585565356):
- ``xcodebuild -version | awk '...; exit'`` let awk close the pipe after the
  first line; xcodebuild then wrote its second line into the closed pipe and
  aborted with NSFileHandleOperationException (Broken pipe), and pipefail
  failed the app-store build. The fake xcodebuild here writes its two lines
  apart, so a reader that exits after the first one closes the pipe first;
  bash's printf then dies of SIGPIPE, as xcodebuild did.
- The control runs the old pipeline with the same fake and must fail, so the
  test can tell the two forms apart on any host, Linux CI included.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP_STORE = ROOT / "scripts" / "build" / "ios-package" / "app-store.sh"
OLD_PIPELINE = "xcode_version=\"$(xcodebuild -version | awk '/^Xcode /{print $2; exit}')\""


def _fake_xcodebuild(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "xcodebuild"
    fake.write_text("#!/bin/bash\nprintf 'Xcode 26.3\\n'\nsleep 0.5\nprintf 'Build version 17C52\\n'\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    return {"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"}


def _bash(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", f"set -euo pipefail\n{script}"], capture_output=True, text=True, env=env, check=False)


def test_the_xcode_version_survives_a_slow_second_line(tmp_path: Path) -> None:
    env = _fake_xcodebuild(tmp_path)
    run = _bash(f'source "{APP_STORE}"\nxcode_version=""; xcode_build=""\napp_store_xcode_versions\nprintf "%s %s\\n" "$xcode_version" "$xcode_build"', env)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "26.3 17C52"


def test_the_old_pipeline_fails_with_the_same_fake(tmp_path: Path) -> None:
    env = _fake_xcodebuild(tmp_path)
    run = _bash(OLD_PIPELINE, env)
    assert run.returncode != 0


def test_no_apple_tool_is_piped_into_an_early_exit() -> None:
    text = APP_STORE.read_text(encoding="utf-8")
    assert "xcodebuild -version |" not in text
    assert OLD_PIPELINE not in text
