"""Check the single controlled real-code pilot member using first-parent policy and Git blobs."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import quote

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci import (  # noqa: E402
    actor_turn_waits as actor,
    architecture_review,
    architecture_review_actor as review_actor,
    check_design_first as design,
    check_pr_hygiene as hygiene,
    check_pr_reminders as reminders,
    check_unbounded_waits as unbounded,
)
from scripts.verify import check_contract_impact as contract  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE_BRANCH = "mq-pilot-r2"
SOURCE_BRANCH = "mq-pilot-r2-realcode"
BASE_REF = f"refs/heads/{BASE_BRANCH}"
SOURCE_REF = f"refs/heads/{SOURCE_BRANCH}"
QUEUE_PREFIX = f"refs/heads/gh-readonly-queue/{BASE_BRANCH}/"
PR_ACTIONS = {"opened", "synchronize", "reopened", "edited"}
TRUSTED = (
    ".github", ".gitattributes", "scripts/__init__.py", "scripts/ci/__init__.py", "scripts/verify/__init__.py",
    "scripts/ci/mq_pilot_r2.py", "scripts/ci/check_design_first.py", "scripts/ci/check_pr_hygiene.py",
    "scripts/ci/check_pr_reminders.py", "scripts/ci/pr-identity.json", "scripts/ci/architecture_review.py",
    "scripts/ci/architecture_section.py", "scripts/ci/architecture-review-generated.json",
    "scripts/ci/architecture_review_actor.py", "scripts/ci/actor_turn_waits.py", "scripts/ci/actor_turn_waits_ast.py",
    "scripts/ci/check_unbounded_waits.py", "scripts/ci/pytest_impact.py", "scripts/ci/gate_shard.py",
    "scripts/verify/check_contract_impact.py", "tests/support/turn_guard", "src/mobe/core/engine/turn_observer",
)


@dataclass(frozen=True)
class Member:
    base: str
    head: str
    merge: str
    status: str
    pr: dict
    files: list[dict]

    def evidence(self) -> tuple:
        pull = self.pr
        refs = tuple((pull[side]["ref"], pull[side]["sha"], pull[side]["repo"]["id"], pull[side]["repo"]["full_name"])
                     for side in ("base", "head"))
        fields = tuple(pull[key] for key in ("number", "body", "title", "created_at", "changed_files", "merge_commit_sha"))
        files = sorted((row["filename"], row["status"], row.get("previous_filename", "")) for row in self.files)
        return self.base, self.head, self.merge, self.status, refs, fields, files


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def sha(value: str) -> str:
    require(isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40}", value)) and value != "0" * 40,
            "expected a nonzero full Git SHA")
    return value


def git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "--no-replace-objects", *args], cwd=root, check=True, capture_output=True,
                          timeout=90).stdout


def parents(root: Path, commit: str) -> list[str]:
    commit_header = git(root, "cat-file", "commit", sha(commit)).split(b"\n\n", 1)[0].splitlines()
    return [sha(line[7:].decode("ascii")) for line in commit_header if line.startswith(b"parent ")]


def verify_topology(root: Path, base: str, head: str, merge: str) -> None:
    require(parents(root, merge) == [base, head] and head != base, "expected exact base and PR merge parents")
    require(parents(root, head) == [base], "controlled source must be a single commit directly on the live pilot base")
    require(git(root, "rev-parse", f"{head}^{{tree}}") == git(root, "rev-parse", f"{merge}^{{tree}}"),
            "single-member combined tree must equal the source tree")
    for candidate in (head, merge):
        changed = git(root, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, candidate, "--", *TRUSTED)
        require(not changed, f"candidate changed trusted policy inputs: {changed.decode().strip(chr(0))!r}")


def gh(repo: str, endpoint: str, *, paginate: bool = False) -> Any:
    flags = ["--paginate", "--slurp"] if paginate else []
    data = json.loads(subprocess.run(["gh", "api", "--method", "GET", *flags, f"repos/{repo}/{endpoint}"],
                                     check=True, capture_output=True, timeout=90).stdout)
    if paginate:
        require(isinstance(data, list) and bool(data) and all(isinstance(page, list) for page in data),
                "invalid GitHub pagination response")
        return [item for page in data for item in page]
    return data


def same_repo(value: dict | None, repository: dict) -> bool:
    return value is not None and all(value[key] == repository[key] for key in ("id", "full_name"))


def matches(pr: dict, repo: dict, base: str, head: str) -> bool:
    return (pr["state"] == "open" and pr["base"]["ref"] == BASE_BRANCH and pr["base"]["sha"] == base
            and pr["head"]["ref"] == SOURCE_BRANCH and pr["head"]["sha"] == head
            and all(same_repo(pr[side]["repo"], repo) for side in ("base", "head")))


def live_ref(repo: str, ref: str) -> str:
    result = gh(repo, f"git/ref/{quote(ref.removeprefix('refs/'))}")
    require(result["ref"] == ref and result["object"]["type"] == "commit", "unexpected live Git ref")
    return sha(result["object"]["sha"])


def changed_paths(root: Path, base: str, target: str) -> dict[str, str]:
    data = git(root, "diff", "--no-ext-diff", "--no-renames", "--name-status", "-z", base, target, "--")
    fields = data.decode().split("\0")[:-1]
    require(len(fields) % 2 == 0, "invalid Git file list")
    return {path: status for status, path in zip(fields[::2], fields[1::2], strict=True)}


def api_paths(files: list[dict]) -> dict[str, str]:
    result = {}
    for row in files:
        path, status = row["filename"], row["status"]
        require(path not in result, "duplicate PR path")
        if status == "renamed":
            previous = row["previous_filename"]
            require(previous != path and previous not in result, "duplicate PR rename path")
            result[previous] = "D"
        else:
            require("previous_filename" not in row, "unexpected PR rename evidence")
        result[path] = {"added": "A", "removed": "D", "modified": "M", "renamed": "A", "changed": "T"}[status]
    return result


def verify(root: Path, event: dict, env: Mapping[str, str]) -> Member:
    repo = event["repository"]
    name = repo["full_name"]
    require(name == env["GITHUB_REPOSITORY"] and str(repo["id"]) == env["GITHUB_REPOSITORY_ID"],
            "event repository mismatch")
    merge, ref = sha(env["GITHUB_SHA"]), env["GITHUB_REF"]
    is_pr = env["GITHUB_EVENT_NAME"] == "pull_request"
    event_number = None
    if is_pr:
        pr = event["pull_request"]
        base, head = sha(pr["base"]["sha"]), sha(pr["head"]["sha"])
        event_number = pr["number"]
        require(event["action"] in PR_ACTIONS and event["number"] == event_number and matches(pr, repo, base, head)
                and ref == f"refs/pull/{event_number}/merge", "PR event does not identify the controlled pilot member")
    else:
        require(env["GITHUB_EVENT_NAME"] == "merge_group" and event["action"] == "checks_requested",
                "unexpected pilot event")
        group = event["merge_group"]
        base = sha(group["base_sha"])
        require(group["base_ref"] == BASE_REF and group["head_sha"] == merge and group["head_ref"] == ref
                and ref.startswith(QUEUE_PREFIX) and len(ref) > len(QUEUE_PREFIX), "queue event ref or SHA mismatch")
        merge_parents = parents(root, merge)
        require(len(merge_parents) == 2, "expected a two-parent merge group")
        head = merge_parents[1]
    require(git(root, "rev-parse", "HEAD").decode().strip() == base, "policy checkout is not the event base")
    verify_topology(root, base, head, merge)
    require(live_ref(name, BASE_REF) == base and live_ref(name, SOURCE_REF) == head, "pilot branch advanced")
    if not is_pr:
        require(live_ref(name, ref) == merge, "queue ref no longer points to the exact candidate")
    opened = gh(name, f"pulls?state=open&base={BASE_BRANCH}&per_page=100", paginate=True)
    require(len(opened) == 1 and matches(opened[0], repo, base, head), "expected one open pilot PR with exact refs")
    if is_pr:
        require(event_number == opened[0]["number"], "event PR is not the unique open pilot PR")
    number = opened[0]["number"]
    require(type(number) is int and number > 0, "invalid live PR number")
    live = gh(name, f"pulls/{number}")
    require(live["number"] == number and matches(live, repo, base, head), "live PR identity changed")
    if is_pr:
        require(live["merge_commit_sha"] == merge, "live PR test merge changed or is unavailable")
    files = gh(name, f"pulls/{number}/files?per_page=100", paginate=True)
    require(bool(files) and len(files) == live["changed_files"], "incomplete live PR file evidence")
    listed = api_paths(files)
    for candidate in (head, merge):
        require(listed == changed_paths(root, base, candidate), "live PR files disagree with the Git delta")
    return Member(base, head, merge, head if is_pr else merge, live, files)


def verify_contribution(root: Path, member: Member, repo: str) -> None:
    pull, files = member.pr, member.files
    body = pull["body"] or ""
    errors, warnings = hygiene.identity_errors(body, root / "scripts/ci/pr-identity.json",
                                                str(pull["number"]), pull["created_at"])
    for warning in warnings:
        print(f"::warning::{warning}")
    problems = errors + hygiene.architecture_section_errors(body, files)
    require(not problems, "\n".join(problems))
    refs = design.parse_trailers(body)
    require("Closes" not in refs and all(
        not design.OTHER_ACTION.search(line) or (line.startswith("Part-of: #") and design.TRAILER.fullmatch(line))
        for line in body.splitlines()
    ), "pilot PR must use a non-closing Part-of delivery declaration")
    design.check_references(pull, files, repo, lambda path: design.github(repo, path), legacy=False)
    require(architecture_review.replay_declaration(body) is None, "pilot does not accept mechanical ledger mappings")
    for candidate in (member.head, member.merge):
        require(contract.check(root, member.base, candidate, body) == 0, "contract impact check failed")
    paths = [row["filename"] for row in files]
    active = [row["filename"] for row in files if row["status"] != "removed"
              or not row["filename"].startswith(reminders.FRAGMENTS)]
    fragments = reminders._read_fragment_contents(root, member.head, active)
    for warning in reminders.skill_impact(body, paths) + reminders.changelog(pull["title"], body, active, fragments):
        print(f"::warning::{warning}")
    print("pilot contribution policy: PASS")


def actor_ledger(root: Path, ref: str) -> dict:
    return actor.validate(json.loads(git(root, "cat-file", "blob", f"{ref}:{actor.LEDGER}")))


def unbounded_scan(root: Path, ref: str, sources: dict[str, str]) -> tuple[Counter, Counter]:
    with TemporaryDirectory(prefix="mq-pilot-r2-waits-") as folder:
        temp = Path(folder)
        for prefix in unbounded.SCAN_ROOTS:
            require(git(root, "cat-file", "-t", f"{ref}:{prefix}").strip() == b"tree",
                    f"invalid unbounded wait scan root {prefix} at {ref}")
            (temp / prefix).mkdir(parents=True)
        for path, text in sources.items():
            if path.startswith(tuple(f"{prefix}/" for prefix in unbounded.SCAN_ROOTS)):
                dest = temp / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
        baseline = temp / "unbounded.json"
        baseline.write_bytes(git(root, "cat-file", "blob", f"{ref}:{unbounded.BASELINE_RELATIVE_PATH}"))
        report = unbounded.scan(temp, baseline)
        rows = Counter((row["path"], row["method"], row["call"], row["reason"])
                       for row in unbounded.load_baseline(baseline))
        headers = Counter(
            (entry["path"], entry["method"], entry["reason"], call["call"])
            for entry in report["headerAllowed"]
            for call in unbounded._blocking_calls(ast.parse(sources[entry["path"]]), entry["path"])
            if call["method"] == entry["method"]
        )
    print(f"unbounded waits {ref}: {report['status']} {report['summary']}")
    require(report["status"] == "PASS", f"unbounded waits failed: {json.dumps(report)}")
    return rows, headers


def wait_sources(root: Path, ref: str) -> dict[str, str]:
    listed = git(root, "ls-tree", "-r", "-z", ref, "--", "src/mobe").decode().split("\0")[:-1]
    for line in listed:
        entry, path = line.split("\t", 1)
        mode, kind, _ = entry.split()
        require(mode in {"100644", "100755"} and kind == "blob" and "\n" not in path and "\r" not in path,
                f"invalid source entry for trusted wait scan: {path!r}")
    require(root == actor.ROOT, "wait blob scanner requires the trusted Git checkout")
    return actor.git_sources(ref)


def verify_waits(root: Path, member: Member) -> None:
    base = actor_ledger(root, member.base)
    base_rows, base_headers = unbounded_scan(root, member.base, wait_sources(root, member.base))
    for ref in (member.head, member.merge):
        ledger = actor_ledger(root, ref)
        require(actor.ledger_inputs(ledger) == actor.ledger_inputs(base), "actor helper or wiring policy changed")
        problems = actor.compare_ledgers(base, ledger) + review_actor.new_overrides(base, ledger)
        require(not problems, "\n".join(problems))
        sources = wait_sources(root, ref)
        result, elapsed = actor.run_scan(sources, base)
        problems = actor.compare_ast(result, ledger)
        require(not problems, "\n".join(problems))
        print(f"actor turn waits {ref}: PASS ({len(result.findings)} findings, {elapsed:.2f}s)")
        rows, headers = unbounded_scan(root, ref, sources)
        require(not (rows - base_rows or headers - base_headers), "unbounded wait ledger or header allowances grew")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", choices=("waits", "contribution"))
    args = parser.parse_args()
    try:
        env = os.environ
        event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        member = verify(ROOT, event, env)
        if args.policy == "waits":
            with Path(env["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                output.write(f"sha={member.status}\nmerge={member.merge}\n")
            verify_waits(ROOT, member)
        else:
            verify_contribution(ROOT, member, env["GITHUB_REPOSITORY"])
        require(member.evidence() == verify(ROOT, event, env).evidence(), "live evidence changed while policy ran")
        print(f"pilot {args.policy}: verified PR #{member.pr['number']} at {member.merge}")
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        print(f"mq-pilot-r2: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
