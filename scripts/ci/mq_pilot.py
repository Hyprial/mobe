"""Verify a single same-repository merge queue pilot fixture against Git and live PR data."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

if __package__:
    from . import docs_only
else:
    import docs_only

BRANCH = "mq-pilot"
QUEUE_PREFIX = "refs/heads/gh-readonly-queue/mq-pilot/"
FIXTURE_BRANCH = re.compile(r"mq-pilot-(?:a|b|c|d|rollback)")
FIXTURE_B_MARKER = "<!-- mq-pilot: reject candidate B -->"
SHA = re.compile(r"[0-9a-f]{40}")


def fixture_path(head_ref: str) -> str:
    if not FIXTURE_BRANCH.fullmatch(head_ref):
        raise ValueError("expected an approved mq-pilot fixture branch")
    return f"docs/design/{head_ref}.md"


def check_fixture_files(pr: dict, files: list[dict]) -> str:
    path = fixture_path(pr["head"]["ref"])
    if (pr["changed_files"] != 1 or len(files) != 1 or files[0].get("filename") != path
            or files[0].get("status") not in {"added", "modified"} or "previous_filename" in files[0]):
        raise ValueError(f"pilot PR must change only {path}")
    return path


def exact_sha(sha: str) -> str:
    if not SHA.fullmatch(sha) or sha == "0" * 40:
        raise ValueError("invalid pilot SHA")
    return sha


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=root, check=True, capture_output=True, text=True, timeout=60,
    ).stdout


def gh(repo: str, endpoint: str, *, paginate: bool = False) -> Any:
    flags = ["--paginate", "--slurp"] if paginate else []
    data = json.loads(subprocess.run(
        ["gh", "api", "--method", "GET", *flags, f"repos/{repo}/{endpoint}"],
        check=True, capture_output=True, timeout=60,
    ).stdout)
    if paginate:
        if not isinstance(data, list) or not data or any(not isinstance(page, list) for page in data):
            raise ValueError("invalid GitHub pagination response")
        return [item for page in data for item in page]
    return data


def matches_repo(repo: dict, expected: dict) -> bool:
    return repo is not None and all(repo[key] == expected[key] for key in ("id", "full_name"))


def matches_pr(pr: dict, repo: dict, head_sha: str) -> bool:
    return (pr["state"] == "open" and pr["base"]["ref"] == BRANCH and pr["head"]["sha"] == head_sha
            and all(matches_repo(pr[side]["repo"], repo) for side in ("base", "head")))


def check_tree(root: Path, base: str, target: str, path: str) -> None:
    if docs_only.changed_paths(root, base, target) != (path,):
        raise ValueError(f"expected only {path} in the Git diff")
    entry = git(root, "ls-tree", target, "--", path)
    if not entry.startswith("100644 blob "):
        raise ValueError(f"expected a regular non-executable Markdown blob at {path}")


def verify(root: Path, event: dict, env: Mapping[str, str]) -> tuple[str, dict, list[dict]]:
    repo = event["repository"]
    if repo["full_name"] != env["GITHUB_REPOSITORY"] or str(repo["id"]) != env["GITHUB_REPOSITORY_ID"]:
        raise ValueError("pilot event repository mismatch")
    event_name = env["GITHUB_EVENT_NAME"]
    comparison = docs_only.event_diff(root, event, event_name)
    base = exact_sha(comparison.parent_sha)
    head = exact_sha(comparison.head_sha)
    merge = exact_sha(comparison.merge_sha)
    if comparison.base_ref != BRANCH or merge != env["GITHUB_SHA"]:
        raise ValueError("pilot base or checkout SHA mismatch")
    name = repo["full_name"]
    if event_name == "merge_group":
        ref = event["merge_group"]["head_ref"]
        if ref != env["GITHUB_REF"] or not ref.startswith(QUEUE_PREFIX):
            raise ValueError("pilot queue ref mismatch")
        if gh(name, f"git/ref/{quote(ref.removeprefix('refs/'))}")["object"]["sha"] != merge:
            raise ValueError("pilot queue ref no longer points to the event candidate")
        open_prs = gh(name, f"pulls?state=open&base={BRANCH}&per_page=100", paginate=True)
        members = [pr for pr in open_prs if matches_pr(pr, repo, head)]
        if len(members) != 1:
            raise ValueError(f"expected one live PR matching the candidate's second parent, got {len(members)}")
        number = members[0]["number"]
        target = merge
    else:
        if event.get("action") not in {"opened", "synchronize", "reopened", "edited"}:
            raise ValueError("unexpected pilot PR action")
        pr = event["pull_request"]
        number = pr["number"]
        if (not matches_pr(pr, repo, head) or pr["base"]["sha"] != base
                or env["GITHUB_REF"] != f"refs/pull/{number}/merge"):
            raise ValueError("pilot PR event does not match the test merge")
        target = head
    if type(number) is not int or number < 1:
        raise ValueError("invalid pilot PR number")
    pr = gh(name, f"pulls/{number}")
    if pr["number"] != number or not matches_pr(pr, repo, head):
        raise ValueError("live PR no longer matches the pilot candidate")
    if event_name == "pull_request" and pr["head"]["ref"] != event["pull_request"]["head"]["ref"]:
        raise ValueError("pilot PR source branch changed")
    files = gh(name, f"pulls/{number}/files?per_page=100", paginate=True)
    path = check_fixture_files(pr, files)
    source_base = exact_sha(git(root, "merge-base", base, head).strip())
    check_tree(root, source_base, head, path)
    check_tree(root, base, merge, path)
    marker = FIXTURE_B_MARKER in git(root, "show", f"{merge}:{path}").splitlines()
    if marker != (pr["head"]["ref"] == "mq-pilot-b"):
        raise ValueError("the pilot B marker must appear on fixture B only")
    return target, pr, files


def snapshot(pr: dict, files: list[dict]) -> list:
    refs = [[pr[side]["ref"], pr[side]["sha"], pr[side]["repo"]["id"]] for side in ("base", "head")]
    fields = [pr[key] for key in ("number", "body", "title", "created_at", "changed_files")]
    return [fields, refs, pr["user"]["login"], files]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, default=Path.cwd())
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--confirm", type=Path)
    args = parser.parse_args()
    try:
        env = os.environ
        event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        target, pr, files = verify(args.candidate, event, env)
        if args.snapshot:
            args.snapshot.write_text(json.dumps(snapshot(pr, files)), encoding="utf-8")
            args.snapshot.with_name("pilot-pr.json").write_text(json.dumps(pr), encoding="utf-8")
            args.snapshot.with_name("pilot-files.json").write_text(json.dumps(files), encoding="utf-8")
            with Path(env["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
                output.write(f"PILOT_PR_NUMBER={pr['number']}\n")
        if args.confirm:
            previous = json.loads(args.confirm.read_text(encoding="utf-8"))
            if previous != snapshot(pr, files):
                raise ValueError("live contribution evidence changed during verification")
            if env["GITHUB_EVENT_NAME"] == "merge_group" and pr["head"]["ref"] == "mq-pilot-b":
                raise ValueError("pilot B policy: marked fixture is rejected at the merge group contribution check")
        with Path(env["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            output.write(f"sha={target}\n")
        print(f"mq-pilot: verified PR #{pr['number']} for {target}")
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(f"mq-pilot: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
