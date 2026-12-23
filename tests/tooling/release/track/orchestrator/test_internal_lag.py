"""GAP 3: a lagging internal commit (``scripts/ci/internal_lag.py``); owner approved 2026-12-21.

A commit internal no longer names is admitted only when it is an ancestor of
the commit internal names, has a green gate run for a push to dev, and is not
behind the internal wheels already public. nightly and stable stay exact. The
track remote is a real bare repository; gh and the public bucket are stand-ins.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from tests.tooling.release.track.orchestrator.test_track_release import hub as hub
from tests.tooling.release.track.test_release_tracks import SCRIPTS, move
from tests.tooling.release.track.test_release_tracks import repo as repo

REPO = "owner/mobe"


@pytest.fixture
def lag(repo, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    monkeypatch.chdir(repo[0])
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    import internal_lag

    state = {"green": {repo[2][1], repo[2][0]}, "public": None}
    monkeypatch.setattr(internal_lag, "green_dev_push_gate", lambda name, sha: name == REPO and sha in state["green"])
    monkeypatch.setattr(internal_lag, "public_sums", lambda: state["public"])
    return internal_lag, repo[2], state


def sums(sha: str) -> bytes:
    return f"{'0' * 64}  mobe-0.5.6+g{sha[:7]}-cp312-abi3-win_amd64.whl\n".encode()


def test_a_green_ancestor_ahead_of_the_public_wheels_is_admitted(lag) -> None:
    module, commits, state = lag
    assert module.admitted("internal", commits[1], commits[2], REPO)
    state["public"] = sums(commits[0])
    assert module.admitted("internal", commits[1], commits[2], REPO)
    state["public"] = sums(commits[1])
    assert module.admitted("internal", commits[1], commits[2], REPO)


@pytest.mark.parametrize("case", ["not-green", "not-ancestor", "behind-public", "nightly", "stable", "exact", "unreadable"])
def test_anything_else_is_not_admitted(lag, case) -> None:
    module, commits, state = lag
    track, sha, current = "internal", commits[1], commits[2]
    if case == "not-green":
        state["green"].clear()
    elif case == "not-ancestor":
        sha, current = commits[2], commits[1]
        state["green"].add(commits[2])
    elif case == "behind-public":
        state["public"] = sums(commits[2])
    elif case in ("nightly", "stable"):
        track = case
    elif case == "exact":
        sha = current
    else:
        state["public"] = b"not a manifest"
    assert not module.admitted(track, sha, current, REPO)


def test_the_gate_lookup_needs_a_successful_dev_push_run_of_gate_in_this_repository(lag, monkeypatch) -> None:
    import importlib

    module = importlib.reload(lag[0])
    sha = lag[1][1]
    good = {"head_sha": sha, "event": "push", "head_branch": "dev", "conclusion": "success",
            "path": ".github/workflows/gate.yml", "repository": {"full_name": REPO}}
    answers = {}
    monkeypatch.setattr(subprocess, "check_output", lambda argv, **kwargs: json.dumps(answers["runs"]))
    answers["runs"] = {"workflow_runs": [good]}
    monkeypatch.delenv("GH_TOKEN", raising=False)
    assert not module.green_dev_push_gate(REPO, sha)
    monkeypatch.setenv("GH_TOKEN", "stand-in-not-a-secret")
    assert module.green_dev_push_gate(REPO, sha)
    for key, value in {"event": "pull_request", "head_branch": "feature", "conclusion": "failure",
                       "path": ".github/workflows/other.yml", "repository": {"full_name": "fork/mobe"},
                       "head_sha": "f" * 40}.items():
        answers["runs"] = {"workflow_runs": [{**good, key: value}]}
        assert not module.green_dev_push_gate(REPO, sha), key
    assert not module.green_dev_push_gate("", sha)


def test_the_publisher_admits_a_lagging_internal_commit_only_through_the_rule(lag, monkeypatch) -> None:
    module, commits, state = lag
    import publish_wheels

    publish_wheels.require_current_track("internal", commits[2])
    publish_wheels.require_current_track("internal", commits[1])
    state["green"].clear()
    with pytest.raises(RuntimeError, match="stale run: internal now at"):
        publish_wheels.require_current_track("internal", commits[1])


def test_the_publisher_keeps_nightly_exact(lag, repo) -> None:
    _module, commits, _state = lag
    import publish_wheels

    move(repo, "nightly", commits[2])
    publish_wheels.require_current_track("nightly", commits[2])
    with pytest.raises(RuntimeError, match="stale run: nightly now at"):
        publish_wheels.require_current_track("nightly", commits[1])


@pytest.mark.parametrize("answer", [True, False])
def test_the_package_clients_admit_asks_the_rule_and_honours_it(repo, monkeypatch, tmp_path, answer) -> None:
    import importlib.util

    from tests.tooling.release.track.test_release_tracks import ROOT

    work, _git, commits = repo
    monkeypatch.chdir(work)
    spec = importlib.util.spec_from_file_location("packaging_admit", ROOT / "scripts/build/client_packaging_manifest.py")
    admit = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(admit)
    asked = []
    monkeypatch.setattr(admit.runpy, "run_path",
                        lambda path: {"admitted": lambda *args: asked.append((Path(path).name, *args)) or answer})
    output = tmp_path / "github-output"
    for key, value in {"EVENT_NAME": "workflow_dispatch", "GITHUB_SHA": commits[2], "GITHUB_REF": "refs/heads/dev",
                       "GITHUB_OUTPUT": str(output), "GITHUB_REPOSITORY": REPO, "INPUT_TRACK": "internal",
                       "INPUT_SIGNING": "formal", "INPUT_SHA": commits[1], "INPUT_PLATFORMS": "macos"}.items():
        monkeypatch.setenv(key, value)
    if answer:
        assert admit.cmd_admit(None) == 0
        assert f"source_sha={commits[1]}" in output.read_text()
    else:
        with pytest.raises(SystemExit, match="track's current commit"):
            admit.cmd_admit(None)
    assert asked == [("internal_lag.py", "internal", commits[1], commits[2], REPO)]


@pytest.mark.parametrize("answer", [0, 1])
def test_the_testflight_admit_asks_the_rule_and_honours_it(repo, tmp_path, answer) -> None:
    import os
    import yaml

    from tests.tooling.release.track.test_release_tracks import ROOT

    work, _git, commits = repo
    workflow = yaml.safe_load((ROOT / ".github/workflows/testflight.yml").read_text(encoding="utf-8"))
    verify = next(step for step in workflow["jobs"]["admit"]["steps"] if step.get("id") == "verify")["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/asked"\nexit {answer}\n')
    (bin_dir / "uv").chmod(0o755)
    output = tmp_path / "github-output"
    output.write_text("")
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "TARGET": commits[1], "TRACK": "internal",
           "GITHUB_SHA": commits[2], "GITHUB_OUTPUT": str(output), "HOME": str(tmp_path)}
    result = subprocess.run(["bash", "-c", verify], cwd=work, env=env, capture_output=True, text=True, timeout=60)
    asked = (tmp_path / "asked").read_text().split()
    assert asked[-4:] == ["scripts/ci/internal_lag.py", "internal", commits[1], commits[2]]
    if answer == 0:
        assert result.returncode == 0, result.stderr
        assert f"sha={commits[1]}" in output.read_text()
    else:
        assert result.returncode != 0 and "The internal track names" in result.stderr
        assert "sha=" not in output.read_text()


def test_a_failed_internal_release_resumes_on_its_commit_after_internal_moved_on(hub, monkeypatch) -> None:
    from tests.tooling.release.track.orchestrator.test_track_release import build, manifest, upload_manifest

    module, fake, repo, tmp_path = hub
    import internal_lag

    work, git, commits = repo
    fake.conclusions["testflight.yml"] = "failure"
    assert build(module, tmp_path) == 1
    upload_manifest(fake, 6100, 1, tmp_path)
    git("commit", "-q", "--allow-empty", "-m", "later")
    newer = git("rev-parse", "HEAD")
    git("push", "-q", "origin", "HEAD:refs/heads/dev")
    move(repo, "internal", newer)
    monkeypatch.setattr(internal_lag, "green_dev_push_gate", lambda name, sha: sha == commits[2])
    monkeypatch.setattr(internal_lag, "public_sums", lambda: None)
    fake.conclusions["testflight.yml"] = "success"
    assert build(module, tmp_path, resume=6100) == 0
    document = manifest(tmp_path)
    assert document["sourceCommit"] == commits[2] and document["status"] == "complete"
    monkeypatch.setattr(internal_lag, "green_dev_push_gate", lambda name, sha: False)
    with pytest.raises(module.PublishError, match="cannot be resumed"):
        build(module, tmp_path, resume=6100)


def test_internal_lag_reads_v2_manifest_when_legacy_holds_windows_at_0_5_5_7(repo, monkeypatch) -> None:
    import urllib.error

    from tests.tooling.release.track.orchestrator.fakes import wheel_sums

    monkeypatch.syspath_prepend(str(SCRIPTS))
    import internal_lag

    work, _git, commits = repo
    monkeypatch.chdir(work)
    monkeypatch.setattr(internal_lag, "green_dev_push_gate", lambda name, sha: True)
    v2 = wheel_sums(commits[0])
    held_legacy = v2.replace(
        f"mobe-0.5.6+g{commits[0][:7]}-cp312-abi3-win_amd64.whl".encode(),
        f"mobe-0.5.5.7+g{commits[2][:7]}-cp312-abi3-win_amd64.whl".encode(),
    )
    seen: list[str] = []

    def serve(url: str) -> bytes:
        seen.append(url)
        if url.endswith("/wheel/internal/SHA256SUMS.v2"):
            return v2
        if url.endswith("/wheel/internal/SHA256SUMS"):
            return held_legacy
        raise AssertionError(url)

    monkeypatch.setattr(internal_lag, "public_manifest", serve)
    assert internal_lag.admitted("internal", commits[1], commits[2], "owner/repo") is True
    assert seen == [f"{internal_lag.PUBLIC_BASE}/wheel/internal/SHA256SUMS.v2"]

    seen.clear()

    def v2_404(url: str) -> bytes:
        seen.append(url)
        if url.endswith("/wheel/internal/SHA256SUMS.v2"):
            raise FileNotFoundError(url)
        return v2

    monkeypatch.setattr(internal_lag, "public_manifest", v2_404)
    assert internal_lag.admitted("internal", commits[1], commits[2], "owner/repo") is True
    assert seen == [
        f"{internal_lag.PUBLIC_BASE}/wheel/internal/SHA256SUMS.v2",
        f"{internal_lag.PUBLIC_BASE}/wheel/internal/SHA256SUMS",
    ]

    seen.clear()

    def v2_500(url: str) -> bytes:
        seen.append(url)
        raise urllib.error.HTTPError(url, 500, "boom", {}, None)

    monkeypatch.setattr(internal_lag, "public_manifest", v2_500)
    assert internal_lag.admitted("internal", commits[1], commits[2], "owner/repo") is False
    assert seen == [f"{internal_lag.PUBLIC_BASE}/wheel/internal/SHA256SUMS.v2"]


def test_internal_lag_works_as_script_package_and_run_path_from_another_cwd(tmp_path) -> None:
    import os
    import sys

    from tests.tooling.release.track.test_release_tracks import ROOT

    script = ROOT / "scripts" / "ci" / "internal_lag.py"
    sha = "a" * 40
    direct = subprocess.run(
        [sys.executable, str(script), "internal", sha, sha],
        cwd=tmp_path, capture_output=True, text=True, timeout=30,
    )
    assert direct.returncode == 1 and "The internal track names" in direct.stderr, direct.stderr

    as_package = subprocess.run(
        [
            sys.executable, "-c",
            "import scripts.ci.internal_lag as m; "
            "assert m.admitted('internal', 'a'*40, 'a'*40, '') is False; "
            "assert callable(m.public_wheel_manifest)",
        ],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True, text=True, timeout=30,
    )
    assert as_package.returncode == 0, as_package.stderr

    via_run_path = subprocess.run(
        [
            sys.executable, "-c",
            f"import runpy; ns = runpy.run_path({str(script)!r}); "
            "assert ns['admitted']('internal', 'a'*40, 'a'*40, '') is False; "
            "assert callable(ns['public_wheel_manifest'])",
        ],
        cwd=tmp_path, env={"PATH": os.environ["PATH"]},
        capture_output=True, text=True, timeout=30,
    )
    assert via_run_path.returncode == 0, via_run_path.stderr
