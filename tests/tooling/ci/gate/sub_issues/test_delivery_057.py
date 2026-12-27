"""Exercise delivery admission against a real, isolated commit graph."""

import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.ci import check_design_first as guard

LINE = "intg/057-delivery"
REPO = "org/project"
FILES = [{"filename": "src/module.py"}]
MILESTONE = {"number": 1, "title": "0.5.7", "state": "open"}


@pytest.fixture
def delivery(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        command = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *args]
        return subprocess.check_output(command, text=True).strip()

    git("init", "--quiet")
    tree = git("write-tree")

    def commit(message, *parents):
        return git("commit-tree", tree, "-m", message, *(value for p in parents for value in ("-p", p)))

    anchor = commit("anchor")
    base = commit("delivery", anchor)
    head = commit("repair", base)
    monkeypatch.setattr(guard, "DELIVERY_ANCHOR", anchor, raising=False)
    pr = {
        "base": {"ref": LINE, "sha": base}, "head": {"ref": "fix/test", "sha": head},
        "title": "fix: repair", "body": "Issue: #23\nPart-of: #23", "changed_files": 1,
    }
    issue = {
        "number": 23, "repository_url": f"https://api.github.com/repos/{REPO}", "labels": [],
        "sub_issues_summary": {"total": 0}, "milestone": MILESTONE.copy(),
    }
    api = Mock(return_value=issue)
    return SimpleNamespace(pr=pr, issue=issue, api=api, commit=commit, base=base, head=head, anchor=anchor)


@pytest.mark.parametrize("action", ["Part-of", "Closes"])
def test_delivery_requires_issue_without_dev_auto_close(delivery, action):
    delivery.pr["body"] = f"Issue: #23\n{action}: #23"
    assert guard.check(delivery.pr, FILES, REPO, delivery.api) is None
    delivery.api.assert_called_once_with("issues/23")


@pytest.mark.parametrize("milestone", [
    None, {}, dict(MILESTONE, title="0.5.8"), dict(MILESTONE, number=2), dict(MILESTONE, state="closed"),
])
def test_delivery_requires_the_open_release_milestone(delivery, milestone):
    delivery.issue["milestone"] = milestone
    with pytest.raises(ValueError, match="0.5.7"):
        guard.check(delivery.pr, FILES, REPO, delivery.api)


@pytest.mark.parametrize("bad", ["stale", "merge", "unrelated", "dev", "invalid", "missing"])
def test_delivery_rejects_history_outside_one_linear_patch_series(delivery, bad):
    pr = delivery.pr
    other = delivery.commit("other", delivery.anchor)
    if bad == "merge":
        pr["head"]["sha"] = delivery.commit("merge", delivery.head, other)
    elif bad == "stale":
        pr["head"]["sha"] = other
    elif bad == "unrelated":
        pr["base"]["sha"] = delivery.commit("orphan")
        pr["head"]["sha"] = delivery.commit("wrong", pr["base"]["sha"])
    elif bad == "dev":
        pr["head"]["ref"] = "dev"
    else:
        pr["head"]["sha"] = "--all" if bad == "invalid" else "f" * 40
    with pytest.raises(ValueError, match="交付"):
        guard.check(pr, FILES, REPO, delivery.api)
    delivery.api.assert_not_called()


@pytest.mark.parametrize("bad", ["design", "empty", "files", "parent", "pr", "summary", "ci"])
def test_delivery_still_checks_the_specific_task_and_design(delivery, bad):
    if bad == "design":
        delivery.pr["title"] = "feat: add tool"
    elif bad == "empty":
        delivery.pr["body"] = ""
    elif bad == "files":
        delivery.pr["changed_files"] = 2
    elif bad == "parent":
        delivery.issue["sub_issues_summary"]["total"] = 2
    elif bad == "pr":
        delivery.issue["pull_request"] = {}
    else:
        number = 3139 if bad == "summary" else 3153
        delivery.issue["number"] = number
        delivery.pr["body"] = f"Issue: #{number}\nPart-of: #{number}"
    with pytest.raises(ValueError):
        guard.check(delivery.pr, FILES, REPO, delivery.api)


def test_delivery_does_not_expand_to_other_lines_or_change_dev(delivery):
    delivery.issue["milestone"] = None
    delivery.pr["base"]["ref"] = "intg/extra"
    guard.check(delivery.pr, FILES, REPO, delivery.api)
    delivery.api.assert_not_called()
    delivery.pr["base"]["ref"] = "dev"
    guard.check(delivery.pr, FILES, REPO, delivery.api)
    delivery.api.assert_called_once_with("issues/23")


@pytest.mark.parametrize("side,key", [("base", "sha"), ("base", "ref"), ("head", "sha"), ("head", "ref")])
def test_delivery_rechecks_head_and_base_against_event(delivery, side, key):
    pr = delivery.pr
    guard.check_delivery_event(pr, {"pull_request": pr})
    event = {"pull_request": {**pr, side: {**pr[side], key: "different"}}}
    with pytest.raises(ValueError, match="已变动"):
        guard.check_delivery_event(pr, event)
