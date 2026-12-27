"""Prepare immutable version releases and advance stable after wheel publication."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import urlopen

from check_release_changelog import section_spans
from internal_publish import gh, is_not_found
from r2_upload import PUBLIC_BASE, public_request
from release_tracks import TrackError, Tracks
from verify_tailcat_wheels import TARGETS


SHA = r"[0-9a-f]{40}"
DIGEST = r"[0-9a-f]{64}"
POSITIVE = r"[1-9][0-9]*"
VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2,}"
BASELINE = rf"(?:{SHA}|missing)"
RECEIPT_PREFIX = "<!-- mobe-stable-wheel-stage: "
RECEIPT = re.compile(
    rf"{re.escape(RECEIPT_PREFIX)}({BASELINE}):({POSITIVE}):({POSITIVE}):({POSITIVE}):({POSITIVE}):({DIGEST}) -->"
)
R2_MANIFEST = f"{PUBLIC_BASE}/wheel/stable/SHA256SUMS"
WHEEL_LINE = re.compile(rf"{DIGEST}\s+\*?mobe-({VERSION})-(?:cp312-abi3|py3-none)-([A-Za-z0-9_.]+)\.whl")


@dataclass(frozen=True)
class WheelBinding:
    stable_before: str
    formal_run_id: str
    stage_run_id: str
    stage_attempt: str
    artifact_id: str
    digest: str

    def line(self) -> str:
        values = (self.stable_before, self.formal_run_id, self.stage_run_id,
                  self.stage_attempt, self.artifact_id, self.digest)
        return f"{RECEIPT_PREFIX}{':'.join(values)} -->"


def validate_identity(tag: str, sha: str) -> None:
    if not re.fullmatch(f"v{VERSION}", tag):
        raise TrackError("expected v followed by a stable release version")
    if not re.fullmatch(SHA, sha):
        raise TrackError("expected the complete candidate commit SHA")


def version_key(version: str) -> tuple[int, ...]:
    if not re.fullmatch(VERSION, version):
        raise TrackError("expected a canonical stable VERSION")
    return tuple(int(part) for part in re.sub(r"(?:\.0)+$", "", version).split("."))


def stable_state(tracks: Tracks, tag: str, sha: str) -> tuple[str, str]:
    obj, stable = tracks.tag("stable")
    if stable and stable != sha:
        if not tracks.ancestor(stable, sha):
            raise TrackError("refusing backwards or divergent stable move")
        if version_key(tracks.git("show", f"{stable}:VERSION")) >= version_key(tag[1:]):
            raise TrackError("candidate VERSION must be greater than published stable VERSION")
    return obj or "missing", stable


def publication_refs(tracks: Tracks, tag: str, sha: str, before: str, *, allow_published: bool = False) -> str:
    validate_identity(tag, sha)
    if not re.fullmatch(BASELINE, before) or tracks.tag(tag)[1] != sha:
        raise TrackError("stable publication requires the immutable version tag and original stable ref")
    if tracks.git("show", f"{sha}:VERSION") != tag[1:]:
        raise TrackError("candidate VERSION differs from tag")
    obj, current = stable_state(tracks, tag, sha)
    if obj != before and not (allow_published and current == sha):
        raise TrackError("stable ref changed after the version release was prepared")
    return current


def emit(**values: str) -> None:
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as stream:
            for key, value in values.items():
                print(f"{key}={value}", file=stream)


def prepare(tag: str, sha: str, *, create: bool, notes: Path | None, resume: bool = False) -> None:
    validate_identity(tag, sha)
    tracks = Tracks()
    tracks.network("fetch", "--no-tags", "origin", "+refs/heads/dev:refs/remotes/origin/dev")
    if tracks.git("rev-parse", f"{sha}^{{commit}}") != sha or not tracks.ancestor(sha, "origin/dev"):
        raise TrackError("candidate is outside dev history")
    if tracks.git("show", f"{sha}:VERSION") != tag[1:]:
        raise TrackError("candidate VERSION differs from tag")
    changelog = tracks.git("show", f"{sha}:CHANGELOG.md")
    matches = [(start, end) for version, start, end in section_spans(changelog + "\n") if version == tag[1:]]
    if len(matches) != 1:
        raise TrackError("expected one candidate CHANGELOG section")
    start, end = matches[0]
    lines = changelog.splitlines()[start - 1:end - 1]
    if not any(line.strip() and not line.lstrip().startswith(("#", "<!--")) for line in lines[1:]):
        raise TrackError("empty candidate CHANGELOG section")
    version_object, version_commit = tracks.tag(tag)
    before, stable = stable_state(tracks, tag, sha)
    if version_object and not (resume and version_commit == sha):
        raise TrackError(f"immutable tag already exists: {tag}")
    if stable == sha and not version_object:
        raise TrackError("candidate is already stable without the requested version tag")
    if notes:
        notes.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if create and not version_object:
        tracks.git("push", f"--force-with-lease=refs/tags/{tag}:", "origin", f"{sha}:refs/tags/{tag}")
        if tracks.tag(tag)[1] != sha:
            raise TrackError(f"remote ref verification failed: {tag}")
    print(f"candidate {sha} -> {tag}; stable baseline {before}")
    emit(stable_before=before)


def release_binding(tag: str) -> WheelBinding | None:
    repo = os.environ["GITHUB_REPOSITORY"]
    try:
        release = json.loads(gh(f"repos/{repo}/releases/tags/{tag}"))
    except subprocess.CalledProcessError as error:
        if is_not_found(error):
            return None
        raise
    if not isinstance(release, dict) or (
        release.get("tag_name") != tag or release.get("name") != tag
        or release.get("draft") is not False or release.get("prerelease") is not False
    ):
        raise TrackError("expected a public formal version Release")
    body = release.get("body")
    if not isinstance(body, str):
        raise TrackError("version Release lacks its original stable wheel binding")
    rows = [row for row in body.splitlines() if row.startswith(RECEIPT_PREFIX)]
    match = RECEIPT.fullmatch(rows[0]) if len(rows) == 1 else None
    if not match:
        raise TrackError("version Release lacks its original stable wheel binding")
    return WheelBinding(*match.groups())


def expected_binding(before: str, formal_run_id: str) -> WheelBinding:
    binding = WheelBinding(before, formal_run_id, *(os.environ.get(key, "") for key in (
        "STAGED_RUN_ID", "STAGED_RUN_ATTEMPT", "STAGED_ARTIFACT_ID", "STAGED_MANIFEST_SHA256",
    )))
    if not RECEIPT.fullmatch(binding.line()):
        raise TrackError("invalid stable wheel stage binding")
    return binding


def ensure_release(tag: str, sha: str, notes: Path, before: str) -> None:
    validate_identity(tag, sha)
    tracks = Tracks()
    binding = release_binding(tag)
    baseline = binding.stable_before if binding else before
    expected = expected_binding(baseline, os.environ["GITHUB_RUN_ID"])
    stable = publication_refs(tracks, tag, sha, baseline, allow_published=binding is not None)
    if binding is None:
        if stable == sha:
            raise TrackError("already stable without a bound version Release")
        text = notes.read_text(encoding="utf-8").rstrip()
        if any(row.startswith(RECEIPT_PREFIX) for row in text.splitlines()):
            raise TrackError("candidate notes already contain a stable wheel binding")
        notes.write_text(f"{text}\n\n{expected.line()}\n", encoding="utf-8")
        subprocess.run([
            "gh", "release", "create", tag, "--repo", os.environ["GITHUB_REPOSITORY"],
            "--verify-tag", "--title", tag, "--notes-file", str(notes), "--latest=false",
        ], check=True, timeout=120)
        binding = release_binding(tag)
    if binding != expected:
        raise TrackError("version Release differs from the original formal run and wheel stage binding")
    emit(stable_before=baseline, already_stable=str(stable == sha).lower())


def read_manifest(url: str) -> bytes:
    with urlopen(public_request(url), timeout=60) as response:
        return response.read()


def check_public_generation(version: str, digest: str, stable_missing: bool) -> bytes | None:
    try:
        manifest = read_manifest(R2_MANIFEST)
    except HTTPError as error:
        if stable_missing and error.code == 404:
            return
        raise
    rows = [WHEEL_LINE.fullmatch(line) for line in manifest.decode("ascii").splitlines()]
    parsed = [row.groups() for row in rows if row is not None]
    versions = {item[0] for item in parsed}
    platforms = {item[1] for item in parsed}
    expected_platforms = {details[0] for details in TARGETS.values()}
    if len(rows) != 5 or len(parsed) != 5 or len(versions) != 1 or platforms != expected_platforms:
        raise TrackError("invalid public stable wheel manifest")
    published = version_key(versions.pop())
    candidate = version_key(version)
    if published > candidate or (published == candidate and hashlib.sha256(manifest).hexdigest() != digest):
        raise TrackError("public stable wheels already use a newer version or a different manifest for this version")
    return manifest


def check_publication(source_sha: str, version: str, stable_before: str,
                      formal_run_id: str, formal_run_attempt: str) -> bytes | None:
    """Fence stable wheel writes to the active formal run, version and original ref."""
    tag = f"v{version}"
    validate_identity(tag, source_sha)
    wanted = expected_binding(stable_before, formal_run_id)
    if not re.fullmatch(POSITIVE, formal_run_attempt):
        raise TrackError("invalid formal release attempt")
    try:
        repo = os.environ["GITHUB_REPOSITORY"]
        run = json.loads(gh(f"repos/{repo}/actions/runs/{formal_run_id}"))
        expected = {
            "id": int(formal_run_id), "run_attempt": int(formal_run_attempt), "status": "in_progress",
            "event": "workflow_dispatch", "head_branch": "dev", "path": ".github/workflows/release-tag.yml",
            "display_title": f"release-tag {tag} {source_sha} dry_run=false",
        }
        head = run.get("head_repository") if isinstance(run, dict) else None
        if not isinstance(head, dict) or head.get("full_name") != repo or (
            not re.fullmatch(SHA, str(run.get("head_sha")))
            or any(type(run.get(key)) is not type(value) or run[key] != value for key, value in expected.items())
        ):
            raise TrackError("stable publication requires the active formal release run and attempt")
        if release_binding(tag) != wanted:
            raise TrackError("stable publication differs from the version Release binding")
        tracks = Tracks()
        stable = publication_refs(tracks, tag, source_sha, stable_before)
        if stable == source_sha:
            raise TrackError("stable is already published for this candidate")
        return check_public_generation(version, wanted.digest, stable_missing=not stable)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise TrackError("cannot verify stable publication provenance") from error


def verify_publication(tag: str, sha: str, before: str, *, require_published: bool) -> None:
    validate_identity(tag, sha)
    tracks = Tracks()
    binding = expected_binding(before, os.environ["GITHUB_RUN_ID"])
    if release_binding(tag) != binding:
        raise TrackError("version Release differs from the verified wheel stage binding")
    stable = publication_refs(tracks, tag, sha, before, allow_published=True)
    if require_published and stable != sha:
        raise TrackError("stable no longer points at the published candidate")
    github = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/releases/download/{tag}"
    for url in (f"{github}/SHA256SUMS", R2_MANIFEST):
        if hashlib.sha256(read_manifest(url)).hexdigest() != binding.digest:
            raise TrackError("public wheel manifest differs from the successful wheel publication binding")


def promote(tag: str, sha: str, before: str) -> None:
    tracks = Tracks()
    stable = publication_refs(tracks, tag, sha, before, allow_published=True)
    if stable != sha:
        nightly_object, nightly = tracks.tag("nightly")
        refs = {"stable": "" if before == "missing" else before}
        if not nightly or not tracks.ancestor(sha, nightly):
            refs["nightly"] = nightly_object
        leases = [f"--force-with-lease=refs/tags/{name}:{old}" for name, old in refs.items()]
        specs = [f"{sha}:refs/tags/{name}" for name in refs]
        tracks.git("push", "--atomic", *leases, "origin", *specs)
    if publication_refs(tracks, tag, sha, before, allow_published=True) != sha:
        raise TrackError("remote stable ref did not reach the published candidate")
    _, current_nightly = tracks.tag("nightly")
    if not current_nightly or not tracks.ancestor(sha, current_nightly):
        tracks.nightly()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("sha")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--create", action="store_true")
    mode.add_argument("--create-release", type=Path)
    mode.add_argument("--verify-publication", action="store_true")
    mode.add_argument("--promote", action="store_true")
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--resume", action="store_true", help="Reconcile an existing version tag on a retry")
    parser.add_argument("--stable-before", default="")
    parser.add_argument("--require-published", action="store_true")
    args = parser.parse_args()
    try:
        if args.create_release:
            ensure_release(args.tag, args.sha, args.create_release, args.stable_before)
        elif args.verify_publication:
            verify_publication(args.tag, args.sha, args.stable_before, require_published=args.require_published)
        elif args.promote:
            promote(args.tag, args.sha, args.stable_before)
        else:
            prepare(args.tag, args.sha, create=args.create, notes=args.notes, resume=args.resume)
    except (TrackError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
