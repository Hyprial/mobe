"""The artifact gate reads the shipped bytes, not the repository's good intentions.

A wheel must carry ``packaging/legal/wheel`` inside its ``*.dist-info/licenses``
directory; a desktop staging ``licenses/`` directory must equal
``packaging/legal/dmg`` byte for byte, in both directions.  These tests build
tiny wheels and staging directories locally; no release workflow is involved.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest
import yaml

from tests.tooling.legal.notice_fixtures import REPO
import verify_third_party_notices as gate


def build_wheel(tmp_path: Path, legal_root: Path, *, tamper: bool = False) -> Path:
    wheel = tmp_path / "mobe-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("mobe/__init__.py", "")
        for path in sorted((legal_root / "wheel").rglob("*")):
            if path.is_file():
                relative = path.relative_to(legal_root / "wheel").as_posix()
                data = path.read_bytes()
                if tamper and relative.endswith("LICENSE"):
                    data = b"tampered\n"
                archive.writestr(f"mobe-0.1.0.dist-info/licenses/packaging/legal/wheel/{relative}", data)
    return wheel


def test_wheel_with_matching_licenses_passes(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root)
    assert gate.verify_wheel(wheel, legal_root) == []


def test_wheel_without_licenses_is_red(tmp_path: Path, legal_root: Path) -> None:
    wheel = tmp_path / "mobe-0.1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("mobe/__init__.py", "")
    errors = gate.verify_wheel(wheel, legal_root)
    assert any("licenses" in error for error in errors)


def test_wheel_with_tampered_notice_is_red(tmp_path: Path, legal_root: Path) -> None:
    wheel = build_wheel(tmp_path, legal_root, tamper=True)
    assert gate.verify_wheel(wheel, legal_root) != []


def test_staging_dir_must_equal_the_dmg_tree(tmp_path: Path, legal_root: Path) -> None:
    staging = tmp_path / "staging/licenses"
    shutil.copytree(legal_root / "dmg", staging)
    assert gate.verify_staging(staging, legal_root, "dmg") == []
    (staging / "third-party/cargo/tauri/LICENSE").unlink()
    assert gate.verify_staging(staging, legal_root, "dmg") != []


def test_staging_dir_rejects_extra_files(tmp_path: Path, legal_root: Path) -> None:
    staging = tmp_path / "staging/licenses"
    shutil.copytree(legal_root / "dmg", staging)
    (staging / "unexpected.txt").write_text("extra\n")
    assert gate.verify_staging(staging, legal_root, "dmg") != []


def git(root: Path, *arguments: str) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", *identity, *arguments], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


def release_step(source: Path, runner: Path, sha: str) -> subprocess.CompletedProcess[str]:
    flow = yaml.safe_load((REPO / ".github/workflows/wheel-release.yml").read_text(encoding="utf-8"))
    script, = (
        step["run"] for step in flow["jobs"]["stage"]["steps"]
        if step.get("name") == "Check third-party notices ship inside every wheel"
    )
    uv = 'uv() { [[ "$*" == "run --no-project --python 3.12 python "* ]] || return 2; shift 5; "$TEST_PYTHON" "$@"; }\n'
    shutil.rmtree(runner / "released-source", ignore_errors=True)
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", uv + script],
        cwd=source, capture_output=True, text=True, timeout=60,
        env=dict(os.environ, RUNNER_TEMP=str(runner), SOURCE_SHA=sha, TEST_PYTHON=sys.executable),
    )


@pytest.fixture()
def release(tmp_path: Path, legal_root: Path) -> tuple[Path, Path, str, str]:
    """An old commit, a newer one that added a notice text, and a dispatch ref.

    The staged wheel was built from the old commit.  The checked out commit, as
    ``stage`` has the dispatch ref, carries a verifier that only fails, so a
    step that ran it would be noticed.
    """

    source = tmp_path / "source"
    script = source / "scripts/verify/verify_third_party_notices.py"
    script.parent.mkdir(parents=True)
    git(source, "init", "-q")
    shutil.copy(REPO / "scripts/verify/verify_third_party_notices.py", script)
    shutil.copytree(legal_root, source / "packaging/legal")
    old = commit(source, "old")
    runner = tmp_path / "runner"
    (runner / "wheels").mkdir(parents=True)
    build_wheel(runner / "wheels", source / "packaging/legal")
    added = source / "packaging/legal/wheel/third-party/go/example.test__added/LICENSE"
    added.parent.mkdir(parents=True)
    added.write_text("added text\n")
    newer = commit(source, "newer")
    script.write_text('raise SystemExit("the dispatch ref verifier ran")\n')
    commit(source, "dispatch ref")
    return source, runner, old, newer


def test_the_release_step_judges_a_wheel_by_its_own_commit(release) -> None:
    source, runner, old, _ = release
    result = release_step(source, runner, old)
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_release_step_fails_a_wheel_lacking_a_text_of_its_commit(release) -> None:
    source, runner, _, newer = release
    result = release_step(source, runner, newer)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "missing third-party/go/example.test__added/LICENSE" in result.stdout


def test_the_release_step_fails_without_the_commit(release) -> None:
    source, runner, _, _ = release
    assert release_step(source, runner, "0" * 40).returncode != 0


def test_the_release_step_fails_a_commit_without_the_script(release) -> None:
    source, runner, old, _ = release
    script = source / "scripts/verify/verify_third_party_notices.py"
    script.unlink()
    without = commit(source, "no script")
    shutil.copy(REPO / "scripts/verify/verify_third_party_notices.py", script)
    commit(source, "script again")
    assert release_step(source, runner, without).returncode != 0
