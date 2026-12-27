import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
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


def test_formal_dry_run_candidate_tag_then_promotion(repo):
    sha = candidate(repo, version="0.5.7")
    args = ("release_candidate.py", "v0.5.7", sha)
    before = remote(repo, "stable")
    checked = run(repo, *args)
    assert checked.returncode == 0, checked.stderr
    assert remote(repo, "v0.5.7") == ""
    assert remote(repo, "stable") == remote(repo, "nightly") == before

    created = run(repo, *args, "--create")
    assert created.returncode == 0, created.stderr
    assert remote(repo, "v0.5.7") == sha
    assert remote(repo, "stable") == remote(repo, "nightly") == before
    assert run(repo, *args, "--create").returncode != 0
    resumed = run(repo, *args, "--create", "--resume")
    assert resumed.returncode == 0, resumed.stderr

    promoted = run(repo, *args, "--promote", "--stable-before", before)
    assert promoted.returncode == 0, promoted.stderr
    assert remote(repo, "stable") == remote(repo, "nightly") == sha
    assert remote(repo, "internal") == repo[2][2]


def test_promotion_refuses_a_changed_stable_lease(repo):
    sha = candidate(repo, version="0.5.7")
    args = ("release_candidate.py", "v0.5.7", sha)
    before = remote(repo, "stable")
    assert run(repo, *args, "--create").returncode == 0
    repo[1]("push", "--force", "origin", f"{repo[2][1]}:refs/tags/stable")

    result = run(repo, *args, "--promote", "--stable-before", before)
    assert result.returncode != 0
    assert remote(repo, "stable") == repo[2][1]
    assert remote(repo, "nightly") == before


def test_promotion_keeps_an_ahead_nightly_and_refuses_an_old_candidate(repo):
    sha = candidate(repo, version="0.5.7")
    args = ("release_candidate.py", "v0.5.7", sha)
    assert run(repo, *args, "--create").returncode == 0
    newer = candidate(repo, version="0.5.8")
    repo[1]("push", "--force", "origin", f"{newer}:refs/tags/nightly")
    before = remote(repo, "stable")
    assert run(repo, *args, "--promote", "--stable-before", before).returncode == 0
    assert remote(repo, "nightly") == newer

    repo[1]("push", "--force", "origin", f"{newer}:refs/tags/stable")
    assert run(repo, *args, "--create", "--resume").returncode != 0
    assert run(repo, *args, "--promote", "--stable-before", newer).returncode != 0
    assert remote(repo, "stable") == remote(repo, "nightly") == newer


def test_promotion_retry_can_reconcile_nightly_when_stable_already_reached(repo):
    sha = candidate(repo, version="0.5.7")
    args = ("release_candidate.py", "v0.5.7", sha)
    before = remote(repo, "stable")
    assert run(repo, *args, "--create").returncode == 0
    repo[1]("push", "--force", "origin", f"{sha}:refs/tags/stable")
    assert remote(repo, "nightly") == before
    assert run(repo, *args, "--promote", "--stable-before", before).returncode == 0
    assert remote(repo, "stable") == remote(repo, "nightly") == sha


def test_newer_commit_with_older_version_is_not_admitted(repo):
    published = candidate(repo, version="0.5.8")
    repo[1]("push", "--force", "origin", f"{published}:refs/tags/stable")
    older_version = candidate(repo, version="0.5.7")
    result = run(repo, "release_candidate.py", "v0.5.7", older_version, "--create")
    assert result.returncode != 0
    assert remote(repo, "v0.5.7") == ""
    assert remote(repo, "stable") == published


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


@pytest.fixture
def formal_release(repo, monkeypatch):
    monkeypatch.chdir(repo[0])
    monkeypatch.syspath_prepend(str(ROOT / "scripts/ci"))
    import release_candidate

    version = "0.5.7"
    sha = candidate(repo, version=version)
    before = remote(repo, "stable")
    assert run(repo, "release_candidate.py", f"v{version}", sha, "--create").returncode == 0
    manifest = wheel_manifest(release_candidate, version)
    digest = hashlib.sha256(manifest).hexdigest()
    for key, value in {
        "GITHUB_REPOSITORY": "example/mobe", "GITHUB_RUN_ID": "41", "STAGED_RUN_ID": "51",
        "STAGED_RUN_ATTEMPT": "3", "STAGED_ARTIFACT_ID": "61", "STAGED_MANIFEST_SHA256": digest,
    }.items():
        monkeypatch.setenv(key, value)
    return release_candidate, version, sha, before, manifest


def wheel_manifest(release_candidate, version):
    return "".join(
        f"{'f' * 64}  mobe-{version}-cp312-abi3-{row[0]}.whl\n" for row in release_candidate.TARGETS.values()
    ).encode("ascii")


def test_release_reuses_original_binding_without_editing_published_release(formal_release, monkeypatch, tmp_path):
    candidate_release, version, sha, before, _manifest = formal_release
    tag = f"v{version}"
    notes = tmp_path / "notes.md"
    notes.write_text("Release notes.\n")
    binding = None
    writes = []

    def create(argv, *, check, timeout):
        nonlocal binding
        assert check and timeout
        assert argv[:4] == ["gh", "release", "create", tag]
        assert "--latest=false" in argv and "--verify-tag" in argv
        binding = candidate_release.expected_binding(before, "41")
        assert notes.read_text().endswith(binding.line() + "\n")
        writes.append(argv)

    with monkeypatch.context() as patch:
        patch.setattr(candidate_release, "release_binding", lambda _tag: binding)
        patch.setattr(candidate_release, "subprocess", SimpleNamespace(run=create))
        candidate_release.ensure_release(tag, sha, notes, before)
        candidate_release.ensure_release(tag, sha, notes, before)
        patch.setenv("STAGED_ARTIFACT_ID", "62")
        with pytest.raises(RuntimeError, match="original formal run and wheel stage binding"):
            candidate_release.ensure_release(tag, sha, notes, before)
    assert len(writes) == 1


@pytest.mark.parametrize("fault", ["", "completed-parent", "wrong-attempt", "wrong-repo", "changed-ref",
                                   "different-binding", "later-public-version", "different-public-bytes"])
def test_wheel_writes_require_active_formal_attempt_and_current_generation(formal_release, repo, monkeypatch, fault):
    candidate_release, version, sha, before, manifest = formal_release
    tag = f"v{version}"
    parent = {
        "id": 41, "run_attempt": 2, "status": "in_progress", "event": "workflow_dispatch",
        "head_branch": "dev", "path": ".github/workflows/release-tag.yml",
        "display_title": f"release-tag {tag} {sha} dry_run=false", "head_repository": {"full_name": "example/mobe"},
        "head_sha": sha,
    }
    if fault == "completed-parent":
        parent["status"] = "completed"
    if fault == "wrong-attempt":
        parent["run_attempt"] = 1
    if fault == "wrong-repo":
        parent["head_repository"] = {"full_name": "other/mobe"}
    if fault == "changed-ref":
        repo[1]("push", "--force", "origin", f"{repo[2][1]}:refs/tags/stable")
    if fault == "later-public-version":
        manifest = wheel_manifest(candidate_release, "0.5.8")
    if fault == "different-public-bytes":
        manifest = manifest.replace(b"f" * 64, b"0" * 64)
    binding = candidate_release.expected_binding(before, "41")
    if fault == "different-binding":
        monkeypatch.setenv("STAGED_ARTIFACT_ID", "62")
    monkeypatch.setattr(candidate_release, "gh", lambda _endpoint: json.dumps(parent))
    monkeypatch.setattr(candidate_release, "release_binding", lambda _tag: binding)
    monkeypatch.setattr(candidate_release, "read_manifest", lambda _url: manifest)
    args = (sha, version, before, "41", "2")
    if fault:
        with pytest.raises(RuntimeError):
            candidate_release.check_publication(*args)
    else:
        candidate_release.check_publication(*args)


@pytest.mark.parametrize("fault", ["", "github", "r2", "require-published"])
def test_formal_promotion_readback_uses_bound_manifests(formal_release, monkeypatch, fault):
    candidate_release, version, sha, before, manifest = formal_release
    tag = f"v{version}"
    github = f"https://github.example/example/mobe/releases/download/{tag}/SHA256SUMS"
    r2 = candidate_release.R2_MANIFEST
    results = {github: manifest, r2: manifest}
    if fault in ("github", "r2"):
        results[github if fault == "github" else r2] = b"another publication"
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.example")
    monkeypatch.setattr(candidate_release, "release_binding", lambda _tag: candidate_release.expected_binding(before, "41"))
    monkeypatch.setattr(candidate_release, "read_manifest", results.__getitem__)
    if fault:
        with pytest.raises(RuntimeError, match="differs from|no longer points"):
            candidate_release.verify_publication(tag, sha, before, require_published=fault == "require-published")
    else:
        candidate_release.verify_publication(tag, sha, before, require_published=False)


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
    for field in ("staged_run_id", "staged_run_attempt", "staged_manifest_sha256", "staged_artifact_id",
                  "stable_before"):
        assert f"inputs[{field}]=${field.upper()}" in dispatch["run"]
    for field in ("run_id", "run_attempt"):
        assert f"inputs[formal_{field}]=${{GITHUB_{field.upper()}}}" in dispatch["run"]
    assert 'gh run watch "$id"' in dispatch["run"]
    assert '.run_attempt == 1' in dispatch["run"]
    assert '.conclusion == "success"' in dispatch["run"]
    assert '.path == ".github/workflows/wheel-release.yml"' in dispatch["run"]
    assert r'wheel-release stable \($sha) dry_run=false' in dispatch["run"]
    assert '/attempts/1/jobs' in dispatch["run"]
    assert '$jobs[0].conclusion == "success"' in dispatch["run"]
    release_steps = jobs["releases"]["steps"]
    command = next(step["run"] for step in release_steps if "--create-release" in step.get("run", ""))
    assert '--create-release "$RUNNER_TEMP/release-notes.md"' in command
    promote = jobs["promote"]
    assert set(promote["needs"]) == {"tags", "dispatch"}
    promote_steps = promote["steps"]
    verify = next(i for i, s in enumerate(promote_steps) if "--verify-publication" in s.get("run", ""))
    app = next(i for i, s in enumerate(promote_steps) if s.get("id") == "app")
    write = next(i for i, s in enumerate(promote_steps) if "--promote" in s.get("run", ""))
    assert verify < app < write
    assert promote_steps[app]["with"]["permission-contents"] == "write"
    assert job_permission_offenders(flow, path.name) == []
