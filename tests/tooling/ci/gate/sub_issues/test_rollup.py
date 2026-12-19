"""Exercise both event paths without a token or any GitHub writes."""

from copy import deepcopy

import pytest

from tests.support.ci_download import gate_scope_policy as scope
from tests.support.ci_download import github_gate_policy as policy

REPO = "org/project"
URL = f"https://api.github.com/repos/{REPO}"
SHA = "a" * 40
SIGNAL = "sub-issue-merge.yml"
WRITER = "sub-issue-rollup.yml"
TIME = "2026-12-19T01:00:00Z"


def workflow(name):
    return policy.load((policy.WORKFLOW_DIR / name).read_text())


def test_merge_signal_needs_no_write_or_fork_checkout():
    source, writer = workflow(SIGNAL), workflow(WRITER)
    assert policy.triggers(source) == {"pull_request": {"types": ["closed"], "branches": ["dev"]}}
    assert source["permissions"] == {"contents": "read"}
    assert "github.event.pull_request.number" in source["run-name"]
    assert "github.event.pull_request.merge_commit_sha" in source["run-name"]
    assert "uses" not in str(source["jobs"]) and "write" not in str(source["jobs"])
    assert policy.triggers(writer) == {"workflow_run": {"workflows": [source["name"]], "types": ["completed"]},
                            "issues": {"types": ["closed", "reopened"]}}
    assert writer["permissions"] == {"contents": "read"}
    job = writer["jobs"]["rollup"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "read", "issues": "write"}
    assert job["steps"][0]["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
    assert "download-artifact" not in str(job) and "secrets." not in str(job)
    assert job["steps"][-1]["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "python -m scripts.ci.sub_issue_rollup" in job["steps"][-1]["run"]
    assert scope.job_permission_offenders(writer, WRITER) == []
    assert scope.job_permission_offenders(writer, "other.yml")
    for key, change in [("if", "always()"), ("runs-on", "self-hosted")]:
        bad = deepcopy(writer)
        bad["jobs"]["rollup"][key] = change
        assert scope.job_permission_offenders(bad, WRITER)
    policy.triggers(writer)["pull_request"] = {}
    assert scope.job_permission_offenders(writer, WRITER)


def issue(number, state, role=None):
    row = {"number": number, "repository_url": URL, "state": state, "updated_at": TIME,
           "sub_issues_summary": {"total": 0}, "labels": []}
    if role:
        row.update(parent_issue_url=f"{URL}/issues/1", labels=[{"name": role}])
    return row


@pytest.fixture
def data():
    first, last = issue(2, "closed", "design"), issue(3, "open", "impl")
    return {
        "issues/1": {**issue(1, "open"), "sub_issues_summary": {"total": 2}},
        "issues/2": first, "issues/3": last, "issues/1/sub_issues?per_page=100": [[first], [last]],
        "pulls/4": {"number": 4, "merged": True, "merge_commit_sha": SHA, "merged_at": TIME,
                    "updated_at": TIME, "title": "fix: tool", "changed_files": 1,
                    "body": "Issue: #3\nCloses: #3", "base": {"ref": "dev", "repo": {"full_name": REPO}},
                    "head": {"repo": {"full_name": "fork/project"}, "sha": "b" * 40, "ref": "branch"}},
        "pulls/4/files?per_page=100": [[{"filename": "src/tool.py"}]],
    }


def merged():
    return {"action": "completed", "workflow_run": {
        "event": "pull_request", "conclusion": "success", "path": f".github/workflows/{SIGNAL}",
        "display_title": f"PR 4 {SHA}", "head_sha": "b" * 40, "pull_requests": [],
    }}


def changed(number=3, action="closed"):
    return {"action": action, "issue": {"number": number}}


def run(data, event):
    from scripts.ci import sub_issue_rollup

    writes = []

    def update(number, state):
        writes.append((number, state))
        data[f"issues/{number}"]["state"] = state

    sub_issue_rollup.handle(event, REPO, data.__getitem__, update)
    return writes


def test_fork_merge_closes_child_and_rolls_up_even_without_a_second_event(data):
    assert run(data, merged()) == [(3, "closed"), (1, "closed")]
    assert run(data, merged()) == []
    data["issues/1"]["state"] = "open"
    assert run(data, merged()) == [(1, "closed")]


def test_intermediate_and_unmerged_do_not_close(data):
    pr = data["pulls/4"]
    pr["merged"] = False
    assert run(data, merged()) == []
    pr.update(merged=True, body="Issue: #3\nPart-of: #3")
    assert run(data, merged()) == []


@pytest.mark.parametrize("change", [{"event": "push"}, {"path": "another.yml"}, {"conclusion": "failure"},
                                    {"display_title": "PR 4 " + "c" * 40}, {"head_sha": "d" * 40}])
def test_unrelated_or_mismatched_run_cannot_write(data, change):
    event = merged()
    event["workflow_run"].update(change)
    assert run(data, event) == []


def test_merge_revalidates_declaration_and_ignores_later_reopen(data):
    pr = data["pulls/4"]
    pr["body"] = "Issue: #3\nCloses: #1"
    with pytest.raises(ValueError):
        run(data, merged())
    pr["body"] = "Issue: #3\nCloses: #3"
    data["issues/3"]["updated_at"] = "2026-12-20T01:00:00Z"
    data["issues/3/events?per_page=100"] = [[{"event": "reopened", "created_at": "2026-12-20T01:00:00Z"}]]
    assert run(data, merged()) == []
    data["issues/3/events?per_page=100"] = [[{"event": "labeled"}]]
    assert run(data, merged()) == [(3, "closed"), (1, "closed")]


def test_plain_issue_stops_after_one_write_and_post_merge_change_is_not_trusted(data):
    data["issues/3"] = issue(3, "open")
    data["pulls/4"]["updated_at"] = "2026-12-20T01:00:00Z"
    with pytest.raises(ValueError, match="after merge"):
        run(data, merged())
    data["pulls/4"]["updated_at"] = TIME
    assert run(data, merged()) == [(3, "closed")]


def test_reopen_racing_the_parent_write_is_not_lost(data):
    from scripts.ci import sub_issue_rollup

    data["issues/3"]["state"] = "closed"

    def update(number, state):
        data["issues/3"]["state"] = "open"
        data[f"issues/{number}"]["state"] = state

    sub_issue_rollup.handle(changed(), REPO, data.__getitem__, update)
    assert data["issues/1"]["state"] == "open"


def test_parent_uses_live_siblings_not_event_order(data):
    assert run(data, changed(2)) == []
    data["issues/3"]["state"] = "closed"
    assert run(data, changed()) == [(1, "closed")]
    data["issues/3"]["state"] = "open"
    assert run(data, changed(action="reopened")) == [(1, "open")]
    assert run(data, changed()) == []
    assert run(data, changed(1)) == []


@pytest.mark.parametrize("kind", ["empty", "short", "duplicate", "foreign", "bad-state"])
def test_incomplete_or_inconsistent_siblings_do_not_close(data, kind):
    data["issues/3"]["state"] = "closed"
    pages = data["issues/1/sub_issues?per_page=100"]
    if kind == "empty":
        pages.clear()
    elif kind == "short":
        pages.pop()
    elif kind == "duplicate":
        pages[1] = pages[0]
    elif kind == "foreign":
        data["issues/3"]["parent_issue_url"] = "https://api.github.com/repos/other/repo/issues/1"
    else:
        data["issues/2"]["state"] = "unknown"
    with pytest.raises(ValueError):
        run(data, changed(2))
    assert data["issues/1"]["state"] == "open"
