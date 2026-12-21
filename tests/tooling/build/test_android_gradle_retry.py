"""``gradle-retry.sh`` retries dependency downloads and nothing else (#1605).

A stand-in Gradle prints one recorded failure per attempt and logs its
arguments; no real Gradle runs and nothing reaches the network.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
RETRY = ROOT / "scripts/build/android-package/gradle-retry.sh"
PACKAGER = ROOT / "scripts/build/package-android-apk.sh"
PLUGIN = (
    "Plugin [id: 'org.jetbrains.kotlin.android', version: '2.0.21', apply: false] was not found\n"
    "- Plugin Repositories (could not resolve plugin artifact 'org.jetbrains.kotlin.android:x:2.0.21')\n"
)
LIBRARY = "   > Could not resolve androidx.core:core-ktx:1.13.1.\n"
RESET = "> Could not GET 'https://repo.invalid/a.pom'.\n   > Connection reset\n"
JAR = "> Could not download core-ktx-1.13.1.aar (androidx.core:core-ktx:1.13.1)\n"
KOTLIN = "e: file:///app/MainActivity.kt:3:1 Unresolved reference 'x'.\n> Compilation error. See log for more details\n"
JAVA = "/app/Ipc.java:4: error: cannot find symbol\n> Compilation failed; see the compiler error output for details.\n"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the Android packager is a bash script for macOS and Linux")


def run(tmp_path: Path, outputs: list[str]) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run the wrapper on a Gradle that fails with each output in turn, then succeeds."""

    for index, output in enumerate(outputs, 1):
        (tmp_path / f"out-{index}").write_text(output, encoding="utf-8")
    calls = tmp_path / "calls"
    gradle = tmp_path / "gradle"
    gradle.write_text(
        '#!/bin/bash\necho "$*" >> "$STAND_IN/calls"\nn=$(wc -l < "$STAND_IN/calls" | tr -d " ")\n'
        'if [[ -f "$STAND_IN/out-$n" ]]; then cat "$STAND_IN/out-$n" >&2; exit 7; fi\necho "BUILD SUCCESSFUL"\n',
        encoding="utf-8",
    )
    gradle.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "STAND_IN": str(tmp_path), "MOBE_ANDROID_GRADLE_RETRY_DELAYS": "0 0"}
    result = subprocess.run(
        ["/bin/bash", str(RETRY), str(tmp_path / "gradle.log"), str(gradle), "--no-daemon", ":app:assembleRelease"],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    return result, calls.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("output", [PLUGIN, LIBRARY, RESET, JAR])
def test_a_failed_dependency_download_is_retried_with_refreshed_lookups(tmp_path: Path, output: str) -> None:
    result, calls = run(tmp_path, [output])
    assert result.returncode == 0, result.stderr
    assert calls == ["--no-daemon :app:assembleRelease", "--no-daemon :app:assembleRelease --refresh-dependencies"]


def test_downloads_that_keep_failing_stop_after_three_attempts_with_gradles_exit_code(tmp_path: Path) -> None:
    result, calls = run(tmp_path, [PLUGIN] * 5)
    assert result.returncode == 7
    assert len(calls) == 3
    assert "still failing after 3 attempts" in result.stderr


@pytest.mark.parametrize("output", [KOTLIN, JAVA, LIBRARY + KOTLIN, "There were failing tests.\n" + RESET, "Out of memory\n"])
def test_a_build_failure_is_never_retried(tmp_path: Path, output: str) -> None:
    result, calls = run(tmp_path, [output])
    assert result.returncode == 7
    assert len(calls) == 1


def test_a_compile_failure_after_a_retried_download_ends_the_build(tmp_path: Path) -> None:
    result, calls = run(tmp_path, [PLUGIN, KOTLIN])
    assert result.returncode == 7
    assert len(calls) == 2


def test_the_packager_runs_gradle_only_through_the_wrapper() -> None:
    lines = [line for line in PACKAGER.read_text(encoding="utf-8").splitlines() if '"$GRADLE_EXEC"' in line]
    assert len(lines) == 2
    assert all('/bin/bash "$SCRIPT_DIR/android-package/gradle-retry.sh" "$OUT/gradle-build.log" "$GRADLE_EXEC"' in line for line in lines)
