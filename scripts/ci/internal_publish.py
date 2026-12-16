#!/usr/bin/env python3
# Decision record (daily internal wheel publication; owner 2026-12-07, KP-256 step 2):
# - The internal track advances on every green dev push (internal-track.yml). The
#   wheels are published once a day, from the last internal SHA of the day, so
#   R2 wheel/internal/ follows the track without one stage per push.
# - This script only dispatches wheel-release twice (stage, then publish) and
#   reads. It uploads nothing: what writes R2 and the GitHub Release is still
#   wheel-release's publish job, behind its own gates and require_current_track.
#   Nothing here calls publish_wheels, attach_wheel_assets or an R2 credential.
# - The track is fixed to internal in this file. It takes no argument and reads
#   no track from the environment: the job's token may dispatch any track of
#   wheel-release, so the dispatch target is the one place another track could
#   be named, and it is not a variable.
# - "Already published" is decided from the public SHA256SUMS, the same bytes an
#   installer reads, never from the track tag: the tag moves many times a day
#   and a publication that failed yesterday must run again today.
# - A manifest that answers 404 means nothing is published yet, so publication
#   proceeds. Any other read error fails the run. The trade-off: treating an
#   unreadable manifest as current would silently skip days, and treating it as
#   absent would publish over a state nobody has looked at. A red run is the
#   only answer that is wrong for nobody.
# - All five wheel names must carry the same +g<sha7>; a manifest that
#   disagrees with itself is not a publication anybody can trust. The stamp is
#   taken whole or not at all: a wheel whose +g part is not exactly seven
#   lowercase characters is refused with its own message, never cut to seven.
#   Cut to seven, +g123456789 would read as the stamp 1234567, and on a day
#   whose internal SHA starts with those digits that would print NO-PUBLISH
#   for wheels that are not the published ones.
# - The dispatched run is found by the id the API returns
#   (return_run_details=true), never by searching runs for a title: an earlier
#   run of the same SHA has the same title and other bytes. The id is then
#   verified against the fields wheel_release_run.staged_attempt checks, so a
#   run of another SHA, branch, event or workflow cannot supply the manifest.
# - Inputs go to gh as strings with -f. Only return_run_details is sent with
#   -F, which converts it to the JSON boolean the API expects; -F on an input
#   would also read a leading @ as a file name.
# - The manifest digest is SHA-256 of the SHA256SUMS file bytes extracted from
#   the artifact, written to disk first. Captured text is not the file: a
#   missing trailing newline changes the digest and would break the binding.
# - The track can advance while a stage runs. If internal moved forward (the
#   staged SHA is an ancestor of the new tag) the new SHA is staged instead, at
#   most MAX_STAGES times per run; past that the run fails and the next day
#   tries again. A tag that moved back or forked is not a race and fails at
#   once. The tag is never written here and require_current_track is never
#   bypassed: a publish that went stale is recognised by its failure together
#   with a track that has since advanced.
# - Every wait is bounded (MAX_POLLS readings, POLL_SECONDS apart). A stage is
#   capped at 8 + 90 + 15 = 113 minutes by wheel-release's own jobs and a
#   publish at 8 + 45 = 53. MAX_POLLS x POLL_SECONDS = 150 minutes, so the
#   slowest run wheel-release allows still finishes inside one wait, and the
#   wait gives up on its own instead of being killed. One job cannot exceed 360
#   minutes, so three rounds that each used their full time (166 minutes, three
#   times = 498) cannot fit. A restage only happens because a dev push moved the
#   tag, and that push starts its own full gate, so in practice a restaged stage
#   ends long before its cap. The bound of three is therefore kept, and the
#   job's timeout (360) is what ends an unlucky run: the script reports its own
#   error first whenever a run is merely slow, and a run killed by the job
#   timeout is reported as a failure by the runner, never as success.
# - A run that was dispatched a moment ago can answer HTTP 404 on its first
#   reading (2026-12-08, KP-256 live test 2): the publish run 47956690154 was
#   read in the second it was dispatched, gh printed "gh: Not Found (HTTP
#   404)" and exited 1, and the publisher failed with a traceback and no
#   summary and no published=, while that run succeeded a minute later. The
#   stage's first reading won the same race. A 404 is tolerated only while
#   the run has not been read once in this wait, and only when it is all gh
#   said: exit status 1 and that one line on stderr. gh's exit status alone
#   cannot tell it from a bad credential or a refused call, so the line is
#   what is matched, and it is still written to stderr: an answer that is
#   tolerated is reported, never swallowed. Once the run has been read, a 404
#   means a run that existed has become unreadable and waiting cannot help,
#   so it fails as before, like every other gh failure, a timeout and a
#   malformed record. The allowance is MAX_UNSEEN_READINGS readings, 8, taken
#   from the MAX_POLLS of the wait and not added to them: the eighth 404 ends
#   the wait, so a run has seven waits of 30 s, three and a half minutes, to
#   become visible, far longer than the second the live race lasted and short
#   enough that a run dispatched wrongly is reported as such. An invisible
#   reading counts against the wait so that a run that appears late cannot
#   push the wait past its budget: 300 - 8 readings still cover 146 minutes,
#   more than the 113 a stage may take. Past the allowance the run fails with
#   the run id, the number of readings and the reason, and nothing is
#   dispatched over it.
# - The entry point at the end of this file is what the workflow runs
#   (2026-12-07, KP-256 step 2). internal-publish.yml executes
#   `python scripts/ci/internal_publish.py`, and a file that only defines
#   functions exits 0: the first real run was green, ended after 0.2 s with no
#   output, and dispatched nothing. Every earlier test imported this module and
#   called main() itself, so none of them could see that nothing called it.
#   tests/tooling/release/publish/verify/test_internal_publish_entry.py runs the
#   command read from the workflow as a process and fails without this entry
#   point; tests/tooling/ci/workflow/test_run_scripts_have_entry_points.py
#   holds the same rule for every script a workflow runs.
"""Publish the internal wheels once a day from the advanced internal track; dispatch only."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

from release_tracks import TrackError, Tracks
from r2_upload import PUBLIC_BASE, NoRedirect, public_request

TRACK = "internal"
WORKFLOW = "wheel-release.yml"
MAX_STAGES = 3
GH_ERRORS = (subprocess.SubprocessError, OSError, ValueError)
POLL_SECONDS = 30
MAX_POLLS = 300
MAX_UNSEEN_READINGS = 8
NOT_FOUND = "gh: Not Found (HTTP 404)\n"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
WHEEL_NAME = re.compile(r"mobe-[0-9][A-Za-z0-9.!+_]*\+g([0-9a-f]{7})-cp312-abi3-[A-Za-z0-9_.]+\.whl")
STAMP = re.compile(r"[0-9a-f]{7}")
STAMPED_NAME = re.compile(r"mobe-[0-9][A-Za-z0-9.!+_]*\+g([0-9A-Fa-f]*)-(?:py3-none|cp[0-9]+-[A-Za-z0-9]+)-[A-Za-z0-9_.-]+\.whl")


def gh(*argv: str) -> str:
    """Run one ``gh api`` call from an argument list and return its stdout as text.

    gh's stderr is captured, so that a 404 can be told from any other failure
    by what gh said, and written to this process's stderr before a failure
    is raised: the run log shows what gh printed, as it did before. A call
    that times out is not retried and its stderr is written back as well.
    """

    try:
        return subprocess.check_output(["gh", "api", *argv], text=True, timeout=120, stderr=subprocess.PIPE).strip()
    except subprocess.TimeoutExpired as error:
        _echo(error.stderr)
        raise
    except subprocess.CalledProcessError as error:
        _echo(error.stderr)
        raise


def _echo(stderr: str | bytes | None) -> None:
    """Write what gh printed on stderr to this process's stderr, decoded if it is bytes."""

    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    sys.stderr.write(stderr or "")
    sys.stderr.flush()


def is_not_found(error: subprocess.CalledProcessError) -> bool:
    """Whether gh failed because the endpoint answered 404 and said nothing else."""

    return error.returncode == 1 and error.stderr == NOT_FOUND


def gh_bytes(*argv: str) -> bytes:
    """Run one ``gh api`` call whose answer is binary."""

    return subprocess.check_output(["gh", "api", *argv], timeout=600)


def sleep(seconds: float) -> None:
    time.sleep(seconds)


def public_manifest(url: str) -> bytes:
    """Read the public manifest; raise FileNotFoundError for 404 and URLError otherwise."""

    try:
        with urllib.request.build_opener(NoRedirect()).open(public_request(url), timeout=30) as response:
            return response.read(64 * 1024 + 1)
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            raise FileNotFoundError(url) from None
        raise


def repo() -> str:
    name = os.environ.get("GITHUB_REPOSITORY", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name):
        raise PublishError("GITHUB_REPOSITORY is not set to an owner/repository")
    return name


class PublishError(RuntimeError):
    """The publication cannot proceed; the run fails and nothing was written."""


def track_sha(tracks: Tracks) -> str:
    """Return the peeled commit of the internal tag; fail unless it is a full lowercase SHA."""

    _raw, sha = tracks.tag(TRACK)
    if not SHA.fullmatch(sha):
        raise PublishError(f"internal resolves to {sha or '<absent>'}, not a full commit SHA")
    return sha


def published_sha7(manifest: bytes) -> str:
    """Return the one +g<sha7> all five published wheels carry."""

    try:
        lines = manifest.decode("ascii").splitlines()
    except UnicodeDecodeError as error:
        raise ValueError("published manifest is not ASCII") from error
    stamps = set()
    for line in lines:
        match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(\S+)", line)
        if match is None:
            raise ValueError(f"published manifest has a malformed checksum entry: {line[:80]!r}")
        wheel = WHEEL_NAME.fullmatch(match.group(2))
        if wheel is None:
            stamped = STAMPED_NAME.fullmatch(match.group(2))
            if stamped is not None and not STAMP.fullmatch(stamped.group(1)):
                stamp = stamped.group(1)
                raise ValueError(
                    f"published wheel {match.group(2)!r} carries the stamp {stamp!r}, which is not "
                    "seven lowercase hexadecimal characters: a stamp is never cut or case-folded"
                )
            raise ValueError(f"published manifest names an unexpected wheel: {match.group(2)!r}")
        stamps.add(wheel.group(1))
    if len(lines) != 5:
        raise ValueError(f"published manifest lists {len(lines)} wheels, expected five")
    if len(stamps) != 1:
        raise ValueError(f"published wheels disagree on their sha7 stamp: {sorted(stamps)}")
    return stamps.pop()


def dispatch(sha: str, *, dry_run: bool, staged: dict | None = None) -> int:
    """Dispatch wheel-release for the internal track at ``sha``; return the run id the API names."""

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


def read_run(run_id: int) -> dict:
    run = json.loads(gh(f"repos/{repo()}/actions/runs/{run_id}"))
    if not isinstance(run, dict):
        raise PublishError(f"run {run_id} has no readable run record")
    return run


def wait_for(run_id: int, *, after_attempt: int = 0) -> dict:
    """Poll one run until it completes or MAX_POLLS readings have passed.

    After a rerun request the previous completed attempt may still be visible.
    A reading that answers 404 before the run was read once is followed by
    the next reading after POLL_SECONDS, at most MAX_UNSEEN_READINGS times.
    """

    seen = False
    unseen = 0
    for reading in range(MAX_POLLS):
        if not seen:
            try:
                run = read_run(run_id)
            except subprocess.CalledProcessError as error:
                if not is_not_found(error):
                    raise
                unseen += 1
                if unseen >= MAX_UNSEEN_READINGS:
                    raise PublishError(
                        f"run {run_id} was never visible after dispatch: "
                        f"{unseen} readings answered HTTP 404"
                    ) from error
                if reading < MAX_POLLS - 1:
                    sleep(POLL_SECONDS)
                continue
            seen = True
        else:
            run = read_run(run_id)
        if run.get("id") != run_id:
            raise PublishError(f"run {run_id} returned a record with id {run.get('id')!r}")
        if run.get("status") == "completed" and not (after_attempt and run.get("run_attempt") == after_attempt):
            return run
        if reading < MAX_POLLS - 1:
            sleep(POLL_SECONDS)
    raise PublishError(f"run {run_id} did not complete within {MAX_POLLS} readings")


def verified(run: dict, run_id: int, sha: str, *, dry_run: bool) -> dict:
    """Require the run to be the successful wheel-release of ``sha`` that admit will accept."""

    expected = {
        "path": f".github/workflows/{WORKFLOW}",
        "head_branch": "dev",
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "display_title": f"wheel-release {TRACK} {sha} dry_run={str(dry_run).lower()}",
    }
    wrong = sorted(key for key, value in expected.items() if run.get(key) != value)
    if wrong:
        raise PublishError(f"run {run_id} is not the successful {WORKFLOW} of {sha}: {wrong} differ")
    if (run.get("head_repository") or {}).get("full_name") != repo():
        raise PublishError(f"run {run_id} belongs to another repository")
    if not SHA.fullmatch(str(run.get("head_sha"))):
        raise PublishError(f"run {run_id} names no full commit as its head")
    return run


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


def manifest_digest(artifact_id: int) -> str:
    """Download the artifact and return the SHA-256 of the SHA256SUMS member's file bytes."""

    archive = gh_bytes(f"repos/{repo()}/actions/artifacts/{artifact_id}/zip")
    with tempfile.TemporaryDirectory(prefix="internal-publish-") as folder:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = [info.filename for info in bundle.infolist() if info.filename == "SHA256SUMS"]
            if len(members) != 1:
                raise PublishError(f"artifact {artifact_id} holds {len(members)} SHA256SUMS members")
            bundle.extract("SHA256SUMS", folder)
        path = Path(folder) / "SHA256SUMS"
        if path.is_symlink() or not path.is_file():
            raise PublishError("SHA256SUMS is not a regular file")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if not DIGEST.fullmatch(digest):
        raise PublishError("the manifest digest is not a SHA-256")
    return digest


def stage(tracks: Tracks, sha: str) -> tuple[int, int, int, str]:
    """Stage ``sha``: return (run id, attempt, artifact id, manifest digest)."""

    run_id = dispatch(sha, dry_run=True)
    run = verified(wait_for(run_id), run_id, sha, dry_run=True)
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise PublishError(f"run {run_id} has an invalid run_attempt: {attempt!r}")
    artifact_id = stage_artifact(run_id, attempt, sha)
    return run_id, attempt, artifact_id, manifest_digest(artifact_id)


def publish(staged: dict) -> tuple[int, bool]:
    """Dispatch the publish and wait; return its run id and whether it succeeded."""

    run_id = dispatch(sha=staged["staged_sha"], dry_run=False, staged=staged)
    run = wait_for(run_id)
    return run_id, run.get("conclusion") == "success"


def report(summary: str, output: str | None = None) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(summary)
    if output is not None:
        target = os.environ.get("GITHUB_OUTPUT")
        if target:
            with open(target, "a", encoding="utf-8") as stream:
                stream.write(output)


def main() -> int:
    try:
        return run(Tracks())
    except PublishError as error:
        print(f"internal-publish: {error}", file=sys.stderr)
        return 1
    except TrackError as error:
        print(f"internal-publish: release-tracks: {error}", file=sys.stderr)
        return 1


def run(tracks: Tracks) -> int:
    manifest_url = f"{PUBLIC_BASE}/wheel/{TRACK}/SHA256SUMS"
    try:
        current = published_sha7(public_manifest(manifest_url))
    except FileNotFoundError:
        current = ""
    sha = track_sha(tracks)
    if current == sha[:7]:
        print(f"NO-PUBLISH: internal wheels already at {sha}")
        return 0
    staged_sha = sha
    for stage_number in range(1, MAX_STAGES + 1):
        run_id, attempt, artifact_id, digest = stage(tracks, staged_sha)
        now = track_sha(tracks)
        advanced = now != staged_sha
        if advanced:
            if not tracks.ancestor(staged_sha, now):
                raise PublishError(f"internal moved from {staged_sha} to {now}, which is not ahead of it")
            print(f"internal advanced from {staged_sha} to {now} while run {run_id} staged; restaging")
            staged_sha = now
            continue
        staged = {"staged_sha": staged_sha, "staged_run_id": str(run_id), "staged_run_attempt": str(attempt),
                  "staged_artifact_id": str(artifact_id), "staged_manifest_sha256": digest}
        publish_run, succeeded = publish(staged)
        if succeeded:
            report(summary_for(staged_sha, run_id, publish_run, artifact_id, digest),
                   output=f"published={staged_sha}\n")
            return 0
        now = track_sha(tracks)
        if now == staged_sha:
            raise PublishError(f"publish run {publish_run} failed and internal is unchanged at {now}")
        if not tracks.ancestor(staged_sha, now):
            raise PublishError(f"internal moved from {staged_sha} to {now}, which is not ahead of it")
        print(f"publish run {publish_run} went stale; internal advanced to {now}; restaging")
        staged_sha = now
    raise PublishError(f"internal advanced {MAX_STAGES} times during this run; giving up until the next day")


def summary_for(sha: str, run_id: int, publish_run: int, artifact_id: int, digest: str) -> str:
    return (
        f"Internal wheel publication: `{sha}`\n\n"
        f"- Stage run: `{run_id}` (artifact `{artifact_id}`)\n"
        f"- Publish run: `{publish_run}`\n"
        f"- SHA256SUMS SHA-256: `{digest}`\n"
    )


if __name__ == "__main__":
    sys.exit(main())
