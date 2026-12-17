# Decision record (file header; no inline comments by repository rule):
# - KP-213 CI hard gate, dev push audit (audit section 4.4; t1rd ruling on
#   condition 2, 2026-12-07). It runs in the gate on push to dev, so the code
#   is already merged and trusted. A PR-stage gate cannot hold the release:
#   gate.yml and the checkers come from the PR head on pull_request.
# - Only ledger growth needs the audit. Without growth a new wait shows up as
#   an AST finding or a runtime hit outside the ledger, and the gate's own
#   checks already fail on dev.
# - Growth is compared raw (no symbol_mappings): before against after. It is
#   released by either
#   1. a trusted architecture-review success: the latest "no-new-blocking-waits"
#      status on the merged PR's head, created by github-actions[bot], whose
#      target_url is a run of .github/workflows/architecture-review.yml on
#      dev. The review already compared with mappings, so a verified move
#      passes here; or
#   2. an owner forced merge: merged_by is the owner login from
#      vars.ACTOR_TURN_OWNER, and every added or grown site row carries an
#      override for this PR number whose head is one of the PR's commits
#      (pulls/{n}/commits, 100 per page, at most the 250 GitHub lists).
#      The row lives in the PR head's tree and a commit cannot name its own
#      SHA, so the override names an earlier commit of the same PR (#450
#      ledger gap evidence, 2026-12-08). Removed helpers or wiring rows cannot
#      carry an override and fail.
#   An unset owner, a push that is not exactly one merged PR on top of
#   before, a deleted ledger, or any API error fails closed.
"""Dev push audit: ledger growth must come from a reviewed PR or an owner forced merge."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci import actor_turn_waits as rules  # noqa: E402

CONTEXT = "no-new-blocking-waits"
REVIEW_WORKFLOW = ".github/workflows/architecture-review.yml"
REVIEW_BOT = "github-actions[bot]"
RUN_URL = re.compile(r"/actions/runs/(\d+)$")
PULL_COMMIT_PAGES = 3


def valid_sha(value: object) -> bool:
    return isinstance(value, str) and bool(rules.SHA.fullmatch(value)) and set(value) != {"0"}


def growth(base: dict | None, head_bytes: bytes, head: dict) -> list[str]:
    if base is None:
        return rules.first_seed(head_bytes, allowed=True, base_branch="dev")
    return rules.compare_ledgers(base, head)


def reviewed(api: Callable, head_sha: str) -> bool:
    statuses = [item for item in api(f"commits/{head_sha}/statuses?per_page=100") if item["context"] == CONTEXT]
    if not statuses:
        return False
    latest = statuses[0]
    match = RUN_URL.search(latest.get("target_url") or "")
    if latest["state"] != "success" or (latest.get("creator") or {}).get("login") != REVIEW_BOT or not match:
        return False
    run = api(f"actions/runs/{match[1]}")
    return run.get("path") == REVIEW_WORKFLOW and run.get("head_branch") == "dev"


def pull_commits(api: Callable, number: int) -> set[str]:
    shas: set[str] = set()
    for page in range(1, PULL_COMMIT_PAGES + 1):
        batch = api(f"pulls/{number}/commits?per_page=100&page={page}")
        shas.update(item["sha"] for item in batch)
        if len(batch) < 100:
            break
    return shas


def forced(base: dict | None, head: dict, pull: dict, owner: str | None, api: Callable) -> list[str]:
    if not owner:
        return ["owner login is not configured (vars.ACTOR_TURN_OWNER); override cannot be accepted"]
    problems = []
    if (pull.get("merged_by") or {}).get("login") != owner:
        problems.append(f"PR #{pull['number']} was not merged by the owner")
    commits = pull_commits(api, pull["number"])
    before = {rules.site_key(row): row for row in (base or {"sites": []})["sites"]}
    for row in head["sites"]:
        old = before.get(rules.site_key(row))
        grew = old is None or (row["count"] is not None and old["count"] is not None and row["count"] > old["count"])
        override = row["override"] or {}
        if grew and (override.get("pr") != pull["number"] or override.get("head") not in commits
                     or override.get("approvedBy") != "owner"):
            problems.append(f"no override for PR #{pull['number']} naming one of its commits: "
                            f"{rules.label(rules.site_key(row))}")
    if base is not None:
        problems.extend(line for line in rules.compare_ledgers(base, head)
                        if line.startswith(("helper removed", "wiring row removed")))
    return problems


def audit(before: str, after: str, *, api: Callable, owner: str | None,
          ledger_at: Callable[[str], bytes | None]) -> list[str]:
    """Return the reasons this dev push must fail; empty when the ledger did not grow or growth is released."""

    if not valid_sha(before) or not valid_sha(after):
        return [f"fail closed: push before/after must be full 40-hex SHAs, got {before!r} {after!r}"]
    try:
        base_bytes, head_bytes = ledger_at(before), ledger_at(after)
        if head_bytes is None:
            return [] if base_bytes is None else [f"fail closed: {rules.LEDGER} was deleted"]
        head = rules.validate(json.loads(head_bytes))
        base = None if base_bytes is None else rules.validate(json.loads(base_bytes))
        grown = growth(base, head_bytes, head)
        if not grown:
            return []
        parents = [item["sha"] for item in api(f"commits/{after}")["parents"]]
        merged = [pull for pull in api(f"commits/{after}/pulls")
                  if pull.get("merged_at") and pull.get("merge_commit_sha") == after]
        if not parents or parents[0] != before or len(merged) != 1:
            return [*grown, "fail closed: ledger grew in a push that is not exactly one merged PR on top of before"]
        pull = merged[0]
        if reviewed(api, pull["head"]["sha"]):
            return []
        released = forced(base, head, pull, owner, api)
        if not released:
            return []
        return [*grown, f"no trusted {CONTEXT} success on PR #{pull['number']} head {pull['head']['sha']}",
                *released]
    except (rules.LedgerError, ValueError, KeyError, TypeError, IndexError, OSError,
            subprocess.SubprocessError) as error:
        return [f"fail closed: {type(error).__name__}: {error}"]


def gh_api(path: str):
    result = subprocess.run(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"],
                            capture_output=True, text=True, timeout=100, check=True)
    return json.loads(result.stdout)


def git_ledger(sha: str) -> bytes | None:
    if rules.git("cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        raise rules.LedgerError(f"commit {sha} is not available")
    shown = rules.git("show", f"{sha}:{rules.LEDGER}")
    if shown.returncode != 0:
        if rules.git("cat-file", "-e", f"{sha}:{rules.LEDGER}").returncode != 0:
            return None
        raise rules.LedgerError(f"cannot read {rules.LEDGER} at {sha}")
    return shown.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True)
    parser.add_argument("--after", required=True)
    args = parser.parse_args(argv)
    problems = audit(args.before, args.after, api=gh_api, owner=os.environ.get("ACTOR_TURN_OWNER") or None,
                     ledger_at=git_ledger)
    return rules._emit("actor turn ledger audit (dev push)", problems)


if __name__ == "__main__":
    sys.exit(main())
