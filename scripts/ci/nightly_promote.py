#!/usr/bin/env python3
# Decision record (nightly auto-promotion, Gap 1, owner plan D4-D8/D13):
# - Three subcommands match the three jobs of release-nightly-promote.yml.
#   admit reads the four evidence items and writes ready=true/false; promote
#   makes the one write of the whole script, Tracks.nightly(candidate), and
#   reports the read-back tag; publish dispatches track-release for nightly.  Evidence is never re-read between admit and
#   promote (Q1-1), and promote never repeats admit's dev-history check:
#   the job guard ready == 'true' already contains it.
# - The track is the literal nightly.  No argument, environment variable or
#   input can select another track: the job token may dispatch any track of
#   track-release, so the dispatch target is not a variable.  The stable
#   floor inside Tracks.nightly may move the tag past the candidate; that is
#   why publish takes the read-back SHA, never the candidate.
# - Owner 2026-12-15 replaces D7. Automatic admission binds all three
#   dispatched run IDs to their tested SHA and fails on NOT-READY. Direct
#   queries retain historical evidence. New full runs name their checkout
#   in the title because dev can move before dispatch. Only completed dev
#   pushes with a success or failure verdict can decide admission. Take
#   the newest such verdict whose head contains the candidate. A cancelled
#   push has no verdict. A covering failure blocks even with older greens.
#   The coordinator waits for coverage. Admission reads once. Each E2E needs
#   a completed successful dispatch on dev whose display_title names the
#   exact candidate.  No time window.  A missing item is MISSING, a present
#   but failing or mismatched one is RED, and an API or JSON read failure is
#   ERROR naming that item; all three mean NOT-READY, and the tag
#   stays where it is.  One unreadable item does not suppress the other three.
#   The promoter never dispatches nightly-full
#   itself: missing evidence is reported, not manufactured.
# - Publication (owner 2026-12-21): publish dispatches track-release for nightly
#   with dry_run=false and returns. It does not wait, because a five-platform
#   release can outlast one job, and it does not look at the public wheels:
#   track-release decides whether a version is already released, half published
#   or refused, and one place must own that verdict.
# - The publish job's first step gates on the read-back nightly output, not
#   on promoted: a previous run that moved the tag but failed to publish
#   leaves promoted empty on the retry, and gating on promoted would skip
#   publication forever.  The policy guard string forbids adding that clause
#   to the job's if, so the gate is a step, pinned by the workflow tests.
"""Promote a validated dev candidate to nightly and start its five-platform release."""
from __future__ import annotations

import argparse
import json
import sys

from internal_publish import (
    GH_ERRORS,
    SHA,
    PublishError,
    gh,
    read_run,
    report,
    repo,
)
from internal_track import require_dev_history
from release_tracks import TrackError, Tracks

TRACK = "nightly"
WORKFLOW = "track-release.yml"
GATE = "gate.yml"
NIGHTLY_FULL = "nightly-full.yml"
E2E_LARK = "e2e-lark-credentialed.yml"
E2E_MACOS = "e2e-macos-isolated.yml"
EVIDENCE = {
    NIGHTLY_FULL: "nightly-full",
    E2E_LARK: "E2E Lark credentialed",
    E2E_MACOS: "E2E macOS isolated",
}


def _runs(workflow: str, page: int = 1) -> list[dict]:
    filters = []
    if workflow == GATE:
        filters = ["-f", "branch=dev", "-f", "event=push", "-f", "status=completed", "-f", f"page={page}"]
    try:
        answer = json.loads(
            gh(f"repos/{repo()}/actions/workflows/{workflow}/runs", "--method", "GET", "-f", "per_page=100", *filters)
        )
    except (PublishError, json.JSONDecodeError) as error:
        raise PublishError(f"could not read {workflow} evidence: {error}") from error
    if not isinstance(answer, dict):
        raise PublishError(f"the run listing of {workflow} is not an object")
    rows = answer.get("workflow_runs")
    if not isinstance(rows, list):
        raise PublishError(f"the run listing of {workflow} is unreadable")
    return [row for row in rows if isinstance(row, dict)]


def _same_repo(run: dict) -> bool:
    source = run.get("head_repository")
    return isinstance(source, dict) and source.get("full_name") == repo()


def _verdict(verdict: str, run: dict | None = None, detail: str = "") -> dict:
    return {"verdict": verdict, "run_id": (run or {}).get("id"), "detail": detail}


def dispatch_verdict(workflow: str, run_id: int, title: str, run: dict) -> dict:
    """Match a newly dispatched dev run by its ID and actual test or promotion target."""

    expected = {
        "id": run_id, "path": f".github/workflows/{workflow}", "event": "workflow_dispatch",
        "head_branch": "dev", "display_title": title, "status": "completed",
    }
    if not isinstance(run, dict) or not _same_repo(run) or not SHA.fullmatch(str(run.get("head_sha"))):
        return _verdict("ERROR", {"id": run_id}, "invalid run origin or head")
    if any(run.get(key) != value for key, value in expected.items()):
        return _verdict("ERROR", {"id": run_id}, "run identity, tested SHA or status mismatch")
    if run.get("conclusion") != "success":
        return _verdict("RED", run, f"conclusion={run.get('conclusion')}")
    return _verdict("PASS", run)


def _tested_full(run: dict, candidate: str) -> bool:
    if run.get("display_title") in (None, "", "nightly-full"):
        return run.get("head_sha") == candidate
    return (
        run.get("display_title") == f"nightly-full {candidate}"
        and (run.get("head_sha") == candidate or run.get("head_branch") == "dev")
    )


def _nightly_full(candidate: str) -> dict:
    runs = [
        run for run in _runs(NIGHTLY_FULL)
        if run.get("path") == f".github/workflows/{NIGHTLY_FULL}"
        and run.get("event") in ("schedule", "workflow_dispatch")
        and _tested_full(run, candidate)
        and run.get("status") == "completed"
        and _same_repo(run)
    ]
    for run in runs:
        if run.get("conclusion") == "success":
            return _verdict("PASS", run)
    if runs:
        return _verdict("RED", runs[0], "no successful nightly-full run of the candidate")
    return _verdict("MISSING", detail="no completed nightly-full run of the candidate")


def _gate_verdicts():
    """Walk the Actions search limit of 1,000 runs, newest page first."""

    for page in range(1, 11):
        rows = _runs(GATE, page)
        for run in rows:
            if (
                run.get("path") == f".github/workflows/{GATE}"
                and run.get("event") == "push"
                and run.get("head_branch") == "dev"
                and run.get("status") == "completed"
                and run.get("conclusion") in ("success", "failure")
                and _same_repo(run)
            ):
                yield run
        if len(rows) < 100:
            return


def dev_gate(tracks: Tracks, candidate: str) -> dict:
    """Select the first covering success or failure in GitHub's newest-first list."""

    latest = None
    for run in _gate_verdicts():
        if latest is None:
            latest = run
            tracks.network("fetch", "--no-tags", tracks.remote, "refs/heads/dev")
        if type(run.get("id")) is not int or run["id"] <= 0:
            return _verdict("ERROR", detail="the dev-push gate has no run ID")
        head = str(run.get("head_sha") or "")
        if not SHA.fullmatch(head):
            return _verdict("ERROR", run, "the gate run names no full head commit")
        if not tracks.ancestor(candidate, head):
            continue
        if run["conclusion"] == "failure":
            return _verdict("RED", run, "the newest dev-push gate covering the candidate failed")
        return _verdict("PASS", run)
    if latest is None:
        return _verdict("MISSING", detail="no dev-push gate has a success or failure verdict")
    return _verdict("NOT-COVERED", latest, "no dev-push gate verdict covers the candidate")


def _e2e(workflow: str, title: str, candidate: str) -> dict:
    expected = f"{title} {candidate}"
    runs = [
        run for run in _runs(workflow)
        if run.get("path") == f".github/workflows/{workflow}"
        and run.get("event") == "workflow_dispatch"
        and run.get("head_branch") == "dev"
        and run.get("status") == "completed"
        and run.get("display_title") == expected
        and _same_repo(run)
    ]
    for run in runs:
        if run.get("conclusion") == "success":
            return _verdict("PASS", run)
    if runs:
        return _verdict("RED", runs[0], f"no successful run titled {expected!r}")
    return _verdict("MISSING", detail=f"no completed run titled {expected!r}")


def _read_evidence(read) -> dict:
    try:
        return read()
    except PublishError as error:
        return _verdict("ERROR", detail=f"evidence read failed: {error}")
    except (TrackError, *GH_ERRORS) as error:
        return _verdict("ERROR", detail=f"evidence read failed: {type(error).__name__}")


def _bindings(evidence: str) -> dict[str, int]:
    try:
        ids = json.loads(evidence)
    except ValueError as error:
        raise PublishError("invalid nightly evidence JSON") from error
    if not isinstance(ids, dict) or ids.keys() != EVIDENCE.keys() or any(
        type(value) is not int or value <= 0 for value in ids.values()
    ):
        raise PublishError("expected a positive run ID for each nightly workflow")
    return ids


def admit(tracks: Tracks, candidate: str, evidence: str = "") -> int:
    """Verify dev history and the four evidence items; write ready=true/false."""

    if not SHA.fullmatch(candidate):
        raise TrackError("nightly candidate must be a full commit SHA")
    require_dev_history(tracks, candidate)
    ids = _bindings(evidence) if evidence else {}

    def check(workflow: str) -> dict:
        title = EVIDENCE[workflow]
        if ids:
            run_id = ids[workflow]
            return dispatch_verdict(workflow, run_id, f"{title} {candidate}", read_run(run_id))
        if workflow == NIGHTLY_FULL:
            return _nightly_full(candidate)
        return _e2e(workflow, title, candidate)

    checks = [(name, _read_evidence(lambda: check(name))) for name in EVIDENCE]
    checks.append((GATE, _read_evidence(lambda: dev_gate(tracks, candidate))))
    lines = [f"Nightly promotion evidence for `{candidate}`:", ""]
    for name, check in checks:
        run_id = f" run={check['run_id']}" if check["run_id"] else ""
        detail = f" — {check['detail']}" if check["detail"] else ""
        line = f"- {check['verdict']} `{name}`{run_id}{detail}"
        lines.append(line)
        print(line)
    ready = all(check["verdict"] == "PASS" for _, check in checks)
    if not ready:
        print("NOT-READY: nightly stays where it is; no evidence is dispatched or manufactured")
    report("\n".join(lines) + "\n", output=f"ready={'true' if ready else 'false'}\n")
    return int(bool(ids) and not ready)


def promote(tracks: Tracks, candidate: str) -> int:
    """The one write: Tracks.nightly(candidate); report the read-back tag."""

    before = tracks.tag(TRACK)[1]
    tracks.nightly(candidate)
    after = tracks.tag(TRACK)[1]
    if not SHA.fullmatch(after):
        raise PublishError(f"nightly resolves to {after or '<absent>'}, not a full commit SHA")
    moved = after if after != before else ""
    lines = [
        f"Nightly promotion for candidate `{candidate}`:",
        "",
        f"- Candidate: `{candidate}`",
        f"- Promoted: `{moved or '<no move>'}`",
        f"- Read-back nightly: `{after}`",
    ]
    print("\n".join(lines))
    report("\n".join(lines) + "\n", output=f"nightly={after}\n")
    return 0


def track_sha(tracks: Tracks) -> str:
    """Return the peeled commit of the nightly tag; fail unless it is a full SHA."""

    _raw, sha = tracks.tag(TRACK)
    if not SHA.fullmatch(sha):
        raise PublishError(f"nightly resolves to {sha or '<absent>'}, not a full commit SHA")
    return sha


def publish(tracks: Tracks, sha: str) -> int:
    """Start track-release for the read-back nightly ``sha``; never writes a ref."""

    if not SHA.fullmatch(sha):
        raise PublishError("publish takes the full read-back nightly commit SHA")
    now = track_sha(tracks)
    if now != sha:
        if not tracks.ancestor(sha, now):
            raise PublishError(f"nightly moved from {sha} to {now}, which is not ahead of it")
        print(f"nightly advanced from {sha} to {now}; the release takes the commit it names now")
    answer = gh(
        "--method", "POST", "-H", "X-GitHub-Api-Version: 2022-11-28",
        f"repos/{repo()}/actions/workflows/{WORKFLOW}/dispatches",
        "-f", "ref=dev", "-F", "return_run_details=true",
        "-f", f"inputs[track]={TRACK}", "-f", "inputs[dry_run]=false",
    )
    try:
        run_id = json.loads(answer)["workflow_run_id"]
    except (ValueError, KeyError, TypeError) as error:
        raise PublishError(f"the dispatch did not return a workflow run id: {answer[:200]!r}") from error
    if type(run_id) is not int or run_id < 1:
        raise PublishError(f"the dispatch returned an invalid run id: {run_id!r}")
    line = f"Nightly five-platform release of `{now}` started as {WORKFLOW} run `{run_id}`; its result is that run's."
    print(line)
    report(line + "\n", output=f"release_run={run_id}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("admit", "promote", "publish"):
        sub = commands.add_parser(name)
        sub.add_argument("sha", help="Full 40-character commit SHA")
        if name == "admit":
            sub.add_argument("--evidence", default="", help="Bind all three dispatched evidence run IDs")
    args = parser.parse_args(argv)
    try:
        tracks = Tracks()
        if args.command == "admit":
            return admit(tracks, args.sha, args.evidence)
        if args.command == "promote":
            return promote(tracks, args.sha)
        return publish(tracks, args.sha)
    except PublishError as error:
        print(f"nightly-promote: {error}", file=sys.stderr)
        return 1
    except TrackError as error:
        print(f"nightly-promote: release-tracks: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
