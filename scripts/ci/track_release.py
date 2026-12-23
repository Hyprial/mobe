#!/usr/bin/env python3
# Decision record (five-platform release P2, #1605, coordinator rulings 2026-12-21):
# - Since 2026-12-21 (owner) a daily schedule releases internal and
#   release-nightly-promote.yml starts the nightly release; both, like a manual
#   dispatch, run this script unchanged. Only internal and nightly are accepted.
# - build admits the commit the track tag names now, stops when the public
#   release manifest of that version exists, and refuses when the track's
#   public wheels already carry that commit from a run this release cannot bind
#   (a manual internal-publish or wheel-release). It then dispatches the wheel stage,
#   package-clients (macOS, Windows, Linux, Android, formal signing) and
#   testflight, waits for all three and writes the release manifest. A dry run
#   dispatches only the wheel stage: a candidate or signed client run would use
#   the prerelease tag and the TestFlight build number of a real release.
# - A dry run also reads the track's public pointer and manifest (2026-12-21): run
#   50721547119 stopped half published because the download domain did not serve
#   the new path, which no dry run had read. Before a track's first release there
#   is nothing to read and the check says UNKNOWN.
# - The manifest is written once right after the dispatches, with the runs
#   still in progress, and again at the end, so an interrupted job still leaves
#   the run IDs in its artifact.
# - Resume reads the manifest artifact of an earlier track-release run
#   (resume_run_id, or this run when its build job is rerun). A part that
#   succeeded is kept as recorded; a part whose run is still going is waited
#   for; a failed run is rerun with its failed jobs on the same run; a part that
#   was never dispatched is dispatched. A single platform is never dispatched
#   on its own (ruling 2026-12-21).
# - commit dispatches the wheel-release publication with the stage binding and
#   the manifest binding, waits, and reads back the public manifest and
#   pointer. wheel-release's publish job is the only writer of either.
# - nightly must still name the commit at each admission and write; internal may
#   have moved on to a descendant (GAP 3, scripts/ci/internal_lag.py).
"""Dispatch, wait for and record one internal or nightly five-platform release."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse
import zipfile

from publish_wheels import require_current_track
from r2_upload import public_wheel_manifest
from internal_publish import (
    GH_ERRORS, PublishError, gh, gh_bytes, manifest_digest, public_manifest, published_sha7, read_run, repo,
    report, wait_for,
)
from release_tracks import TrackError, Tracks
import track_manifest as tm
from track_manifest import ManifestError

CLIENT_PLATFORMS = ",".join(tm.CLIENT_PLATFORMS)
MANIFEST_ARTIFACT = re.compile(r"release-manifest-(internal|nightly)-([1-9][0-9]*)")
PUBLIC_BASE = tm.PUBLIC_BASE


def output(**values: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as stream:
            for key, value in values.items():
                stream.write(f"{key}={value}\n")


def dispatch(workflow: str, inputs: dict[str, str]) -> int:
    """Dispatch ``workflow`` on dev with ``inputs``; return the run id the API names."""

    fields = ["-f", "ref=dev", "-F", "return_run_details=true"]
    for key, value in inputs.items():
        fields += ["-f", f"inputs[{key}]={value}"]
    endpoint = f"repos/{repo()}/actions/workflows/{workflow}/dispatches"
    answer = gh("--method", "POST", "-H", "X-GitHub-Api-Version: 2022-11-28", endpoint, *fields)
    try:
        run_id = json.loads(answer)["workflow_run_id"]
    except (ValueError, KeyError, TypeError) as error:
        raise PublishError(f"the {workflow} dispatch returned no run id: {answer[:200]!r}") from error
    if type(run_id) is not int or run_id < 1:
        raise PublishError(f"the {workflow} dispatch returned an invalid run id: {run_id!r}")
    print(f"dispatched {workflow} {inputs} as run {run_id}")
    return run_id


def rerun_failed(run_id: int) -> int:
    """Rerun the failed jobs of a completed run; return the attempt that failed."""

    attempt = read_run(run_id).get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise PublishError(f"run {run_id} has an invalid run_attempt: {attempt!r}")
    gh("--method", "POST", f"repos/{repo()}/actions/runs/{run_id}/rerun-failed-jobs")
    print(f"reran the failed jobs of run {run_id} after attempt {attempt}")
    return attempt


def inputs_for(name: str, track: str, sha: str) -> dict[str, str]:
    if name == "wheels":
        return {"track": track, "sha": sha, "dry_run": "true"}
    if name == "clients":
        return {"track": track, "sha": sha, "platforms": CLIENT_PLATFORMS, "signing": "formal"}
    return {"ref": sha, "track": track}


def admit(tracks: Tracks, track: str) -> tuple[str, str]:
    """Return (commit, version) for the commit the track tag names now."""

    if track not in tm.TRACKS:
        raise PublishError(f"track {track!r} has no track release; stable waits for P7")
    _raw, sha = tracks.tag(track)
    if not tm.SHA.fullmatch(sha):
        raise PublishError(f"{track} resolves to {sha or '<absent>'}, not a full commit SHA")
    return sha, tm.version_for(tracks.git("show", f"{sha}:VERSION"), sha)


def released(tracks: Tracks, track: str, sha: str, version: str) -> bool:
    """Whether this version is fully published: its manifest and a pointer at it or at a later commit.

    The pointer is written after the manifest behind its own track check, so a
    public manifest without its pointer is a commit that stopped half way; it
    is reported rather than taken as done.
    """

    try:
        body = public_manifest(tm.public_url(tm.manifest_key(track, version)))
    except FileNotFoundError:
        return False
    try:
        current = json.loads(public_manifest(tm.public_url(tm.pointer_key(track))))
    except FileNotFoundError:
        current = {}
    if current.get("version") == version and current.get("sha256") == hashlib.sha256(body).hexdigest():
        return True
    later = str(current.get("commit", ""))
    if tm.SHA.fullmatch(later) and later != sha:
        try:
            tracks.git("merge-base", "--is-ancestor", sha, later)
            return True
        except TrackError:
            pass
    raise PublishError(
        f"the {track} manifest of {version} is public but release/{track}.json names "
        f"{current.get('version') or 'nothing'}; rerun the commit job of the run that published it"
    )


def check_public_read(track: str) -> str:
    """Read the track's public pointer and its manifest in both spellings of +; return one summary line.

    A track that never released has nothing to read, so the answer is UNKNOWN
    and not a pass. Any other failure raises.
    """

    try:
        current = json.loads(public_manifest(tm.public_url(tm.pointer_key(track))))
    except FileNotFoundError:
        return f"public read check: UNKNOWN, release/{track}.json is not public (never released, or not served)"
    try:
        key = tm.manifest_key(track, current["version"])
        encoded = tm.public_url(key)
        if current["manifest"] != encoded:
            raise PublishError(f"release/{track}.json names {current['manifest']!r}, not {encoded!r}")
        for url in (encoded, f"{PUBLIC_BASE}/{key}"):
            if hashlib.sha256(public_manifest(url)).hexdigest() != current["sha256"]:
                raise PublishError(f"{url} does not serve the bytes release/{track}.json names")
    except FileNotFoundError as error:
        raise PublishError(f"release/{track}.json is public but its manifest is not: {error}") from None
    except (KeyError, TypeError) as error:
        raise PublishError(f"release/{track}.json is not a track pointer: {error!r}") from None
    return f"public read check: PASS, release/{track}.json and the manifest of {current['version']}"


def require_unpublished_wheels(track: str, sha: str, own_digest: str | None) -> None:
    """Refuse when the public wheels already carry ``sha`` from a stage this release does not record."""

    try:
        body = public_wheel_manifest(track, public_base=PUBLIC_BASE, fetch=public_manifest)
    except FileNotFoundError:
        return
    if published_sha7(body) != sha[:7]:
        return
    if own_digest is not None and hashlib.sha256(body).hexdigest() == own_digest:
        return
    raise PublishError(
        f"the {track} wheels of {sha} were published by another run; this release cannot bind "
        "their stage, so it would fail at commit. Wait for the next commit on the track."
    )


def _identity(run: dict, name: str) -> None:
    workflow = tm.WORKFLOWS[name]
    expected = {"path": f".github/workflows/{workflow}", "head_branch": "dev", "event": "workflow_dispatch",
                "status": "completed"}
    wrong = sorted(key for key, value in expected.items() if run.get(key) != value)
    if wrong or (run.get("head_repository") or {}).get("full_name") != repo():
        raise PublishError(f"run {run.get('id')} is not a completed {workflow} dispatch on dev: {wrong} differ")


def _artifact(run_id: int, prefix: str, newest_attempt: int) -> tuple[int, int]:
    """Return (attempt, id) of the newest unexpired ``<prefix><attempt>`` artifact, at most ``newest_attempt``.

    A rerun of only the failed jobs keeps the artifacts of the attempt that
    built them, so the bundle's attempt can be older than the run's.
    """

    answer = json.loads(gh(f"repos/{repo()}/actions/runs/{run_id}/artifacts", "--method", "GET", "-f", "per_page=100"))
    found = []
    for row in answer.get("artifacts") or []:
        name = str(row.get("name"))
        attempt = name.removeprefix(prefix)
        if name.startswith(prefix) and tm.POSITIVE_ID.fullmatch(attempt) and int(attempt) <= newest_attempt \
                and row.get("expired") is False and type(row.get("id")) is int:
            found.append((int(attempt), row["id"]))
    if not found:
        raise PublishError(f"run {run_id} has no unexpired artifact named {prefix}<attempt>")
    return max(found)


def _release_assets(tag: str, sha: str) -> dict[str, dict]:
    release = json.loads(gh(f"repos/{repo()}/releases/tags/{urllib.parse.quote(tag, safe='')}", "--method", "GET"))
    if release.get("prerelease") is not True or release.get("draft") is not False:
        raise PublishError(f"Release {tag} is not a published prerelease")
    if release.get("target_commitish") != sha:
        raise PublishError(f"Release {tag} targets {release.get('target_commitish')!r}, not {sha}")
    return {asset["name"]: asset for asset in release.get("assets") or []}


def _asset_bytes(asset: dict) -> bytes:
    return gh_bytes("-H", "Accept: application/octet-stream", f"repos/{repo()}/releases/assets/{asset['id']}")


def _sums(body: bytes) -> dict[str, str]:
    entries = {}
    for line in body.decode("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})\s+\*?(\S+)", line)
        if match is None or match.group(2) in entries:
            raise PublishError(f"SHA256SUMS has a malformed or repeated entry: {line[:80]!r}")
        entries[match.group(2)] = match.group(1)
    return entries


def clients_files(track: str, sha: str, version: str) -> list[dict]:
    """Return the file records of the clients prerelease after checking every asset digest."""

    tag = f"clients-{track}-{sha[:7]}"
    assets = _release_assets(tag, sha)
    for name in ("SHA256SUMS", "clients-manifest.json"):
        if name not in assets:
            raise PublishError(f"Release {tag} has no {name}")
    sums = _sums(_asset_bytes(assets["SHA256SUMS"]))
    if set(sums) != set(assets) - {"SHA256SUMS"}:
        raise PublishError(f"Release {tag} holds assets that SHA256SUMS does not list, or lacks some it lists")
    for name, digest in sums.items():
        if assets[name].get("digest") != f"sha256:{digest}":
            raise PublishError(f"Release {tag} asset {name} does not have the digest SHA256SUMS names")
    combined_body = _asset_bytes(assets["clients-manifest.json"])
    if hashlib.sha256(combined_body).hexdigest() != sums["clients-manifest.json"]:
        raise PublishError(f"Release {tag} clients-manifest.json differs from SHA256SUMS")
    combined = json.loads(combined_body)
    identity = {"sourceCommit": sha, "track": track, "version": version,
                "builtPlatforms": list(tm.CLIENT_PLATFORMS)}
    wrong = sorted(key for key, value in identity.items() if combined.get(key) != value)
    if wrong:
        raise PublishError(f"Release {tag} clients-manifest.json is for another build: {wrong} differ")
    files = []
    for row in combined.get("files") or []:
        name = row.get("filename")
        if name not in sums or sums[name] != row.get("sha256") or assets[name].get("size") != row.get("bytes"):
            raise PublishError(f"Release {tag} asset {name!r} differs from clients-manifest.json")
        files.append({key: row.get(key) for key in ("platform", "arch", "kind", "filename", "bytes", "sha256", "signing")})
    return files


def record(name: str, run: dict, track: str, sha: str, version: str) -> dict:
    """Return the manifest part for a completed run of part ``name``."""

    _identity(run, name)
    run_id, attempt = run["id"], run.get("run_attempt")
    part = {"workflow": tm.WORKFLOWS[name], "runId": run_id, "runAttempt": attempt,
            "conclusion": run.get("conclusion") or "unknown"}
    titles = {
        "wheels": f"wheel-release {track} {sha} dry_run=true",
        "clients": f"package-clients {track} {sha} platforms={CLIENT_PLATFORMS} signing=formal",
    }
    if name in titles and run.get("display_title") != titles[name]:
        raise PublishError(f"run {run_id} is not the {name} run of this release: {run.get('display_title')!r}")
    if part["conclusion"] != "success":
        return part
    if name == "wheels":
        built, artifact_id = _artifact(run_id, f"mobe-wheels-{track}-{sha}-", attempt)
        if built != attempt:
            raise PublishError(f"wheel stage run {run_id} attempt {attempt} has no artifact of its own attempt")
        part.update(artifactId=artifact_id, sha256sums=manifest_digest(artifact_id))
    elif name == "clients":
        part.update(artifactId=_artifact(run_id, f"mobe-clients-{track}-{sha[:7]}-", attempt)[1],
                    platforms=list(tm.CLIENT_PLATFORMS), prerelease=f"clients-{track}-{sha[:7]}",
                    files=clients_files(track, sha, version))
    else:
        part.update(runNumber=run.get("run_number"), buildNumber=f"{run.get('run_number')}.{attempt}",
                    marketingVersion=version.split("+", 1)[0])
    return part


def previous(run_id: int, track: str, sha: str, version: str, *, before_attempt: int | None = None) -> dict | None:
    """Return the latest manifest an earlier attempt of track-release run ``run_id`` uploaded.

    A manifest of another commit than ``sha`` is resumed only when the track
    still admits that commit (internal: a green ancestor, GAP 3).
    """

    run = read_run(run_id)
    expected = {"path": ".github/workflows/track-release.yml", "head_branch": "dev"}
    if any(run.get(key) != value for key, value in expected.items()) or run.get("event") not in tm.RELEASE_EVENTS or \
            (run.get("head_repository") or {}).get("full_name") != repo():
        raise PublishError(f"run {run_id} is not a track-release run on dev in this repository")
    answer = json.loads(gh(f"repos/{repo()}/actions/runs/{run_id}/artifacts", "--method", "GET"))
    found = []
    for row in answer.get("artifacts") or []:
        match = MANIFEST_ARTIFACT.fullmatch(str(row.get("name")))
        if match and match.group(1) == track and row.get("expired") is False and \
                (before_attempt is None or int(match.group(2)) < before_attempt):
            found.append((int(match.group(2)), row["id"]))
    if not found:
        return None
    _attempt, artifact_id = max(found)
    with zipfile.ZipFile(io.BytesIO(gh_bytes(f"repos/{repo()}/actions/artifacts/{artifact_id}/zip"))) as bundle:
        document = json.loads(bundle.read(tm.MANIFEST_NAME))
    earlier = str(document.get("sourceCommit")) if isinstance(document, dict) else ""
    try:
        if earlier != sha and tm.SHA.fullmatch(earlier):
            require_current_track(track, earlier)
            version = str(document.get("version"))
            sha = earlier
        tm.check(document, track=track, sha=sha, version=version)
    except (ManifestError, RuntimeError) as error:
        raise PublishError(f"run {run_id} cannot be resumed while {track} names {sha}: {error}") from error
    if document["status"] == "complete":
        raise PublishError(f"run {run_id} already recorded a complete release; rerun its commit job instead")
    return document


def write(out: Path, track: str, sha: str, version: str, parts: dict[str, dict]) -> dict:
    document = tm.assemble(track, sha, version, parts)
    body = tm.encode(document)
    out.mkdir(parents=True, exist_ok=True)
    (out / tm.MANIFEST_NAME).write_bytes(body)
    output(manifest="written", status=document["status"], manifest_sha256=hashlib.sha256(body).hexdigest())
    return document


def build(tracks: Tracks, track: str, *, dry_run: bool, out: Path, resume_run_id: int | None) -> int:
    sha, version = admit(tracks, track)
    output(sha=sha, version=version)
    if released(tracks, track, sha, version):
        print(f"NO-PUBLISH: the {track} release {version} is already published")
        output(status="published")
        return 0
    earlier = None
    if resume_run_id is not None:
        earlier = previous(resume_run_id, track, sha, version)
        if earlier is None:
            raise PublishError(f"run {resume_run_id} holds no release manifest to resume")
    elif int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")) > 1:
        earlier = previous(int(os.environ["GITHUB_RUN_ID"]), track, sha, version,
                           before_attempt=int(os.environ["GITHUB_RUN_ATTEMPT"]))
    if dry_run and earlier is not None:
        raise PublishError("a dry run does not resume")
    if earlier is not None and earlier["sourceCommit"] != sha:
        sha, version = earlier["sourceCommit"], earlier["version"]
        output(sha=sha, version=version)
    wheels = (earlier or {}).get("parts", {}).get("wheels", {})
    require_unpublished_wheels(track, sha, wheels.get("sha256sums") if wheels.get("conclusion") == "success" else None)
    if dry_run:
        public = check_public_read(track)
        print(public)
        run = wait_for(dispatch(tm.WORKFLOWS["wheels"], inputs_for("wheels", track, sha)))
        part = record("wheels", run, track, sha, version)
        plan = {name: inputs_for(name, track, sha) for name in ("clients", "ios")}
        report(f"Dry run of the {track} release {version}: wheel stage `{part}`; not dispatched: `{plan}`\n\n{public}\n")
        print(f"dry run: wheel stage {part['conclusion']}; would dispatch {plan}")
        output(status="dry-run")
        return 0 if part["conclusion"] == "success" else 1
    parts, waiting = {}, {}
    for name in tm.PARTS:
        part = (earlier or {}).get("parts", {}).get(name)
        try:
            if part is not None and part["conclusion"] == "success":
                parts[name] = part
            elif part is not None and part.get("runId") is not None:
                run = read_run(part["runId"])
                after = rerun_failed(part["runId"]) if run.get("status") == "completed" and \
                    run.get("conclusion") != "success" else 0
                waiting[name] = (part["runId"], after)
            else:
                waiting[name] = (dispatch(tm.WORKFLOWS[name], inputs_for(name, track, sha)), 0)
        except GH_ERRORS as error:
            print(f"{name}: dispatch or rerun failed: {error}", file=sys.stderr)
            parts[name] = {"workflow": tm.WORKFLOWS[name], "runId": None, "runAttempt": None,
                           "conclusion": "not-dispatched"}
    for name, (run_id, _after) in waiting.items():
        parts[name] = {"workflow": tm.WORKFLOWS[name], "runId": run_id, "runAttempt": 1, "conclusion": "in_progress"}
    write(out, track, sha, version, parts)
    for name, (run_id, after) in waiting.items():
        parts[name] = record(name, wait_for(run_id, after_attempt=after), track, sha, version)
    document = write(out, track, sha, version, parts)
    wheels = document["parts"]["wheels"]
    if wheels["conclusion"] == "success":
        output(staged_run_id=str(wheels["runId"]), staged_run_attempt=str(wheels["runAttempt"]),
               staged_artifact_id=str(wheels["artifactId"]), staged_manifest_sha256=wheels["sha256sums"])
    report(f"Release manifest of {track} {version}: `{document['status']}`; failed: {document['failed']}\n")
    print(f"{track} {version}: {document['status']}; failed parts: {document['failed']}")
    return 0 if document["status"] == "complete" else 1


def commit(track: str) -> int:
    """Dispatch the wheel publication with both bindings, wait, and read back the manifest and pointer."""

    sha, version = os.environ["SOURCE_SHA"], os.environ["RELEASE_VERSION"]
    digest = os.environ["MANIFEST_SHA256"]
    binding = f"{os.environ['GITHUB_RUN_ID']}:{os.environ['MANIFEST_ARTIFACT_ID']}:{digest}"
    tm.parse_binding(binding)
    inputs = {"track": track, "sha": sha, "dry_run": "false",
              "staged_run_id": os.environ["STAGED_RUN_ID"], "staged_run_attempt": os.environ["STAGED_RUN_ATTEMPT"],
              "staged_artifact_id": os.environ["STAGED_ARTIFACT_ID"],
              "staged_manifest_sha256": os.environ["STAGED_MANIFEST_SHA256"], "release_manifest": binding}
    run_id = dispatch(tm.WORKFLOWS["wheels"], inputs)
    run = wait_for(run_id)
    if run.get("conclusion") != "success" or run.get("display_title") != f"wheel-release {track} {sha} dry_run=false":
        raise PublishError(f"publication run {run_id} did not succeed: {run.get('conclusion')!r}")
    body = public_manifest(tm.public_url(tm.manifest_key(track, version)))
    if hashlib.sha256(body).hexdigest() != digest:
        raise PublishError("the public release manifest differs from the bound manifest")
    current = json.loads(public_manifest(tm.public_url(tm.pointer_key(track))))
    if current.get("version") != version or current.get("sha256") != digest:
        raise PublishError(f"release/{track}.json does not name {version} with the bound manifest")
    report(f"Published the {track} release {version}: publication run `{run_id}`, manifest `{digest}`\n")
    print(f"published {track} {version} in run {run_id}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "commit"))
    parser.add_argument("--track", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.track not in tm.TRACKS:
            raise PublishError(f"track {args.track!r} has no track release; stable waits for P7")
        if args.action == "commit":
            return commit(args.track)
        resume = os.environ.get("RESUME_RUN_ID", "")
        if resume and not tm.POSITIVE_ID.fullmatch(resume):
            raise PublishError("resume_run_id must be a run id")
        if args.out is None:
            raise PublishError("build needs --out")
        return build(Tracks(), args.track, dry_run=os.environ.get("DRY_RUN") == "true", out=args.out,
                     resume_run_id=int(resume) if resume else None)
    except (PublishError, ManifestError, KeyError) as error:
        print(f"track-release: {error}", file=sys.stderr)
        return 1
    except TrackError as error:
        print(f"track-release: release-tracks: {error}", file=sys.stderr)
        return 1
    except GH_ERRORS as error:
        print(f"track-release: {type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
