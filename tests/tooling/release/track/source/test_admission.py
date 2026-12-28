"""Exercise the actual entry points against isolated Git histories and synthetic API replies."""
from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from ..test_formal_release import candidate
from ..test_release_tracks import SCRIPTS, move, remote, repo as repo

TAG = "v1.2.3"
REF = f"refs/heads/release/{TAG}"
REPO = "owner/project"
WHEN = "2026-12-01T00:00:00Z"


@pytest.fixture
def rc(repo, monkeypatch):
    work, git, commits = repo
    monkeypatch.chdir(work)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import release_candidate as formal
    import wheel_release_run as wheels
    from release_tracks import TrackError, Tracks

    def commit(name, data):
        (work / name).write_bytes(data)
        git("add", name)
        git("commit", "-qm", name)
        return git("rev-parse", "HEAD")

    cut = candidate(repo, version=TAG[1:])
    git("checkout", "-qb", "development")
    commit("next", b"later work")
    fix = commit("binary", b"\x00fixed")
    git("checkout", "-qb", "topic")
    side = commit("other", b"second fix")
    git("checkout", "-q", "development")
    git("merge", "--no-ff", "-qm", "merge reviewed fix", side)
    merged = git("rev-parse", "HEAD")
    git("checkout", "-qb", "rc", cut)
    git("cherry-pick", "-x", fix)
    first = git("rev-parse", "HEAD")
    git("cherry-pick", "-x", "-m", "1", merged)
    sha = git("rev-parse", "HEAD")
    git("push", "origin", f"HEAD:{REF}")
    git("checkout", "-q", "development")
    signature = {"wasSignedByGitHub": True, "isValid": True, "state": "VALID", "verifiedAt": WHEN}
    record = {
        "repository": REPO, "tag": TAG, "cut": cut, "candidate": sha,
        "signature": dict(signature), "checkedAt": WHEN,
        "checksRunId": 51, "reviewCommentId": 52,
        "picks": [
            {"source": fix, "commit": first, "pullRequest": 1, "approvalCommentId": 11},
            {"source": merged, "commit": sha, "pullRequest": 2, "approvalCommentId": 12},
        ],
    }
    path = work / ".github/release-candidates" / f"{TAG}.json"
    path.parent.mkdir(parents=True)

    def publish(text=None):
        path.write_text(json.dumps(record) if text is None else text)
        git("add", str(path))
        git("commit", "--allow-empty", "-qm", "review source record")
        git("push", "origin", "HEAD:refs/heads/dev")
        head = git("rev-parse", "HEAD")
        monkeypatch.setenv("GITHUB_SHA", head)
        return head

    head = publish()
    output = work.parent / "output"
    for key, value in {
        "GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/dev", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_OUTPUT": str(output), "SOURCE_SHA": sha, "DRY_RUN": "true", "MOBE_RELEASE_TRACK": "stable",
        "GH_TOKEN": "fixture-read", "RELEASE_SOURCE_TOKEN": "fixture-read",
        "STAGED_RUN_ID": "", "STAGED_RUN_ATTEMPT": "", "STAGED_ARTIFACT_ID": "",
        "STAGED_MANIFEST_SHA256": "", "RELEASE_MANIFEST": "",
    }.items():
        monkeypatch.setenv(key, value)
    api_object = {"__typename": "Commit", "oid": cut, "signature": signature}
    result = {"data": {"repository": {"nameWithOwner": REPO, "object": api_object}}}
    run = {"id": 9, "path": ".github/workflows/wheel-release.yml", "head_branch": "dev",
           "event": "workflow_dispatch", "status": "completed", "conclusion": "success",
           "display_title": f"wheel-release stable {sha} dry_run=true", "head_repository": {"full_name": REPO},
           "head_sha": head, "run_attempt": 2}
    calls = []
    real_run = subprocess.run

    def fake_run(args, **kwargs):
        if args[0] != "gh":
            return real_run(args, **kwargs)
        assert args[:2] == ["gh", "api"]
        calls.append(args[2])
        if args[2] == "graphql":
            assert kwargs["env"]["GH_TOKEN"] == "fixture-read"
            assert "fixture-write" not in kwargs["env"].values()
            assert f"oid={cut}" in args and "owner=owner" in args and "name=project" in args
            data = result
        elif args[2] == f"repos/{REPO}/actions/runs/9":
            data = run
        else:
            assert args[2] == f"repos/{REPO}/actions/runs/9/artifacts"
            data = {"artifacts": [{"id": 17, "expired": False, "name": f"mobe-wheels-stable-{sha}-2"}]}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(data), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    def stage():
        for key, value in {"STAGED_RUN_ID": "9", "STAGED_RUN_ATTEMPT": "2", "STAGED_ARTIFACT_ID": "17",
                           "STAGED_MANIFEST_SHA256": "a" * 64}.items():
            monkeypatch.setenv(key, value)

    def prepare(create=False, resume=False):
        formal.prepare(TAG, record["candidate"], create=create, resume=resume, notes=None)

    return SimpleNamespace(
        git=git, work=work, repo=repo, commits=commits, cut=cut, first=first, sha=sha, head=head,
        side=side, merged=merged, fix=fix, formal=formal, wheels=wheels, TrackError=TrackError, Tracks=Tracks,
        record=record, path=path, calls=calls, result=result, signature=signature, api_object=api_object,
        stage=stage, run=run, output=output, prepare=prepare, publish=publish,
    )


def test_reviewed_release_head_can_be_checked_and_created(rc, monkeypatch):
    rc.prepare()
    assert remote(rc.repo, TAG) == ""
    assert remote(rc.repo, "stable") == rc.commits[0]
    monkeypatch.setenv("GH_TOKEN", "fixture-write")
    rc.prepare(create=True)
    assert all(remote(rc.repo, name) == rc.sha for name in (TAG, "stable", "nightly"))
    assert remote(rc.repo, "internal") == rc.commits[2]
    with pytest.raises(rc.TrackError, match="already exists"):
        rc.prepare(create=True)
    rc.prepare(create=True, resume=True)
    assert rc.calls.count("graphql") >= 3
    assert not rc.git("status", "--porcelain")


def test_reviewed_release_wheel_stage_and_reuse(rc, monkeypatch):
    rc.wheels.admit()
    assert rc.output.read_text().splitlines() == ["version=1.2.3", "base_version=1.2.3"]
    rc.publish()
    rc.stage()
    rc.wheels.admit(rehearsal_tag=TAG)
    assert "artifact_id=17" in rc.output.read_text()
    rc.prepare(create=True)
    monkeypatch.setenv("DRY_RUN", "false")
    rc.wheels.admit()
    assert rc.output.read_text().count("artifact_id=17") == 2


@pytest.mark.parametrize("case", ["missing", "renamed", "behind", "moved", "stable", "tag", "no-stable"])
def test_live_refs_are_required_at_creation(rc, case):
    rc.prepare()
    if case in {"missing", "renamed"}:
        rc.git("push", "origin", f":{REF}")
        if case == "renamed":
            rc.git("push", "origin", f"{rc.sha}:{REF}-base")
    elif case == "behind":
        rc.git("push", "--force", "origin", f"{rc.first}:{REF}")
    elif case == "moved":
        rc.git("push", "--force", "origin", f"{rc.head}:{REF}")
    elif case == "no-stable":
        rc.git("push", "origin", ":refs/tags/stable")
    else:
        move(rc.repo, TAG if case == "tag" else "stable", rc.head)
    with pytest.raises(rc.TrackError):
        rc.prepare(create=True)
    assert remote(rc.repo, TAG) == (rc.head if case == "tag" else "")


@pytest.mark.parametrize("case", ["personal", "invalid", "wrong-state", "absent", "missing", "oid", "type", "repo",
                                  "partial", "time", "integer", "token"])
def test_only_github_signed_cut_is_admitted(rc, case, monkeypatch):
    if case == "personal":
        rc.signature["wasSignedByGitHub"] = False
    elif case == "invalid":
        rc.signature["isValid"] = False
    elif case == "wrong-state":
        rc.signature["state"] = "INVALID"
    elif case == "absent":
        rc.api_object["signature"] = None
    elif case == "missing":
        del rc.signature["wasSignedByGitHub"]
    elif case == "oid":
        rc.api_object["oid"] = rc.sha
    elif case == "type":
        rc.api_object["__typename"] = "Tag"
    elif case == "repo":
        rc.result["data"]["repository"]["nameWithOwner"] = "fork/project"
    elif case == "partial":
        rc.result["errors"] = [{"message": "partial result"}]
    elif case == "time":
        rc.signature["verifiedAt"] = None
    elif case == "integer":
        rc.signature["isValid"] = 1
    else:
        monkeypatch.delenv("RELEASE_SOURCE_TOKEN")
        monkeypatch.delenv("GH_TOKEN")
    with pytest.raises(rc.TrackError):
        rc.prepare()


@pytest.mark.parametrize("case", ["missing", "duplicate-key", "wrong-tag", "repo", "head", "cut", "pick", "order",
                                  "extra", "duplicate", "empty", "side", "approval", "checks", "timestamp", "signature"])
def test_incomplete_or_forged_record_stops_before_tag(rc, case):
    record = rc.record
    picks = record["picks"]
    if case == "missing":
        rc.path.unlink()
        rc.git("commit", "-qam", "remove record")
        rc.git("push", "origin", "HEAD:refs/heads/dev")
        os.environ["GITHUB_SHA"] = rc.git("rev-parse", "HEAD")
    elif case == "duplicate-key":
        rc.publish('{"tag":"ignored",' + json.dumps(record)[1:])
    else:
        if case == "wrong-tag":
            record["tag"] = "v9.9.9"
        elif case == "repo":
            record["repository"] = "fork/project"
        elif case == "head":
            record["candidate"] = rc.first
        elif case == "cut":
            record["cut"] = rc.first
        elif case == "pick":
            picks[0]["commit"] = rc.sha
        elif case == "order":
            picks.reverse()
        elif case == "extra":
            picks.pop()
        elif case == "duplicate":
            picks.append(picks[0])
        elif case == "empty":
            record["picks"] = []
        elif case == "side":
            picks[1]["source"] = rc.side
        elif case == "approval":
            picks[0]["approvalCommentId"] = False
        elif case == "checks":
            record["checksRunId"] = 0
        elif case == "timestamp":
            record["checkedAt"] = "missing"
        else:
            record["signature"]["wasSignedByGitHub"] = 1
        rc.publish()
    with pytest.raises(rc.TrackError):
        rc.formal.prepare(TAG, rc.sha, create=True, notes=None)
    assert remote(rc.repo, TAG) == ""


@pytest.mark.parametrize("case", ["tail", "double", "extra", "binary", "mode", "merge", "empty"])
def test_trailer_cannot_authorize_a_different_tree_or_history(rc, case):
    git = rc.git
    git("checkout", "-q", "rc")
    trailer = f"(cherry picked from commit {rc.merged})"
    if case == "extra":
        (rc.work / "extra").write_text("not reviewed")
        git("add", "extra")
    elif case == "binary":
        (rc.work / "binary").write_bytes(b"\x00changed")
        git("add", "binary")
    elif case == "mode":
        git("update-index", "--chmod=+x", "other")
    elif case == "tail":
        trailer = f"(cherry picked from commit {rc.fix})"
    elif case == "double":
        trailer += "\n" + trailer
    elif case == "merge":
        git("merge", "--no-ff", "-qm", trailer, rc.side)
    elif case == "empty":
        git("read-tree", rc.first)
    if case != "merge":
        git("commit", "--allow-empty", "--amend", "-qm", f"fix\n\n{trailer}")
    changed = git("rev-parse", "HEAD")
    git("push", "--force", "origin", f"HEAD:{REF}")
    git("checkout", "-qf", "development")
    rc.record["picks"][-1]["commit"] = rc.record["candidate"] = changed
    rc.publish()
    with pytest.raises(rc.TrackError):
        rc.prepare(create=True)
    assert remote(rc.repo, TAG) == ""


@pytest.mark.parametrize("track", ["nightly", "internal"])
def test_nonstable_cannot_use_rc(rc, monkeypatch, track):
    monkeypatch.setenv("MOBE_RELEASE_TRACK", track)
    with pytest.raises(subprocess.CalledProcessError):
        rc.wheels.admit()
    assert rc.calls == [] and not rc.output.exists()


@pytest.mark.parametrize("drift", ["bytes", "old", "fork", "absent", "after-merge"])
def test_original_stage_witness_cannot_be_replaced(rc, drift):
    rc.stage()
    if drift == "old":
        rc.run["head_sha"] = rc.fix
    elif drift == "fork":
        rc.run["head_sha"] = rc.sha
    else:
        if drift == "after-merge":
            rc.git("merge", "--no-ff", "-qm", "return exact candidate", rc.sha)
        rc.publish("{}" if drift == "absent" else json.dumps(rc.record, indent=2))
    with pytest.raises((rc.TrackError, subprocess.CalledProcessError)):
        rc.wheels.admit(rehearsal_tag=TAG)
    assert not rc.output.exists()


def test_empty_sequence_does_not_waive_exception_record(rc):
    from release_source import require_release_source

    with pytest.raises(rc.TrackError):
        require_release_source(rc.Tracks(), TAG, rc.cut, rc.cut)


def test_post_tag_consumers_require_real_return_merge(rc, monkeypatch):
    import internal_track
    import stable_release
    from scripts.build import client_packaging_manifest as clients

    rc.prepare(create=True)
    for key, value in {"EVENT_NAME": "workflow_dispatch", "INPUT_SHA": rc.sha, "INPUT_TRACK": "stable",
                       "INPUT_PLATFORMS": "linux", "INPUT_SIGNING": "candidate",
                       "GITHUB_STEP_SUMMARY": str(rc.output.with_suffix(".md"))}.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match="dev history"):
        stable_release.resolve(TAG)
    with pytest.raises(rc.TrackError, match="outside dev history"):
        internal_track.require_dev_history(rc.Tracks(), rc.sha)
    with pytest.raises(subprocess.CalledProcessError):
        clients.cmd_admit(None)
    rc.git("merge", "--no-ff", "-qm", "return candidate", rc.sha)
    rc.publish()
    assert stable_release.resolve(TAG) == rc.sha
    internal_track.require_dev_history(rc.Tracks(), rc.sha)
    assert clients.cmd_admit(None) == 0
    rc.stage()
    rc.wheels.admit(rehearsal_tag=TAG)
    assert "artifact_id=17" in rc.output.read_text()


def test_last_remote_head_read_blocks_drift(rc, monkeypatch):
    original = rc.Tracks.network
    reads = []

    def network(self, *args):
        if args[-1] == REF:
            reads.append(args)
            if len(reads) == 2:
                return f"{rc.first}\\t{REF}"
        return original(self, *args)

    monkeypatch.setattr(rc.Tracks, "network", network)
    with pytest.raises(rc.TrackError, match="exact remote"):
        rc.prepare(create=True)
    assert len(reads) == 2 and not remote(rc.repo, TAG)


def test_git_error_is_not_a_nonancestor_result(rc, monkeypatch):
    def broken(*args):
        raise subprocess.CalledProcessError(128, args)

    monkeypatch.setattr(rc.wheels, "git", broken)
    with pytest.raises(subprocess.CalledProcessError) as failure:
        rc.wheels.require_source("stable", rc.sha)
    assert failure.value.returncode == 128 and rc.calls == []


def test_release_signature_query_has_separate_read_identity():
    jobs = yaml.safe_load((SCRIPTS.parents[1] / ".github/workflows/release-tag.yml").read_text())["jobs"]
    for job in ("candidate", "tags"):
        step, = (s for s in jobs[job]["steps"] if "release_candidate.py" in s.get("run", ""))
        assert step["env"]["RELEASE_SOURCE_TOKEN"] == "${{ github.token }}"
        if job == "tags":
            assert step["env"]["GH_TOKEN"] == "${{ steps.app.outputs.token }}"
