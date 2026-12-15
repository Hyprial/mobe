"""The observed hosted capacity loss may be retried only on the original wheel stage."""
import hashlib
import json

import pytest

from tests.tooling.release.track.nightly.test_nightly_promote import (
    hub as hub, manifest_bytes, output_of, publishes, stages, summary_of,
)
from tests.tooling.release.track.test_release_tracks import repo as repo

LOSS = "The job was not acquired by Runner of type hosted even after multiple attempts"


@pytest.fixture
def capacity(hub, monkeypatch):
    promoter, github, local, files, _ = hub
    import internal_publish

    original = promoter.gh
    github.conclusions["stage"] = "failure"
    github.retries = []
    github.losses = 2
    github.change = lambda response: None
    github.after_retry = lambda run: None
    stale = []

    def api(*args):
        path = next(a for a in args if a.startswith("repos/"))
        if path.endswith("/jobs"):
            run = github.runs[501]
            attempt = run["run_attempt"]
            assert path.endswith(f"/runs/501/attempts/{attempt}/jobs")
            common = dict(status="completed", run_id=501, run_attempt=attempt, head_sha=run["head_sha"])
            jobs = [
                dict(common, id=701, conclusion="cancelled", runner_id=0, steps=[]),
                dict(common, id=702, conclusion="success", runner_id=1, steps=[{"conclusion": "success"}]),
                dict(common, id=703, conclusion="skipped"),
            ]
            response = {"total_count": len(jobs), "jobs": jobs}
            github.change(response)
            return json.dumps(response)
        if path.endswith("/annotations"):
            assert path.endswith("/check-runs/701/annotations")
            notes = [{"annotation_level": "failure", "message": LOSS},
                     {"annotation_level": "notice", "message": "Capacity constraints"}]
            github.change(notes)
            return json.dumps(notes)
        if path.endswith("/rerun-failed-jobs"):
            assert path.endswith("/runs/501/rerun-failed-jobs")
            assert args[args.index("--method") + 1] == "POST"
            run = github.runs[501]
            github.retries.append(run["run_attempt"])
            stale.append(dict(run))
            run["run_attempt"] += 1
            if run["run_attempt"] > github.losses:
                run["conclusion"] = "success"
            github.after_retry(run)
            return ""
        if path.endswith("/runs/501") and stale:
            return json.dumps(stale.pop())
        return original(*args)

    monkeypatch.setattr(internal_publish, "gh", api)
    monkeypatch.setattr(promoter, "gh", api)
    return promoter, github, files, local[2][0]


@pytest.mark.parametrize("losses", [1, 2, 3])
def test_acquisition_retry_waits_for_new_attempt_and_publishes_exact_binding(capacity, losses):
    promoter, github, files, sha = capacity
    github.losses = losses
    assert promoter.main(["publish", sha]) == 0
    assert github.retries == list(range(1, losses + 1))
    assert len(stages(github)) == 1
    publish, = publishes(github)
    assert publish["inputs[sha]"] == sha
    assert publish["inputs[staged_run_id]"] == "501"
    assert publish["inputs[staged_run_attempt]"] == str(losses + 1)
    assert publish["inputs[staged_artifact_id]"] == "1401"
    assert publish["inputs[staged_manifest_sha256]"] == hashlib.sha256(manifest_bytes(sha)).hexdigest()
    assert f"published={sha}" in output_of(files)
    assert f"attempt {losses + 1}" in summary_of(files)


def test_three_retries_are_the_limit(capacity):
    promoter, github, files, sha = capacity
    github.losses = 4
    assert promoter.main(["publish", sha]) == 1
    assert github.retries == [1, 2, 3]
    assert len(stages(github)) == 1 and not publishes(github)
    assert not output_of(files)


@pytest.mark.parametrize("change", [
    lambda rows: rows["jobs"][1].update(conclusion="failure"),
    lambda rows: rows["jobs"][0].update(conclusion="failure"),
    lambda rows: rows["jobs"][0].update(runner_id=99),
    lambda rows: rows["jobs"][0].update(steps=[{"conclusion": "failure"}]),
    lambda rows: rows["jobs"][0].update(run_id=500),
    lambda rows: rows["jobs"][0].update(run_attempt=2),
    lambda rows: rows.update(total_count=4),
    lambda rows: rows["jobs"][0].update(head_sha="e" * 40),
])
def test_test_failure_partial_or_mismatched_jobs_never_retry(capacity, change):
    promoter, github, _, sha = capacity
    github.change = lambda data: change(data) if isinstance(data, dict) else None
    assert promoter.main(["publish", sha]) == 1
    assert not github.retries and not publishes(github)


@pytest.mark.parametrize("change", [
    lambda rows: rows.clear(),
    lambda rows: rows[0].update(message="The operation was canceled."),
    lambda rows: rows[0].update(annotation_level="notice"),
    lambda rows: rows.append({"annotation_level": "failure", "message": "test failed"}),
])
def test_manual_cancellation_and_ambiguous_annotations_never_retry(capacity, change):
    promoter, github, _, sha = capacity
    github.change = lambda data: change(data) if isinstance(data, list) else None
    assert promoter.main(["publish", sha]) == 1
    assert not github.retries and not publishes(github)


@pytest.mark.parametrize("changes", [{"head_sha": "a" * 40}, {"run_attempt": 4}, {"display_title": "wrong"}])
def test_retry_cannot_change_source_or_jump_attempts(capacity, changes):
    promoter, github, _, sha = capacity
    github.losses = 1
    github.after_retry = lambda run: run.update(changes)
    assert promoter.main(["publish", sha]) == 1
    assert github.retries == [1] and not publishes(github)


def test_attempt_changed_while_reading_the_annotations_must_not_be_retried(capacity):
    promoter, github, _, sha = capacity

    def another_rerun(data):
        if isinstance(data, list):
            github.runs[501].update(run_attempt=2, conclusion="failure")

    github.change = another_rerun
    assert promoter.main(["publish", sha]) == 1
    assert not github.retries and not publishes(github)
