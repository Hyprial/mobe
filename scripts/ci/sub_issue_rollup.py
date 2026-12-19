"""Reconcile native GitHub issues from trusted dev, never from a PR checkout or artifact."""

import json
import os
import re
import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path

from scripts.ci.check_design_first import DEV, check, github, local_issue, parent_number, roles


def merge_target(run: dict, repo: str, api: Callable) -> dict | None:
    if (run["event"] != "pull_request" or run["conclusion"] != "success"
            or run["path"] != ".github/workflows/sub-issue-merge.yml"):
        return None
    match = re.fullmatch(r"PR ([1-9][0-9]*) ([a-f0-9]{40})", run["display_title"])
    if not match:
        return None
    number = int(match[1])
    pr = api(f"pulls/{number}")
    if (pr["number"] != number or pr["merged"] is not True or pr["merge_commit_sha"] != match[2]
            or pr["base"]["ref"] != DEV or pr["base"]["repo"]["full_name"] != repo
            or run["head_sha"] not in {pr["head"]["sha"], pr["merge_commit_sha"]}):
        return None
    files = [row for page in api(f"pulls/{number}/files?per_page=100") for row in page]
    issue = check(pr, files, repo, api)
    if not issue or issue["state"] == "closed":
        return issue
    if pr["updated_at"] > pr["merged_at"]:
        raise ValueError("PR changed after merge; verify the open target manually.")
    if issue["updated_at"] > pr["merged_at"]:
        pages = api(f"issues/{issue['number']}/events?per_page=100")
        if any(row["event"] == "reopened" and row["created_at"] >= pr["merged_at"] for page in pages for row in page):
            return None
    return issue


def reconcile(child: dict, repo: str, api: Callable, update: Callable) -> None:
    if len(roles(child)) != 1:
        return
    number = parent_number(child)
    if not number:
        return
    for _ in range(3):
        state = pending_transition(number, child["number"], repo, api)
        if not state:
            return
        update(number, state)
    raise ValueError("Parent state did not stabilize; recheck the sibling list.")


def pending_transition(number: int, child_number: int, repo: str, api: Callable) -> str | None:
    parent = api(f"issues/{number}")
    local_issue(parent, number, repo)
    pages = api(f"issues/{number}/sub_issues?per_page=100")
    siblings = [row for page in pages for row in page]
    numbers = {row["number"] for row in siblings}
    if (child_number not in numbers or len(numbers) != len(siblings)
            or len(siblings) != parent["sub_issues_summary"]["total"]):
        raise ValueError("Incomplete sub-issue list.")
    for row in siblings:
        local_issue(row, row["number"], repo)
        if parent_number(row) != number or row["state"] not in {"open", "closed"}:
            raise ValueError("Inconsistent sub-issue list.")
    state = "closed" if all(row["state"] == "closed" for row in siblings) else "open"
    return state if state != parent["state"] else None


def handle(event: dict, repo: str, api: Callable, update: Callable) -> None:
    if "workflow_run" in event and event["action"] == "completed":
        target = merge_target(event["workflow_run"], repo, api)
        if not target:
            return
        if target["state"] == "open":
            update(target["number"], "closed")
    elif "issue" in event and event["action"] in {"closed", "reopened"}:
        number = event["issue"]["number"]
        target = api(f"issues/{number}")
        local_issue(target, number, repo)
    else:
        return
    reconcile(target, repo, api, update)


def update_state(repo: str, number: int, state: str) -> None:
    subprocess.run([
        "gh", "api", "--silent", "--method", "PATCH", f"repos/{repo}/issues/{number}", "-f", f"state={state}",
    ], check=True, timeout=60)
    print(f"Issue #{number}: {state}")


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    handle(event, repo, partial(github, repo), partial(update_state, repo))


if __name__ == "__main__":
    main()
