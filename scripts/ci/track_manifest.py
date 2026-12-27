#!/usr/bin/env python3
# Decision record (five-platform release P2, #1605, coordinator rulings 2026-12-21):
# - One release manifest binds one track, one source commit and one version to
#   the runs that built it: the wheel stage, the package-clients run for macOS,
#   Windows, Linux and Android, and the TestFlight run for iOS. Its status is
#   complete only when all three succeeded. Contract:
#   contract/release/track-release.schema.json; pointer:
#   contract/release/track-pointer.schema.json.
# - The bytes are deterministic: keys sorted, two-space indent, one trailing
#   newline, and no wall-clock field. A retried commit therefore writes the same
#   bytes, which the immutable R2 key accepts and a different manifest cannot
#   replace.
# - wheel-release's publish job is the only R2 writer of a track release. It
#   verifies the manifest binding before it touches R2, publishes the wheels,
#   then writes release/<track>/<version>/release-manifest.json (immutable) and
#   last the pointer release/<track>.json. An incomplete manifest is never
#   published; it stays an artifact of the track-release run that wrote it.
# - Only internal and nightly are accepted. stable keeps release-desktop.yml and
#   desktop_mirror.py, which own release/stable.json, until P7.
"""Build, check and publish the release manifest of one track release."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import urllib.parse
import zipfile

from publish_wheels import require_current_track
from r2_upload import R2, Object, publish_objects

SCHEMA = "mobe-track-release@1"
POINTER_SCHEMA = "mobe-track-pointer@1"
TRACKS = ("internal", "nightly")
RELEASE_EVENTS = ("schedule", "workflow_dispatch")
PARTS = ("wheels", "clients", "ios")
CLIENT_PLATFORMS = ("macos", "windows", "linux", "android")
WORKFLOWS = {"wheels": "wheel-release.yml", "clients": "package-clients.yml", "ios": "testflight.yml"}
MANIFEST_NAME = "release-manifest.json"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
POSITIVE_ID = re.compile(r"[1-9][0-9]*")
BASE_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)+")
PUBLIC_BASE = "https://dl.hyprial.com"


class ManifestError(ValueError):
    """The manifest or its binding is not the one this release may publish."""


def version_for(base: str, sha: str) -> str:
    if not BASE_VERSION.fullmatch(base) or not SHA.fullmatch(sha):
        raise ManifestError("a track version needs a numeric VERSION and a full commit")
    return f"{base}+g{sha[:7]}"


def manifest_key(track: str, version: str) -> str:
    return f"release/{track}/{version}/{MANIFEST_NAME}"


def pointer_key(track: str) -> str:
    return f"release/{track}.json"


def public_url(key: str) -> str:
    """Return the public URL of ``key``, with + written as %2B as install.sh reads it."""

    return f"{PUBLIC_BASE}/{urllib.parse.quote(key, safe='/~')}"


def encode(document: dict) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def assemble(track: str, sha: str, version: str, parts: dict[str, dict]) -> dict:
    """Return the manifest for these part records; status follows the parts."""

    if track not in TRACKS:
        raise ManifestError(f"track {track!r} has no track release; stable waits for P7")
    if set(parts) != set(PARTS):
        raise ManifestError(f"a manifest names exactly the parts {list(PARTS)}")
    failed = [name for name in PARTS if parts[name].get("conclusion") != "success"]
    document = {
        "schema": SCHEMA,
        "track": track,
        "sourceCommit": sha,
        "version": version,
        "status": "incomplete" if failed else "complete",
        "failed": failed,
        "parts": {name: parts[name] for name in PARTS},
    }
    check(document, track=track, sha=sha, version=version)
    return document


def _positive(value: object, label: str) -> None:
    if type(value) is not int or value < 1:
        raise ManifestError(f"{label} must be a positive integer")


def _check_run(name: str, part: dict) -> None:
    if part.get("workflow") != WORKFLOWS[name]:
        raise ManifestError(f"part {name} must name {WORKFLOWS[name]}")
    conclusion = part.get("conclusion")
    if not isinstance(conclusion, str) or not conclusion:
        raise ManifestError(f"part {name} has no conclusion")
    if conclusion == "not-dispatched":
        if part.get("runId") is not None:
            raise ManifestError(f"part {name} was not dispatched but names a run")
        return
    _positive(part.get("runId"), f"part {name} runId")
    _positive(part.get("runAttempt"), f"part {name} runAttempt")


def _check_files(files: object, platforms: list[str]) -> None:
    if not isinstance(files, list) or not files:
        raise ManifestError("part clients lists no files")
    seen = set()
    for row in files:
        if not isinstance(row, dict):
            raise ManifestError("part clients has a file record that is not an object")
        name = row.get("filename")
        if not isinstance(name, str) or not name or "/" in name or name in seen:
            raise ManifestError(f"part clients has an invalid or repeated filename: {name!r}")
        seen.add(name)
        if row.get("platform") not in platforms:
            raise ManifestError(f"file {name} names a platform outside the run: {row.get('platform')!r}")
        _positive(row.get("bytes"), f"file {name} bytes")
        if not DIGEST.fullmatch(str(row.get("sha256"))):
            raise ManifestError(f"file {name} has no SHA-256")
        if not isinstance(row.get("signing"), dict):
            raise ManifestError(f"file {name} has no signing record")
    if sorted({row["platform"] for row in files}) != sorted(platforms):
        raise ManifestError("part clients does not hold a file for every platform it built")


def _check_clients_receipt(part: dict, track: str, sha: str) -> None:
    digests = ("clientsManifestSha256", "clientsSha256sumsSha256")
    if "prerelease" in part:
        if part.keys() & {"releaseTag", *digests}:
            raise ManifestError("part clients mixes a prerelease with a bundle receipt")
        if part["prerelease"] != f"clients-{track}-{sha[:7]}":
            raise ManifestError("part clients names another prerelease")
        return
    if part.get("releaseTag") != track:
        raise ManifestError("part clients releaseTag must name this track")
    for field in digests:
        value = part.get(field)
        if not isinstance(value, str) or not DIGEST.fullmatch(value):
            raise ManifestError(f"part clients {field} must be a lowercase SHA-256 digest")


def _check_success(name: str, part: dict, track: str, sha: str, version: str) -> None:
    if name == "wheels":
        _positive(part.get("artifactId"), "part wheels artifactId")
        if not DIGEST.fullmatch(str(part.get("sha256sums"))):
            raise ManifestError("part wheels has no SHA256SUMS digest")
    elif name == "clients":
        _positive(part.get("artifactId"), "part clients artifactId")
        if part.get("platforms") != list(CLIENT_PLATFORMS):
            raise ManifestError(f"part clients must build {list(CLIENT_PLATFORMS)}")
        _check_clients_receipt(part, track, sha)
        _check_files(part.get("files"), part["platforms"])
    else:
        if part.get("marketingVersion") != version.split("+", 1)[0]:
            raise ManifestError("part ios has another marketing version")
        build = f"{part.get('runNumber')}.{part.get('runAttempt')}"
        _positive(part.get("runNumber"), "part ios runNumber")
        if part.get("buildNumber") != build:
            raise ManifestError("part ios build number is not <run number>.<run attempt>")


def check(document: object, *, track: str, sha: str, version: str) -> dict:
    """Return the manifest when it is a well-formed record of this release."""

    if not isinstance(document, dict) or document.get("schema") != SCHEMA:
        raise ManifestError(f"the manifest is not {SCHEMA}")
    expected = {"track": track, "sourceCommit": sha, "version": version}
    wrong = sorted(key for key, value in expected.items() if document.get(key) != value)
    if wrong:
        raise ManifestError(f"the manifest is for another release: {wrong} differ")
    if track not in TRACKS or not SHA.fullmatch(sha) or version != version_for(version.split("+", 1)[0], sha):
        raise ManifestError("the manifest names an unsupported track, commit or version")
    parts = document.get("parts")
    if not isinstance(parts, dict) or set(parts) != set(PARTS):
        raise ManifestError(f"the manifest names exactly the parts {list(PARTS)}")
    failed = []
    for name in PARTS:
        part = parts[name]
        if not isinstance(part, dict):
            raise ManifestError(f"part {name} is not an object")
        _check_run(name, part)
        if part["conclusion"] == "success":
            _check_success(name, part, track, sha, version)
        else:
            failed.append(name)
    status = "incomplete" if failed else "complete"
    if document.get("status") != status or document.get("failed") != failed:
        raise ManifestError(f"the manifest status must be {status} with failed parts {failed}")
    return document


def pointer(document: dict, body: bytes) -> dict:
    return {
        "schema": POINTER_SCHEMA,
        "track": document["track"],
        "version": document["version"],
        "commit": document["sourceCommit"],
        "manifest": public_url(manifest_key(document["track"], document["version"])),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def parse_binding(value: str) -> tuple[str, str, str]:
    """Split ``<run id>:<artifact id>:<sha256>``; fail unless all three are well formed."""

    fields = value.split(":")
    if (len(fields) != 3 or not POSITIVE_ID.fullmatch(fields[0]) or not POSITIVE_ID.fullmatch(fields[1])
            or not DIGEST.fullmatch(fields[2])):
        raise ManifestError("release_manifest must be <run id>:<artifact id>:<lowercase sha256>")
    return fields[0], fields[1], fields[2]


def _gh_json(endpoint: str) -> dict:
    answer = json.loads(subprocess.check_output(["gh", "api", endpoint], timeout=120))
    if not isinstance(answer, dict):
        raise ManifestError(f"{endpoint} did not answer an object")
    return answer


def bound_manifest(binding: str, *, repo: str, track: str, sha: str, version: str,
                   staged: dict[str, str]) -> bytes:
    """Read the bound manifest from its track-release run and return its verified bytes."""

    run_id, artifact_id, digest = parse_binding(binding)
    run = _gh_json(f"repos/{repo}/actions/runs/{run_id}")
    expected = {"path": ".github/workflows/track-release.yml", "head_branch": "dev"}
    wrong = sorted(key for key, value in expected.items() if run.get(key) != value)
    if wrong or run.get("event") not in RELEASE_EVENTS or (run.get("head_repository") or {}).get("full_name") != repo:
        raise ManifestError(f"run {run_id} is not a track-release run on dev in this repository")
    if not str(run.get("display_title", "")).startswith(f"track-release {track} "):
        raise ManifestError(f"run {run_id} is not a {track} track release")
    artifact = _gh_json(f"repos/{repo}/actions/artifacts/{artifact_id}")
    if (artifact.get("workflow_run") or {}).get("id") != int(run_id) or artifact.get("expired") is not False:
        raise ManifestError(f"artifact {artifact_id} is not an unexpired artifact of run {run_id}")
    archive = subprocess.check_output(["gh", "api", f"repos/{repo}/actions/artifacts/{artifact_id}/zip"], timeout=600)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        if bundle.namelist() != [MANIFEST_NAME]:
            raise ManifestError(f"artifact {artifact_id} must hold only {MANIFEST_NAME}")
        body = bundle.read(MANIFEST_NAME)
    if hashlib.sha256(body).hexdigest() != digest:
        raise ManifestError("the bound manifest digest differs from the artifact bytes")
    try:
        document = json.loads(body)
    except ValueError as error:
        raise ManifestError("the bound manifest is not JSON") from error
    if encode(document) != body:
        raise ManifestError("the bound manifest is not in its canonical encoding")
    check(document, track=track, sha=sha, version=version)
    if document["status"] != "complete":
        raise ManifestError("only a complete manifest is published")
    wheels = document["parts"]["wheels"]
    bound = {"runId": staged["run_id"], "runAttempt": staged["run_attempt"],
             "artifactId": staged["artifact_id"], "sha256sums": staged["sha256sums"]}
    if any(str(wheels.get(key)) != value for key, value in bound.items()):
        raise ManifestError("the manifest records another wheel stage than this publication")
    return body


def _staged() -> dict[str, str]:
    return {
        "run_id": os.environ["STAGED_RUN_ID"],
        "run_attempt": os.environ["STAGED_RUN_ATTEMPT"],
        "artifact_id": os.environ["STAGED_ARTIFACT_ID"],
        "sha256sums": os.environ["STAGED_MANIFEST_SHA256"],
    }


def _bound_from_env() -> bytes:
    return bound_manifest(
        os.environ["RELEASE_MANIFEST"], repo=os.environ["GITHUB_REPOSITORY"],
        track=os.environ["MOBE_RELEASE_TRACK"], sha=os.environ["SOURCE_SHA"],
        version=os.environ["MOBE_TAILCAT_WHEEL_VERSION"], staged=_staged(),
    )


def publish(body: bytes, env: dict[str, str]) -> None:
    """Write the immutable manifest, then the pointer; recheck the track before each write."""

    document = json.loads(body)
    track, sha = document["track"], document["sourceCommit"]
    objects = [
        Object(manifest_key(track, document["version"]), body, "application/json; charset=utf-8"),
        Object(pointer_key(track), encode(pointer(document, body)), "application/json; charset=utf-8"),
    ]
    keys = frozenset(obj.key for obj in objects)
    publish_objects(R2(env), objects, keys.__contains__, verify_each=True,
                    before_put=lambda _object: require_current_track(track, sha),
                    snapshot_prefix=f"release/{track}", immutable_keys=frozenset({objects[0].key}))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify-binding", "publish"))
    args = parser.parse_args(argv)
    try:
        body = _bound_from_env()
        if args.action == "publish":
            publish(body, dict(os.environ))
        print(f"{args.action}: release manifest SHA-256 {hashlib.sha256(body).hexdigest()}")
    except (ManifestError, KeyError, OSError, subprocess.SubprocessError, zipfile.BadZipFile, RuntimeError) as error:
        print(f"track-manifest: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
