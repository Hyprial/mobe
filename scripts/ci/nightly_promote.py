#!/usr/bin/env python3
# Decision record (nightly auto-promotion, Gap 1, owner plan D4-D8/D13):
# - Three subcommands match the three jobs of release-nightly-promote.yml.
#   admit reads the four evidence items and writes ready=true/false; promote
#   makes the one write of the whole script, Tracks.nightly(candidate), and
#   reports the read-back tag; publish dispatches wheel-release twice at the
#   read-back nightly SHA.  Evidence is never re-read between admit and
#   promote (Q1-1), and promote never repeats admit's dev-history check:
#   the job guard ready == 'true' already contains it.
# - The track is the literal nightly.  No argument, environment variable or
#   input can select another track: the job token may dispatch any track of
#   wheel-release, so the dispatch target is not a variable.  The stable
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
# - Publication mirrors internal_publish.run() at the read-back SHA: the
#   public SHA256SUMS decides NO-PUBLISH (404 means unpublished, any other
#   read error fails), stage and publish are bound by the four staged inputs,
#   a track that advanced during a stage is restaged at most MAX_STAGES
#   times, a track that moved back or forked fails at once.  The tag is never
#   written here.  Track-neutral helpers come from internal_publish unchanged
#   (D14); the track-baked dispatch/verified/stage_artifact/track_sha are
#   nightly versions because their titles and artifact names carry the track.
# - The publish job's first step gates on the read-back nightly output, not
#   on promoted: a previous run that moved the tag but failed to publish
#   leaves promoted empty on the retry, and gating on promoted would skip
#   publication forever.  The policy guard string forbids adding that clause
#   to the job's if, so the gate is a step, pinned by the workflow tests.
"""Promote a validated dev candidate to nightly and publish its wheels; dispatch only."""
from __future__ import annotations

import argparse
import json
import sys

from internal_publish import (
    GH_ERRORS,
    MAX_STAGES,
    SHA,
    PublishError,
    gh,
    manifest_digest,
    public_manifest,
    published_sha7,
    read_run,
    report,
    repo,
    wait_for,
)
from internal_track import require_dev_history
from r2_upload import PUBLIC_BASE
from release_tracks import TrackError, Tracks

STAGE_RETRIES = 3
NO_HOSTED_RUNNER = "The job was not acquired by Runner of type hosted even after multiple attempts"
TRACK = "nightly"
WORKFLOW = "wheel-release.yml"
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


def dispatch(sha: str, *, dry_run: bool, staged: dict | None = None) -> int:
    """Dispatch wheel-release for the nightly track at ``sha``; return the run id."""

    fields = [
        "-f", "ref=dev",
        "-F", "return_run_details=true",
        "-f", f"inputs[track]={TRACK}",
        "-f", f"inputs[sha]={sha}",
        "-f", f"inputs[dry_run]={'true' if dry_run else 'false'}",
    ]
    if staged is not None:
        if dry_run:
            raise PublishError("a stage takes no staged inputs")
        for key in ("staged_run_id", "staged_run_attempt", "staged_artifact_id", "staged_manifest_sha256"):
            fields += ["-f", f"inputs[{key}]={staged[key]}"]
    endpoint = f"repos/{repo()}/actions/workflows/{WORKFLOW}/dispatches"
    answer = gh("--method", "POST", "-H", "X-GitHub-Api-Version: 2022-11-28", endpoint, *fields)
    try:
        run_id = json.loads(answer)["workflow_run_id"]
    except (ValueError, KeyError, TypeError) as error:
        raise PublishError(f"the dispatch did not return a workflow run id: {answer[:200]!r}") from error
    if type(run_id) is not int or run_id < 1:
        raise PublishError(f"the dispatch returned an invalid run id: {run_id!r}")
    print(f"dispatched {WORKFLOW} dry_run={str(dry_run).lower()} for {sha} as run {run_id}")
    return run_id


def _check_wheel_run(run: dict, run_id: int, sha: str, *, dry_run: bool) -> None:
    """Check identity before using the run for recovery or publication."""

    expected = {
        "id": run_id,
        "path": f".github/workflows/{WORKFLOW}",
        "head_branch": "dev",
        "event": "workflow_dispatch",
        "status": "completed",
        "display_title": f"wheel-release {TRACK} {sha} dry_run={str(dry_run).lower()}",
    }
    wrong = sorted(key for key, value in expected.items() if run.get(key) != value)
    if wrong:
        raise PublishError(f"run {run_id} is not the expected {WORKFLOW} of {sha}: {wrong} differ")
    if not _same_repo(run):
        raise PublishError(f"run {run_id} belongs to another repository")
    if not SHA.fullmatch(str(run.get("head_sha"))):
        raise PublishError(f"run {run_id} names no full commit as its head")


def verified(run: dict, run_id: int, sha: str, *, dry_run: bool) -> dict:
    _check_wheel_run(run, run_id, sha, dry_run=dry_run)
    if run.get("conclusion") != "success":
        raise PublishError(f"run {run_id} did not succeed")
    return run


def _only_unacquired_jobs(run: dict) -> bool:
    """Require a complete attempt with explicit hosted acquisition failures only."""

    endpoint = f"repos/{repo()}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
    page = json.loads(gh(endpoint, "--method", "GET", "-f", "per_page=100"))
    rows = page.get("jobs") if isinstance(page, dict) else None
    if not isinstance(rows, list) or type(page.get("total_count")) is not int or len(rows) != page["total_count"]:
        return False
    lost = []
    for job in rows:
        if not isinstance(job, dict) or job.get("status") != "completed":
            return False
        if (job.get("run_id"), job.get("run_attempt"), job.get("head_sha")) != (
            run["id"], run["run_attempt"], run["head_sha"]
        ):
            return False
        if job.get("conclusion") in ("success", "skipped"):
            continue
        if job.get("conclusion") != "cancelled" or job.get("steps") != []:
            return False
        if type(job.get("runner_id")) is not int or job["runner_id"] != 0:
            return False
        if type(job.get("id")) is not int or job["id"] <= 0:
            return False
        lost.append(job["id"])
    for job_id in lost:
        endpoint = f"repos/{repo()}/check-runs/{job_id}/annotations"
        notes = json.loads(gh(endpoint, "--method", "GET", "-f", "per_page=100"))
        if not isinstance(notes, list) or len(notes) >= 100 or not all(isinstance(n, dict) for n in notes):
            return False
        failures = [n.get("message") for n in notes if n.get("annotation_level") == "failure"]
        if failures != [NO_HOSTED_RUNNER]:
            return False
    return bool(lost)


def _wait_for_stage(run_id: int, sha: str) -> int:
    """Rerun only failed jobs on the original stage and wait for the next attempt."""

    head = None
    for attempt in range(1, STAGE_RETRIES + 2):
        run = wait_for(run_id, after_attempt=attempt - 1)
        _check_wheel_run(run, run_id, sha, dry_run=True)
        if type(run.get("run_attempt")) is not int or run["run_attempt"] != attempt:
            raise PublishError(f"stage {run_id} did not return expected attempt {attempt}")
        if head is not None and run["head_sha"] != head:
            raise PublishError(f"stage {run_id} changed workflow commit")
        head = run["head_sha"]
        if run.get("conclusion") == "success":
            return attempt
        if run.get("conclusion") != "failure" or attempt > STAGE_RETRIES or not _only_unacquired_jobs(run):
            raise PublishError(f"stage {run_id} attempt {attempt} failed, no retry")
        current = read_run(run_id)
        _check_wheel_run(current, run_id, sha, dry_run=True)
        if any(current.get(key) != run[key] for key in ("run_attempt", "head_sha", "conclusion")):
            raise PublishError(f"stage {run_id} changed while checking runner acquisition")
        gh("--method", "POST", f"repos/{repo()}/actions/runs/{run_id}/rerun-failed-jobs")
        line = f"Stage {run_id} attempt {attempt} could not acquire a hosted runner. Requested attempt {attempt + 1}."
        print(line)
        report(line + "\n")
    raise PublishError(f"stage {run_id} exhausted hosted runner retries")


def stage_artifact(run_id: int, attempt: int, sha: str) -> int:
    """Return the id of the one unexpired artifact named for this stage run, attempt and SHA."""

    name = f"mobe-wheels-{TRACK}-{sha}-{attempt}"
    endpoint = f"repos/{repo()}/actions/runs/{run_id}/artifacts"
    answer = json.loads(gh(endpoint, "--method", "GET", "-f", f"name={name}"))
    rows = answer.get("artifacts")
    if not isinstance(rows, list):
        raise PublishError(f"the artifact listing of run {run_id} is unreadable")
    matches = [row for row in rows if row.get("name") == name]
    if len(matches) != 1 or matches[0].get("expired") is not False:
        raise PublishError(f"expected one unexpired artifact named {name} in run {run_id}, found {len(matches)}")
    artifact_id = matches[0].get("id")
    if type(artifact_id) is not int or artifact_id < 1:
        raise PublishError(f"artifact {name} has an invalid id: {artifact_id!r}")
    return artifact_id


def stage(sha: str) -> tuple[int, int, int, str]:
    """Stage ``sha``: return (run id, attempt, artifact id, manifest digest)."""

    run_id = dispatch(sha, dry_run=True)
    attempt = _wait_for_stage(run_id, sha)
    artifact_id = stage_artifact(run_id, attempt, sha)
    return run_id, attempt, artifact_id, manifest_digest(artifact_id)


def publish(tracks: Tracks, sha: str) -> int:
    """Publish the nightly wheels of the read-back ``sha``; never writes a ref."""

    if not SHA.fullmatch(sha):
        raise PublishError("publish takes the full read-back nightly commit SHA")
    manifest_url = f"{PUBLIC_BASE}/wheel/{TRACK}/SHA256SUMS"
    try:
        current = published_sha7(public_manifest(manifest_url))
    except FileNotFoundError:
        current = ""
    if current == sha[:7]:
        print(f"NO-PUBLISH: nightly wheels already at {sha}")
        return 0
    staged_sha = sha
    for _stage_number in range(1, MAX_STAGES + 1):
        run_id, attempt, artifact_id, digest = stage(staged_sha)
        now = track_sha(tracks)
        if now != staged_sha:
            if not tracks.ancestor(staged_sha, now):
                raise PublishError(f"nightly moved from {staged_sha} to {now}, which is not ahead of it")
            print(f"nightly advanced from {staged_sha} to {now} while run {run_id} staged; restaging")
            staged_sha = now
            continue
        staged = {"staged_sha": staged_sha, "staged_run_id": str(run_id), "staged_run_attempt": str(attempt),
                  "staged_artifact_id": str(artifact_id), "staged_manifest_sha256": digest}
        publish_run = dispatch(staged_sha, dry_run=False, staged=staged)
        publication = wait_for(publish_run)
        if publication.get("conclusion") == "success":
            verified(publication, publish_run, staged_sha, dry_run=False)
            summary = (
                f"Nightly wheel publication: `{staged_sha}`\n\n"
                f"- Stage run: `{run_id}` (attempt {attempt}, artifact `{artifact_id}`)\n"
                f"- Publish run: `{publish_run}`\n"
                f"- SHA256SUMS SHA-256: `{digest}`\n"
            )
            report(summary, output=f"published={staged_sha}\n")
            return 0
        now = track_sha(tracks)
        if now == staged_sha:
            raise PublishError(f"publish run {publish_run} failed and nightly is unchanged at {now}")
        if not tracks.ancestor(staged_sha, now):
            raise PublishError(f"nightly moved from {staged_sha} to {now}, which is not ahead of it")
        print(f"publish run {publish_run} went stale; nightly advanced to {now}; restaging")
        staged_sha = now
    raise PublishError(f"nightly advanced {MAX_STAGES} times during this run; giving up until the next run")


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
