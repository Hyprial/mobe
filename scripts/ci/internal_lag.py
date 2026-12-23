#!/usr/bin/env python3
# Decision record (five-platform release GAP 3; owner approved 2026-12-21):
# - internal admits its current commit, or an ancestor of it with a successful
#   dev-push gate run; nightly and stable stay exact.
# - Problem: internal advances on every green dev push, and a five-platform
#   release takes about an hour, so a release admitted at the internal commit is
#   usually stale by the time it signs, uploads or publishes.
# - Rule, internal only: a commit that is not the one internal names now is
#   still admitted when (1) it is an ancestor of that commit, (2) it has a
#   successful gate.yml run for a push to dev, which is the condition under
#   which internal-track.yml would have moved the tag to it, and (3) the
#   internal wheels already public are at that commit or an ancestor of it, so
#   a lagging release never moves the public wheels or pointer back.
# - nightly and stable stay exact: nightly is promoted deliberately and stable
#   is a version tag.
# - The current commit is read from the remote, after the job's checkout, so it
#   is fetched before ancestry is tested; a fetch that fails refuses.
# - The gate lookup runs only with GH_TOKEN set, as every workflow step that
#   applies the rule sets it; a test or a shell without it is never admitted
#   and never reaches GitHub.
# - Every lookup that fails, a git error, a gh error or an unreadable public
#   manifest, counts as not admitted.
# - Scope: the rule applies to every internal admission that shares these
#   checks, not only to track-release: the formal signing admit of
#   package-clients, the testflight admit, and publish_wheels'
#   require_current_track, which internal-publish's wheel-release, a hand
#   dispatched internal wheel-release and the GitHub Release attachment use.
"""Decide whether a lagging internal commit may still be released (GAP 3)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

try:
    if __package__:
        from .r2_upload import PUBLIC_BASE, public_manifest, public_wheel_manifest
    else:
        from r2_upload import PUBLIC_BASE, public_manifest, public_wheel_manifest
except ModuleNotFoundError:
    _r2 = runpy.run_path(str(Path(__file__).resolve().with_name("r2_upload.py")))
    PUBLIC_BASE = _r2["PUBLIC_BASE"]
    public_manifest = _r2["public_manifest"]
    public_wheel_manifest = _r2["public_wheel_manifest"]

GATE_PATH = ".github/workflows/gate.yml"
SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
STAMP = re.compile(r"mobe-[0-9][A-Za-z0-9.!_]*\+g([0-9a-f]{7})-")


def present(commit: str) -> bool:
    """Make ``commit`` available locally; the track is read from the remote, after the checkout."""

    for attempt in range(2):
        try:
            if subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True,
                              timeout=60, check=False).returncode == 0:
                return True
            if attempt == 0:
                subprocess.run(["git", "fetch", "-q", "--no-tags", "origin", commit], capture_output=True,
                               timeout=120, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
    return False


def is_ancestor(older: str, newer: str) -> bool:
    if not present(newer):
        return False
    try:
        result = subprocess.run(["git", "merge-base", "--is-ancestor", older, newer],
                                capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def green_dev_push_gate(repo: str, sha: str) -> bool:
    if not REPO.fullmatch(repo) or not os.environ.get("GH_TOKEN"):
        return False
    try:
        answer = subprocess.check_output(
            ["gh", "api", "--method", "GET", f"repos/{repo}/actions/workflows/gate.yml/runs",
             "-f", f"head_sha={sha}", "-f", "event=push", "-f", "branch=dev", "-f", "status=success"],
            text=True, timeout=120, stderr=subprocess.DEVNULL,
        )
        runs = json.loads(answer).get("workflow_runs") or []
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return False
    return any(
        run.get("head_sha") == sha and run.get("event") == "push" and run.get("head_branch") == "dev"
        and run.get("conclusion") == "success" and run.get("path") == GATE_PATH
        and (run.get("repository") or {}).get("full_name") == repo
        for run in runs if isinstance(run, dict)
    )


def public_sums() -> bytes | None:
    """Return the complete public internal wheel manifest, or None when nothing is published."""

    try:
        return public_wheel_manifest("internal", public_base=PUBLIC_BASE, fetch=public_manifest)
    except FileNotFoundError:
        return None


def published_commit() -> str | None:
    """Return the full commit of the public internal wheels, None when none are public."""

    body = public_sums()
    if body is None:
        return None
    stamps = {match.group(1) for match in STAMP.finditer(body.decode("ascii"))}
    if len(stamps) != 1:
        raise ValueError("the public internal wheels do not carry one +g<sha7> stamp")
    return subprocess.check_output(["git", "rev-parse", "--verify", f"{stamps.pop()}^{{commit}}"],
                                   text=True, timeout=60, stderr=subprocess.DEVNULL).strip()


def admitted(track: str, sha: str, current: str, repo: str) -> bool:
    """Whether ``sha`` may be released while ``track`` names ``current`` (exact match is the caller's)."""

    if track != "internal" or not SHA.fullmatch(sha) or not SHA.fullmatch(current) or sha == current:
        return False
    if not is_ancestor(sha, current) or not green_dev_push_gate(repo, sha):
        return False
    try:
        published = published_commit()
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError):
        return False
    return published is None or is_ancestor(published, sha)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: internal_lag.py <track> <commit> <current track commit>", file=sys.stderr)
        return 2
    track, sha, current = argv
    if admitted(track, sha, current, os.environ.get("GITHUB_REPOSITORY", "")):
        print(f"{track} names {current}; {sha} is admitted as a green ancestor ahead of the published wheels")
        return 0
    print(f"The {track} track names {current or 'no commit'}, not {sha}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
