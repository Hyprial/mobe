from pathlib import Path

import yaml

from tests.support.ci_download.gate_scope_policy import job_permission_offenders

from .test_release_tracks import remote, repo as repo, run


ROOT = Path(__file__).resolve().parents[4]


def candidate(repo, version="0.5.5.5", notes="Public wheels."):
    work, git, _ = repo
    (work / "VERSION").write_text(version + "\n")
    (work / "CHANGELOG.md").write_text(f"## [{version}] - 2026-12-05\n\n{notes}\n")
    git("add", "VERSION", "CHANGELOG.md")
    git("commit", "-qm", "release preparation")
    git("push", "origin", "HEAD:refs/heads/dev")
    return git("rev-parse", "HEAD")


def test_formal_dry_run_then_atomic_publication(repo):
    sha = candidate(repo)
    args = ("release_candidate.py", "v0.5.5.5", sha)
    checked = run(repo, *args)
    assert checked.returncode == 0, checked.stderr
    assert remote(repo, "v0.5.5.5") == ""
    assert remote(repo, "stable") == repo[2][0]
    created = run(repo, *args, "--create")
    assert created.returncode == 0, created.stderr
    assert all(remote(repo, tag) == sha for tag in ["v0.5.5.5", "stable", "nightly"])
    assert remote(repo, "internal") == repo[2][2]
    assert run(repo, *args, "--create").returncode != 0
    assert run(repo, *args, "--create", "--resume").returncode == 0
    repo[1]("push", "--force", "origin", f"{repo[2][0]}:refs/tags/stable")
    assert run(repo, *args, "--create", "--resume").returncode != 0
    assert remote(repo, "stable") == repo[2][0]


def test_static_checks_read_candidate_objects(repo):
    sha = candidate(repo, notes="")
    assert run(repo, "release_candidate.py", "v0.5.5.5", sha).returncode != 0
    sha = candidate(repo, version="1.2.3")
    assert run(repo, "release_candidate.py", "v0.5.5.5", sha).returncode != 0
    assert run(repo, "release_candidate.py", "v1.2.3", sha[:7]).returncode != 0
    repo[1]("push", "--force", "origin", f"{repo[2][2]}:refs/heads/dev")
    assert run(repo, "release_candidate.py", "v1.2.3", sha).returncode != 0

def test_release_tag_accepts_existing_five_component_version_format(repo):
    sha = candidate(repo, version="0.5.5.3.5")
    checked = run(repo, "release_candidate.py", "v0.5.5.3.5", sha)
    assert checked.returncode == 0, checked.stderr


def test_formal_tag_dispatches_only_the_artifact_it_verified():
    path = ROOT / ".github/workflows/release-tag.yml"
    flow = yaml.safe_load(path.read_text())
    inputs = flow[True]["workflow_dispatch"]["inputs"]
    jobs = flow["jobs"]
    tags = jobs["tags"]
    assert "!inputs.dry_run" in tags["if"]
    assert all(not inputs[field].get("required") for field in (
        "staged_run_id", "staged_run_attempt", "staged_manifest_sha256",
    ))
    assert "gh run list" not in path.read_text()
    steps = tags["steps"]
    admit = next(i for i, s in enumerate(steps) if s.get("id") == "staged")
    download = next(i for i, s in enumerate(steps) if "actions/download-artifact@" in s.get("uses", ""))
    verify = next(i for i, s in enumerate(steps) if "check-bound-manifest" in s.get("run", ""))
    write = next(i for i, s in enumerate(steps) if "--create" in s.get("run", ""))
    assert admit < download < verify < write
    assert steps[download]["with"]["artifact-ids"] == "${{ steps.staged.outputs.artifact_id }}"
    assert "tags" in jobs["dispatch"]["needs"]
    dispatch = next(s for s in jobs["dispatch"]["steps"] if "return_run_details" in s.get("run", ""))
    assert dispatch["env"]["STAGED_ARTIFACT_ID"] == "${{ needs.tags.outputs.staged_artifact_id }}"
    for field in ("staged_run_id", "staged_run_attempt", "staged_manifest_sha256", "staged_artifact_id"):
        assert f"inputs[{field}]=${field.upper()}" in dispatch["run"]
    assert job_permission_offenders(flow, path.name) == []
