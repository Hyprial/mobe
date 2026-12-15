"""Real local git history, recorded dispatches and offline Actions responses."""
import json
import subprocess

import pytest

from tests.tooling.release.track.nightly.test_nightly_promote import (
    REPO, evidence_run, good_evidence, hub as hub, output_of, summary_of,
)
from tests.tooling.release.track.test_release_tracks import move, remote, repo as repo

FULL = "nightly-full.yml"
LARK = "e2e-lark-credentialed.yml"
MAC = "e2e-macos-isolated.yml"
PROMOTE = "release-nightly-promote.yml"
IDS = {FULL: 101, LARK: 103, MAC: 104}


@pytest.fixture
def chain(hub, monkeypatch):
    promoter, github, local, files, _ = hub
    import nightly_auto as auto

    candidate, later = local[2][1:]
    github.listings = good_evidence(candidate, later)
    for name, run_id in IDS.items():
        run = github.listings[name][0]
        run.update(head_sha=later, event="workflow_dispatch")
        if name == FULL:
            run["display_title"] = f"nightly-full {candidate}"
        github.runs[run_id] = run
    github.runs[105] = evidence_run(
        105, PROMOTE, later, event="workflow_dispatch",
        title=f"release-nightly-promote {candidate} dry_run=false",
    )

    def dispatch(*argv):
        endpoint = next(arg for arg in argv if arg.startswith("repos/"))
        assert "--method" in argv and argv[argv.index("--method") + 1] == "POST"
        assert endpoint.startswith(f"repos/{REPO}/actions/workflows/") and endpoint.endswith("/dispatches")
        workflow = endpoint.split("/")[-2]
        assert "ref=dev" in argv
        fields = dict(arg.split("=", 1) for arg in argv if arg.startswith("inputs["))
        github.dispatches.append((workflow, fields))
        return json.dumps({"workflow_run_id": (IDS | {PROMOTE: 105})[workflow]})

    monkeypatch.setattr(auto, "gh", dispatch)
    monkeypatch.setattr(auto, "sleep", lambda seconds: None)
    monkeypatch.setattr(auto, "GATE_READS", 3)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/dev")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_SHA", candidate)
    monkeypatch.setenv("DRY_RUN", "")
    return auto, promoter, github, local, files, candidate


@pytest.mark.parametrize("manual", [None, "true", "false"])
def test_candidate_is_event_sha_even_after_another_push(chain, manual, monkeypatch):
    auto, _, github, local, files, candidate = chain
    dry = manual or "false"
    if manual:
        monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
        monkeypatch.setenv("DRY_RUN", manual)
        github.runs[105]["display_title"] = f"release-nightly-promote {candidate} dry_run={dry}"
    assert auto.main() == 0
    assert len(github.dispatches) == 4
    assert dict(github.dispatches[:-1]) == {name: {"inputs[sha]": candidate} for name in IDS}
    workflow, inputs = github.dispatches[-1]
    assert workflow == PROMOTE
    assert inputs["inputs[sha]"] == candidate and inputs["inputs[dry_run]"] == dry
    assert json.loads(inputs["inputs[evidence]"]) == IDS
    summary = summary_of(files)
    assert candidate in summary and all(str(i) in summary for i in range(101, 106))
    assert remote(local, "nightly") == local[2][0]


def test_unchanged_peeled_tag_skips_every_dispatch(chain):
    auto, _, github, local, files, candidate = chain
    move(local, "nightly", "refs/tags/v0.5.5.1")
    assert auto.main() == 0
    assert github.dispatches == []
    assert "no new candidate" in summary_of(files) and candidate in summary_of(files)


@pytest.mark.parametrize("key,value", [
    ("GITHUB_REF", "refs/heads/feature"), ("GITHUB_SHA", "bad"), ("GITHUB_SHA", "f" * 40),
    ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
])
def test_invalid_context_or_missing_manual_mode_never_dispatches(chain, monkeypatch, key, value):
    auto, _, github, _, files, _ = chain
    monkeypatch.setenv(key, value)
    assert auto.main() != 0
    assert not github.dispatches and "FAIL" in summary_of(files)


@pytest.mark.parametrize("run_id,changes", [
    (101, {"conclusion": "failure"}), (103, {"conclusion": "cancelled"}),
    (104, {"conclusion": "skipped"}), (103, {"display_title": "wrong sha"}),
    (101, {"display_title": "nightly-full " + "0" * 40}), (104, {"head_branch": "other"}),
    (101, {"event": "push"}), (103, {"path": ".github/workflows/other.yml"}),
    (104, {"head_repository": {"full_name": "fork/repo"}}), (101, {"head_sha": "bad"}),
    (103, {"status": "queued"}), (104, {"id": 1234}),
    (105, {"conclusion": "failure"}), (105, {"display_title": "wrong mode"}),
])
def test_fresh_failure_or_wrong_run_never_uses_old_green(chain, run_id, changes):
    auto, _, github, local, files, candidate = chain
    github.listings = good_evidence(candidate, local[2][-1])
    github.runs[run_id].update(changes)
    assert auto.main() != 0
    workflow = {**{v: k for k, v in IDS.items()}, 105: PROMOTE}[run_id]
    assert workflow in summary_of(files) and "FAIL" in summary_of(files)
    if run_id != 105:
        assert PROMOTE not in dict(github.dispatches)


@pytest.mark.parametrize("mode", ["red", "missing", "not-covered"])
def test_latest_dev_gate_blocks_before_promoter_dispatch(chain, mode):
    auto, _, github, local, files, _ = chain
    gates = github.listings["gate.yml"]
    if mode == "red":
        gates.insert(0, gates[0] | {"conclusion": "failure", "id": 111})
    elif mode == "missing":
        gates.clear()
    else:
        gates[0]["head_sha"] = local[2][0]
    assert auto.main() != 0
    assert "gate.yml" in summary_of(files) and PROMOTE not in dict(github.dispatches)


@pytest.mark.parametrize("reply", ["{}", "bad-json", '{"workflow_run_id":true}', '{"workflow_run_id":0}', None])
def test_dispatch_error_names_the_item_and_stops(chain, monkeypatch, reply):
    auto, _, github, _, files, _ = chain

    def fail(*args):
        if reply is None:
            raise subprocess.CalledProcessError(1, ["gh"])
        return reply

    monkeypatch.setattr(auto, "gh", fail)
    assert auto.main() != 0
    assert FULL in summary_of(files) and not github.dispatches


def test_automated_admission_rechecks_fresh_runs_including_pinned_full(chain):
    _, promoter, _, _, files, candidate = chain
    assert promoter.main(["admit", candidate, "--evidence", json.dumps(IDS)]) == 0
    assert "ready=true" in output_of(files) and summary_of(files).count("PASS") == 4


@pytest.mark.parametrize("item", [FULL, LARK, MAC, "gate.yml"])
def test_automated_not_ready_fails_even_with_other_successes(chain, item):
    _, promoter, github, local, files, candidate = chain
    github.listings = good_evidence(candidate, local[2][-1])
    if item == "gate.yml":
        github.listings[item][0]["conclusion"] = "failure"
    else:
        github.runs[IDS[item]]["conclusion"] = "failure"
    assert promoter.main(["admit", candidate, "--evidence", json.dumps(IDS)]) != 0
    assert "ready=false" in output_of(files) and f"RED `{item}`" in summary_of(files)


@pytest.mark.parametrize("bad", ["{}", "{", "[]", json.dumps(IDS | {LARK: True}), json.dumps(IDS | {MAC: -1})])
def test_bad_bindings_do_not_fall_back_to_listing(chain, bad):
    _, promoter, _, _, files, candidate = chain
    assert promoter.main(["admit", candidate, "--evidence", bad]) != 0
    assert "ready=true" not in output_of(files)


def test_manual_admission_matches_tested_commit_and_never_workflow_head(hub):
    promoter, github, local, files, _ = hub
    tested, head = local[2][1:]
    github.listings = good_evidence(tested, head)
    full = evidence_run(201, FULL, head, event="workflow_dispatch", title=f"nightly-full {tested}")
    github.listings[FULL] = [full]
    assert promoter.main(["admit", tested]) == 0
    assert "ready=true" in output_of(files)
    github.listings = good_evidence(head, head)
    github.listings[FULL] = [full]
    assert promoter.main(["admit", head]) == 0
    assert output_of(files).endswith("ready=false\n")


def test_malformed_run_record_names_the_failed_item(chain):
    auto, _, github, _, files, _ = chain
    github.runs[IDS[MAC]] = None
    assert auto.main() != 0
    assert MAC in summary_of(files) and "FAIL" in summary_of(files)
    assert PROMOTE not in dict(github.dispatches)


def test_gate_with_missing_run_id_is_not_evidence(chain):
    auto, _, github, _, files, _ = chain
    del github.listings["gate.yml"][0]["id"]
    assert auto.main() != 0
    assert "gate.yml" in summary_of(files) and PROMOTE not in dict(github.dispatches)


@pytest.mark.parametrize("result", ["success", "failure"])
def test_newest_covering_result_survives_cancellations_and_unrelated_heads(chain, result):
    auto, promoter, github, local, files, candidate = chain
    gate = github.listings["gate.yml"][0]
    github.listings["gate.yml"] = [
        gate | {"id": 110, "conclusion": "cancelled"},
        gate | {"id": 109, "status": "in_progress", "conclusion": None},
        gate | {"id": 108, "conclusion": "skipped"},
        gate | {"id": 107, "conclusion": "failure", "head_sha": local[2][0]},
        gate | {"id": 106, "conclusion": result},
        gate | {"id": 102, "conclusion": "success"},
    ]
    assert auto.main() == int(result == "failure")
    assert (PROMOTE in dict(github.dispatches)) == (result == "success")
    assert promoter.main(["admit", candidate, "--evidence", json.dumps(IDS)]) == int(result == "failure")
    assert summary_of(files).count("`gate.yml` run=106") == 2


@pytest.mark.parametrize("final", ["success", "failure", None])
def test_waits_for_covering_verdict_with_a_deadline_and_stops_on_failure(chain, monkeypatch, final):
    auto, _, github, local, files, _ = chain
    gate = github.listings["gate.yml"][0]
    github.listings["gate.yml"] = [
        gate | {"id": 108, "conclusion": "cancelled"},
        gate | {"id": 107, "head_sha": local[2][0]},
    ]
    sleeps = []

    def tick(seconds):
        sleeps.append(seconds)
        assert len(sleeps) <= 2
        if final:
            github.listings["gate.yml"].insert(0, gate | {"id": 109, "conclusion": final})

    monkeypatch.setattr(auto, "sleep", tick)
    assert auto.main() == int(final != "success")
    assert sleeps == ([60] if final else [60, 60])
    assert (PROMOTE in dict(github.dispatches)) == (final == "success")
    assert ("run=109" if final else "timed out") in summary_of(files)


def test_covering_failure_does_not_wait_for_a_newer_pending_run(chain, monkeypatch):
    auto, _, github, _, files, _ = chain
    gate = github.listings["gate.yml"][0]
    github.listings["gate.yml"] = [
        gate | {"id": 111, "status": "in_progress", "conclusion": None},
        gate | {"id": 110, "conclusion": "failure"},
        gate,
    ]
    monkeypatch.setattr(auto, "sleep", lambda seconds: pytest.fail("waited on red"))
    assert auto.main() == 1
    assert "FAIL (RED) `gate.yml` run=110" in summary_of(files)
    assert PROMOTE not in dict(github.dispatches)


def test_cancelled_page_cannot_hide_a_covering_failure(chain, monkeypatch):
    auto, promoter, github, _, files, _ = chain
    gate = github.listings["gate.yml"][0]
    gh = promoter.gh

    def paged(*args):
        if any(arg.endswith("/gate.yml/runs") for arg in args) and "page=2" not in args:
            return json.dumps({"workflow_runs": [
                gate | {"id": 300 - i, "conclusion": "cancelled"} for i in range(100)
            ]})
        return gh(*args)

    github.listings["gate.yml"] = [gate | {"conclusion": "failure"}]
    monkeypatch.setattr(promoter, "gh", paged)
    monkeypatch.setattr(auto, "sleep", lambda seconds: pytest.fail("missed a covering failure"))
    assert auto.main() == 1
    assert "FAIL (RED) `gate.yml` run=102" in summary_of(files)
    assert PROMOTE not in dict(github.dispatches)
