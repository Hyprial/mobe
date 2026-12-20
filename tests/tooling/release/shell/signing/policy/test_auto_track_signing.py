"""Automatic-track signing (P1 of docs/design/internal-five-platform-release-2026-12-20.md, owner 2026-12-20).

stable signs in the approval-gated release-signing environment; internal and
nightly sign in the non-gated, dev-only macos-auto-signing / ios-auto-upload
environments, and only the commit their track tag names. admit is run for real
in a throwaway repository; the workflows are pinned by their parsed shape.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.tooling.release.shell.support import ROOT

ADMIT = ROOT / "scripts" / "build" / "client_packaging_manifest.py"
PACKAGE = ROOT / ".github" / "workflows" / "package-clients.yml"
TESTFLIGHT = ROOT / ".github" / "workflows" / "testflight.yml"
EXPRESSION = "${{ needs.admit.outputs.signing_environment }}"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> dict[str, str | Path]:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "dev")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "user.name", "test")
    (path / "VERSION").write_text("0.5.6.3\n", encoding="utf-8")
    _git(path, "add", "VERSION")
    _git(path, "commit", "-q", "-m", "tagged")
    tagged = _git(path, "rev-parse", "HEAD")
    _git(path, "tag", "internal", tagged)
    _git(path, "commit", "-q", "--allow-empty", "-m", "later")
    return {"path": path, "tagged": tagged, "head": _git(path, "rev-parse", "HEAD")}


def _admit(repo: dict, track: str, signing: str, sha: str) -> tuple[int, dict[str, str], str]:
    output = Path(repo["path"]) / "github-output"
    output.write_text("", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("INPUT_", "GITHUB_"))}
    env.update(EVENT_NAME="workflow_dispatch", GITHUB_SHA=repo["head"], GITHUB_REF="refs/heads/dev", GITHUB_OUTPUT=str(output),
               INPUT_TRACK=track, INPUT_SIGNING=signing, INPUT_SHA=sha, INPUT_PLATFORMS="macos")
    result = subprocess.run(["uv", "run", "--no-project", "--python", "3.12", "python", str(ADMIT), "admit"],
                            cwd=repo["path"], env=env, capture_output=True, text=True)
    outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines() if "=" in line)
    return result.returncode, outputs, result.stderr


def test_formal_internal_signs_the_tagged_commit_in_the_non_gated_environment(repo) -> None:
    code, outputs, stderr = _admit(repo, "internal", "formal", repo["tagged"])
    assert code == 0, stderr
    assert outputs["signing_environment"] == "macos-auto-signing"


@pytest.mark.parametrize("track", ["internal", "nightly"])
def test_formal_automatic_tracks_refuse_any_other_commit(repo, track: str) -> None:
    code, outputs, stderr = _admit(repo, track, "formal", repo["head"])
    assert code != 0 and "track's current commit" in stderr
    assert "signing_environment" not in outputs


def test_stable_signs_in_the_gated_environment_and_candidates_name_none(repo) -> None:
    code, outputs, stderr = _admit(repo, "stable", "formal", repo["head"])
    assert code == 0, stderr
    assert outputs["signing_environment"] == "release-signing"
    code, outputs, stderr = _admit(repo, "internal", "candidate", repo["head"])
    assert code == 0, stderr
    assert outputs["signing_environment"] == ""


def _steps(job: dict) -> list[str]:
    return [step.get("id") or step.get("name") for step in job["steps"]]


def test_package_clients_takes_the_environment_from_admit_and_checks_the_certificate() -> None:
    workflow = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
    admit, signed = workflow["jobs"]["admit"], workflow["jobs"]["desktop-macos-signed"]
    assert admit["outputs"]["signing_environment"] == "${{ steps.plan.outputs.signing_environment }}"
    assert any("check_signing_cert_expiry.py expiry" in step.get("run", "") and "--fail-on-expired" in step["run"] for step in admit["steps"])
    assert signed["environment"] == EXPRESSION
    steps = _steps(signed)
    assert steps.index("prepare_signing_credentials") < steps.index("verify_signing_certificate") < steps.index("cleanup_signing_credentials")
    verify = next(step for step in signed["steps"] if step.get("id") == "verify_signing_certificate")
    assert "secrets." not in str(verify) and "--kind developer-id-application" in verify["run"]


def test_testflight_maps_the_track_and_hands_the_build_to_testers() -> None:
    workflow = yaml.safe_load(TESTFLIGHT.read_text(encoding="utf-8"))
    dispatch = workflow[True]["workflow_dispatch"]["inputs"]["track"]
    assert dispatch["required"] is True and dispatch["options"] == ["internal", "nightly", "stable"]
    verify = next(step for step in workflow["jobs"]["admit"]["steps"] if step.get("id") == "verify")
    assert "stable) environment=release-signing" in verify["run"]
    assert "environment=ios-auto-upload" in verify["run"] and 'refs/tags/$TRACK^{commit}' in verify["run"]
    upload = workflow["jobs"]["upload"]
    assert upload["environment"] == EXPRESSION
    assert upload["env"]["PROFILE_NAME"] == "${{ vars.IOS_APPSTORE_PROFILE_NAME }}"
    steps = _steps(upload)
    order = ["prepare_app_store_credentials", "verify_signing_certificate", "upload_to_testflight", "add_build_to_testers",
             "cleanup_app_store_credentials"]
    assert [steps.index(name) for name in order] == sorted(steps.index(name) for name in order)
    add = next(step for step in upload["steps"] if step.get("id") == "add_build_to_testers")
    assert "testflight_group.py" in add["run"] and "IOS_DIST_CERT" not in str(add)
