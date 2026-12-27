"""Read and verify one attempt-bound client bundle for a release.

The workflow SHA identifies the protected dev packaging code. The full product
SHA is a separate input and must agree with the run title and all manifests.
Publication callers bind the returned archive to their own release receipt.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
import zlib
from collections.abc import Sequence

from internal_publish import DIGEST, SHA, PublishError, gh, gh_bytes, repo

WORKFLOW = "package-clients.yml"
MANIFEST = "clients-manifest.json"
CHECKSUMS = "clients-SHA256SUMS"
EXPECTED_TEAM_ID = "X477ZWLC8H"
UNSIGNED = {"mode": "candidate", "method": "none", "distributable": False}
MACOS_CANDIDATE = {"mode": "candidate", "method": "ad-hoc", "distributable": False}
FAILED_NOTARY_STATUSES = {"failed", "invalid", "error", "rejected", "cancelled"}
CHECKSUM_LINE = re.compile(r"([0-9a-f]{64})  ([A-Za-z0-9_.+-]+)")


def _positive(value: object, label: str) -> int:
    if type(value) is not int or value < 1:
        raise PublishError(f"{label} must be a positive integer")
    return value


def _unique_keys(items: list[tuple[str, object]]) -> dict:
    record = {}
    for key, value in items:
        if key in record:
            raise ValueError(f"duplicate JSON key {key!r}")
        record[key] = value
    return record


def _object(value: object, label: str) -> dict:
    if not isinstance(value, dict):
        raise PublishError(f"{label} is not a JSON object")
    return value


def _json(data: bytes | str, label: str) -> dict:
    try:
        value = json.loads(data, object_pairs_hook=_unique_keys)
    except ValueError as error:
        raise PublishError(f"{label} is not readable JSON: {error}") from error
    return _object(value, label)


def _expect(record: dict, expected: dict, label: str) -> None:
    wrong = sorted(key for key, value in expected.items() if record.get(key) != value)
    if wrong:
        raise PublishError(f"{label} differs in {', '.join(wrong)}")


def _layout(base: str, track: str, signing: str) -> dict[str, tuple[str, dict[str, str]]]:
    macos_suffix = "aarch64-signed.dmg" if signing == "formal" else "aarch64.dmg"
    windows_suffix = "x64-unsigned-setup.exe" if track == "stable" and signing == "formal" else "x64-setup.exe"
    return {
        "macos": ("arm64", {f"mobe_{base}_{macos_suffix}": "dmg"}),
        "windows": ("x86_64", {f"mobe_{base}_{windows_suffix}": "nsis-installer"}),
        "linux": ("x86_64", {f"mobe_{base}_amd64.AppImage": "appimage", f"mobe_{base}_amd64.deb": "deb"}),
        "android": ("arm64", {"mobe-mobile-arm64-v8a.apk": "apk"}),
    }


def _run_identity(endpoint: str, run_id: int, attempt: int, repository: str, title: str) -> dict:
    label = f"client run {run_id} attempt {attempt} provenance"
    run = _json(gh(f"{endpoint}/attempts/{attempt}", "--method", "GET"), label)
    _expect(run, {"id": run_id, "run_attempt": attempt, "path": f".github/workflows/{WORKFLOW}",
                  "event": "workflow_dispatch", "head_branch": "dev", "status": "completed",
                  "conclusion": "success", "display_title": title}, label)
    for field in ("id", "run_attempt"):
        _positive(run[field], f"{label} {field}")
    if not isinstance(run.get("head_sha"), str) or not SHA.fullmatch(run["head_sha"]):
        raise PublishError(f"{label} has no full workflow commit")
    for key in ("repository", "head_repository"):
        record = _object(run.get(key), f"{label} {key}")
        _expect(record, {"full_name": repository}, f"{label} {key}")
        _positive(record.get("id"), f"{label} {key} id")
    return run


def _artifact(endpoint: str, run: dict, name: str, bound_id: int | None) -> int:
    listing = _json(gh(f"{endpoint}/artifacts", "--method", "GET", "-f", f"name={name}"), "client artifact listing")
    rows = listing.get("artifacts")
    if (type(listing.get("total_count")) is not int or listing["total_count"] != 1
            or not isinstance(rows, list) or len(rows) != 1):
        raise PublishError(f"expected one client artifact named {name}")
    artifact = _object(rows[0], "client artifact")
    if artifact.get("name") != name or artifact.get("expired") is not False:
        raise PublishError(f"client artifact {name} has the wrong name or is expired")
    workflow = _object(artifact.get("workflow_run"), "client artifact workflow run")
    _expect(workflow, {
        "id": run["id"], "head_branch": "dev", "head_sha": run["head_sha"],
        "repository_id": run["repository"]["id"], "head_repository_id": run["head_repository"]["id"],
    }, "client artifact workflow run")
    _positive(workflow["id"], "client artifact workflow run id")
    artifact_id = _positive(artifact.get("id"), "client artifact id")
    if bound_id is not None and artifact_id != bound_id:
        raise PublishError(f"client artifact {name} has id {artifact_id}, expected {bound_id}")
    return artifact_id


def _unzip(archive: bytes, expected_names: set[str]) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = bundle.infolist()
            if len(members) != len(expected_names) or {member.orig_filename for member in members} != expected_names:
                raise PublishError("client ZIP must contain the exact installer and manifest files once each")
            if any(member.file_size < 1 or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
                   for member in members):
                raise PublishError("client ZIP contains an empty or non-regular file")
            bodies = {}
            for member in members:
                body = bundle.read(member)
                if len(body) != member.file_size:
                    raise PublishError(f"client ZIP member {member.filename} has the wrong size")
                bodies[member.filename] = body
            return bodies
    except PublishError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, EOFError, zlib.error) as error:
        raise PublishError(f"client artifact is not a readable ZIP: {error}") from error


def _verify_checksums(bodies: dict[str, bytes]) -> dict[str, str]:
    try:
        lines = bodies[CHECKSUMS].decode("ascii").splitlines()
    except UnicodeDecodeError as error:
        raise PublishError(f"{CHECKSUMS} is not ASCII") from error
    records = {}
    for line in lines:
        match = CHECKSUM_LINE.fullmatch(line)
        if match is None or match[2] in records:
            raise PublishError(f"{CHECKSUMS} has a malformed or duplicate entry: {line[:80]!r}")
        records[match[2]] = match[1]
    if records.keys() != bodies.keys() - {CHECKSUMS}:
        raise PublishError(f"{CHECKSUMS} does not list the exact bundle contents")
    for name, digest in records.items():
        if hashlib.sha256(bodies[name]).hexdigest() != digest:
            raise PublishError(f"{name} differs from its digest in {CHECKSUMS}")
    return records


def _macos_formal(signing: dict) -> None:
    _expect(signing, {"mode": "formal", "method": "developer-id", "teamId": EXPECTED_TEAM_ID,
                      "notarized": True, "stapled": True, "distributable": "yes"}, "macOS Developer ID signing")
    if signing["notarized"] is not True or signing["stapled"] is not True:
        raise PublishError("macOS notarization and stapling flags must be true")
    submissions = signing.get("notarySubmissions")
    if not isinstance(submissions, list):
        raise PublishError("macOS notary submissions are unreadable")
    accepted = set()
    for record in submissions:
        record = _object(record, "macOS notary submission")
        status, label, submission_id = record.get("status"), record.get("label"), record.get("id")
        if (not isinstance(status, str) or not status or not isinstance(label, str) or not label
                or not isinstance(submission_id, str) or not submission_id):
            raise PublishError("macOS notary submission is missing a status, label or ID")
        if status.casefold() in FAILED_NOTARY_STATUSES:
            raise PublishError(f"macOS notary submission {label!r} failed")
        if status == "Accepted":
            accepted.add(label)
    if not {"app", "dmg"} <= accepted:
        raise PublishError("macOS lacks accepted app and DMG notary submissions")


def _platform_signing(platform: str, record: dict, signing: str) -> None:
    if platform == "macos" and signing == "formal":
        _macos_formal(record)
        return
    expected = MACOS_CANDIDATE if platform == "macos" else UNSIGNED
    if platform == "android":
        expected = {**UNSIGNED, "method": "persistent-keystore"}
        cert = record.get("certSha256")
        if not isinstance(cert, str) or not DIGEST.fullmatch(cert):
            raise PublishError("Android signing has no certificate SHA-256")
    _expect(record, expected, f"{platform} signing")
    if record["distributable"] is not False:
        raise PublishError(f"{platform} signing must record distributable=false")


def _signing_records(combined: dict, platforms: tuple[str, ...], mode: str) -> dict:
    signing = _object(combined.get("signing"), "combined signing")
    formal = [key for key in platforms if key == "macos" and mode == "formal"]
    candidate = [key for key in platforms if key not in formal]
    _expect(signing, {"mode": mode, "formalPlatforms": formal, "candidatePlatforms": candidate}, "combined signing")
    if formal and not candidate:
        _expect(signing, {"distributable": "yes"}, "combined signing")
    elif signing.get("distributable") is not False:
        raise PublishError("combined signing must record distributable=false")
    records = _object(signing.get("byPlatform"), "per-platform signing")
    if records.keys() != set(platforms):
        raise PublishError("combined signing does not cover the exact platform set")
    for platform, record in records.items():
        _platform_signing(platform, _object(record, f"{platform} signing"), mode)
    return records


def _file_records(value: object, expected: list[dict], label: str) -> None:
    if (not isinstance(value, list) or value != expected
            or any(type(row["bytes"]) is not int for row in value)):
        raise PublishError(f"{label} file records differ from the verified installers")


def _build_wheels(combined: dict, identity: dict, platforms: tuple[str, ...], signing: str) -> None:
    slugs = {"macos": "darwin-arm64", "windows": "windows-amd64", "linux": "linux-amd64"}
    expected = sorted(slugs[key] for key in platforms if key in slugs and (key != "macos" or signing == "candidate"))
    wheels = combined.get("wheels")
    if (not isinstance(wheels, list) or any(not isinstance(wheel, dict) for wheel in wheels)
            or sorted(str(wheel.get("slug")) for wheel in wheels) != expected):
        raise PublishError(f"combined manifest must name the build wheels {expected}")
    for wheel in wheels:
        _expect(wheel, identity, "build wheel record")


def _validate_contents(
    bodies: dict[str, bytes], layout: dict[str, tuple[str, dict[str, str]]], identity: dict,
    run_id: int, attempt: int, signing: str,
) -> None:
    digests = _verify_checksums(bodies)
    platforms = tuple(layout)
    combined = _json(bodies[MANIFEST], MANIFEST)
    _expect(combined, {**identity, "expectedVersion": identity["version"], "shortCommit": identity["sourceCommit"][:7],
                       "runId": run_id, "runAttempt": attempt, "requestedPlatforms": list(platforms),
                       "builtPlatforms": list(platforms)}, "combined manifest identity")
    _positive(combined["runId"], "combined manifest runId")
    _positive(combined["runAttempt"], "combined manifest runAttempt")
    mode_by_platform = _signing_records(combined, platforms, signing)
    _build_wheels(combined, identity, platforms, signing)
    platform_records = _object(combined.get("platforms"), "combined platform records")
    if platform_records.keys() != layout.keys():
        raise PublishError("combined platform records do not match the exact platform set")
    all_files = []
    for platform, (arch, installers) in layout.items():
        name = f"manifest-{platform}-{arch}.json"
        platform_manifest = _json(bodies[name], name)
        mode = mode_by_platform[platform]
        _expect(platform_manifest, {**identity, "platform": platform, "arch": arch, "signing": mode}, name)
        files = [{"filename": filename, "kind": kind, "bytes": len(bodies[filename]), "sha256": digests[filename]}
                 for filename, kind in installers.items()]
        _file_records(platform_manifest.get("artifacts"), files, name)
        records = [{**row, "platform": platform, "arch": arch, "signing": mode} for row in files]
        platform_record = _object(platform_records[platform], f"combined {platform} record")
        _expect(platform_record, {"arch": arch, "signing": mode, "manifestFile": name,
                                  "format": platform_manifest.get("format"),
                                  "runnerScope": platform_manifest.get("runnerScope")}, f"combined {platform} record")
        _file_records(platform_record.get("artifacts"), records, f"combined {platform} record")
        all_files.extend(records)
    _file_records(combined.get("files"), all_files, MANIFEST)


def download_client_bundle(
    run_id: int, run_attempt: int, *, track: str, source_sha: str, version: str, platforms: Sequence[str],
    signing: str = "formal", artifact_id: int | None = None,
) -> tuple[int, dict[str, bytes]]:
    """Download one exact packaging attempt, verify the entire bundle and return its ID and bytes.

    With an artifact ID this is a replay of a bound receipt. Stable callers
    own the release-level admission for specifying candidate signing or a
    platform subset. This function only reads and verifies packaging evidence.
    """
    import track_manifest as tm

    _positive(run_id, "client run id")
    _positive(run_attempt, "client run attempt")
    if artifact_id is not None:
        _positive(artifact_id, "bound client artifact id")
    if not SHA.fullmatch(source_sha):
        raise PublishError("client bundle requires a full product commit SHA")
    if track not in (*tm.TRACKS, "stable") or signing not in ("formal", "candidate"):
        raise PublishError("client bundle track or signing is unsupported")
    base = version.split("+", 1)[0]
    expected_version = base if track == "stable" else f"{base}+g{source_sha[:7]}"
    if not tm.BASE_VERSION.fullmatch(base) or version != expected_version:
        raise PublishError("client bundle version does not match its track and source commit")
    platforms = tuple(platforms)
    if not platforms or platforms != tuple(key for key in tm.CLIENT_PLATFORMS if key in platforms):
        raise PublishError("client bundle requires an ordered selection of release platforms")
    if track in tm.TRACKS and (signing != "formal" or platforms != tm.CLIENT_PLATFORMS):
        raise PublishError("rolling client bundle requires formal signing and all four platforms")

    repository = repo()
    run_endpoint = f"repos/{repository}/actions/runs/{run_id}"
    title = f"package-clients {track} {source_sha} platforms={','.join(platforms)} signing={signing}"
    run = _run_identity(run_endpoint, run_id, run_attempt, repository, title)
    name = f"mobe-clients-{track}-{source_sha[:7]}-{run_attempt}"
    verified_id = _artifact(run_endpoint, run, name, artifact_id)
    archive = gh_bytes(f"repos/{repository}/actions/artifacts/{verified_id}/zip")
    all_layouts = _layout(base, track, signing)
    layout = {platform: all_layouts[platform] for platform in platforms}
    expected_names = {MANIFEST, CHECKSUMS}
    for platform, (arch, installers) in layout.items():
        expected_names.add(f"manifest-{platform}-{arch}.json")
        expected_names.update(installers)
    bodies = _unzip(archive, expected_names)
    del archive
    identity = {"sourceCommit": source_sha, "track": track, "version": version}
    _validate_contents(bodies, layout, identity, run_id, run_attempt, signing)
    return verified_id, bodies


def client_receipt(track: str, artifact_id: int, bodies: dict[str, bytes]) -> dict:
    """Return the artifact and file binding for a client bundle that passed verification."""
    combined = _json(bodies[MANIFEST], MANIFEST)
    return {
        "releaseTag": track,
        "artifactId": artifact_id,
        "platforms": combined["builtPlatforms"],
        "files": combined["files"],
        "clientsManifestSha256": hashlib.sha256(bodies[MANIFEST]).hexdigest(),
        "clientsSha256sumsSha256": hashlib.sha256(bodies[CHECKSUMS]).hexdigest(),
    }


def verify_client_receipt(part: dict, *, track: str, source_sha: str, version: str) -> dict[str, bytes]:
    """Revalidate a successful rolling client part before retaining or publishing it."""
    from track_manifest import CLIENT_PLATFORMS, TRACKS

    if (track not in TRACKS or part.get("workflow") != WORKFLOW or part.get("conclusion") != "success" or part.get("releaseTag") != track
            or "prerelease" in part or part.get("platforms") != list(CLIENT_PLATFORMS)):
        raise PublishError("rolling publication requires a new client receipt for this track")
    for key in ("clientsManifestSha256", "clientsSha256sumsSha256"):
        digest = part.get(key)
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise PublishError(f"new client receipt has an invalid {key}")
    run_id = _positive(part.get("runId"), "bound client run id")
    attempt = _positive(part.get("runAttempt"), "bound client run attempt")
    bound_id = _positive(part.get("artifactId"), "bound client artifact id")
    artifact_id, bodies = download_client_bundle(
        run_id, attempt, track=track, source_sha=source_sha, version=version,
        platforms=CLIENT_PLATFORMS, artifact_id=bound_id,
    )
    for key, value in client_receipt(track, artifact_id, bodies).items():
        if part.get(key) != value:
            raise PublishError(f"client bundle {key} differs from the bound client receipt")
    return bodies


def verified_clients(document: dict) -> dict[str, bytes]:
    """Validate a complete rolling release manifest and read back its bound client files."""
    import track_manifest as tm

    document = _object(document, "track release manifest")
    track, source_sha, version = document.get("track"), document.get("sourceCommit"), document.get("version")
    if not isinstance(track, str) or not isinstance(source_sha, str) or not isinstance(version, str):
        raise PublishError("track release manifest has an invalid track, source commit or version")
    try:
        tm.check(document, track=track, sha=source_sha, version=version)
    except tm.ManifestError as error:
        raise PublishError(f"invalid track release manifest: {error}") from error
    if document["status"] != "complete":
        raise PublishError("client publication requires a complete track release manifest")
    return verify_client_receipt(document["parts"]["clients"], track=track, source_sha=source_sha, version=version)
