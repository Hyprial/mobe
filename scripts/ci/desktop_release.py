#!/usr/bin/env python3
"""Attach verified desktop client assets to an existing version Release.

Decision record (Gap 4, D11/D12; extended 2026-12-14): this is orchestration
only. Admission binds the version and stable tags to one dev commit and checks
all five stable wheels and their checksum manifest. macOS defaults to Developer
ID signing and notarization. An explicit candidate dispatch requires an ad-hoc
DMG and a warning in the version Release notes. Windows and Linux stay unsigned.
Publication requires the successful run's unexpired run-attempt artifact to
match every prerelease asset byte-for-byte. Identical target bytes are skipped;
different bytes stop all writes. A supplied run id resumes the same verification
path after a timeout or partial attachment. A candidate dispatch reads the
clients-stable-<sha7>-candidate prerelease and a formal one reads
clients-stable-<sha7>, so neither mode can take the other's assets (2026-12-21).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import zipfile

from attach_wheel_assets import WheelSetError, asset_plan
from internal_publish import (
    SHA,
    PublishError,
    gh,
    gh_bytes,
    is_not_found,
    public_manifest,
    read_run,
    report,
    repo,
    sleep,
)
from internal_track import require_dev_history
from r2_upload import PUBLIC_BASE, public_wheel_manifest
from release_tracks import TrackError, Tracks

WORKFLOW = "package-clients.yml"
VERSION_TAG = re.compile(r"v[0-9]+(?:\.[0-9]+)+")
EXPECTED_TEAM_ID = "X477ZWLC8H"
MACOS_SIGNING_MODES = ("formal", "candidate")
MACOS_NOTARIZATION_NOTICE = "The macOS DMG is ad-hoc signed and not notarized."
DESKTOP = {
    "macos": ("arm64", {"dmg": "aarch64-signed.dmg"}),
    "windows": ("x86_64", {"nsis-installer": "x64-unsigned-setup.exe"}),
    "linux": ("x86_64", {"appimage": "amd64.AppImage", "deb": "amd64.deb"}),
}
PACKAGING_PLATFORMS = ",".join(DESKTOP)
UNSIGNED_PLATFORMS = ["windows", "linux"]
POLL_SECONDS = 30
ACTIVE_MAX_POLLS = 720
MAX_UNSEEN_READINGS = 8
PREACTIVE_STATUSES = frozenset({"queued", "waiting", "pending", "requested"})
FAILED_NOTARY_STATUSES = frozenset({"failed", "invalid", "error", "rejected", "cancelled"})


def _json(text: str, label: str) -> dict:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise PublishError(f"{label} is not valid JSON: {error}") from error
    if not isinstance(value, dict):
        raise PublishError(f"{label} is not a JSON object")
    return value


def _json_bytes(body: bytes, label: str) -> dict:
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PublishError(f"{label} is not UTF-8") from error
    return _json(text, label)


def _release(tag: str) -> dict:
    endpoint = f"repos/{repo()}/releases/tags/{urllib.parse.quote(tag, safe='')}"
    try:
        answer = gh(endpoint, "--method", "GET")
    except subprocess.CalledProcessError as error:
        if is_not_found(error):
            raise PublishError(f"Release {tag} does not exist") from error
        raise
    return _json(answer, f"Release {tag}")


def _assets(release: dict, label: str) -> dict[str, dict]:
    rows = release.get("assets")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PublishError(f"{label} has an unreadable asset list")
    names = [str(row.get("name") or "") for row in rows]
    if not all(names) or len(set(names)) != len(names):
        raise PublishError(f"{label} has empty or duplicate asset names")
    return {str(row["name"]): row for row in rows}


def _download(asset: dict) -> bytes:
    asset_id = asset.get("id")
    if type(asset_id) is not int or asset_id < 1:
        raise PublishError(f"asset {asset.get('name')!r} has an invalid id")
    return gh_bytes(
        f"repos/{repo()}/releases/assets/{asset_id}",
        "--method",
        "GET",
        "-H",
        "Accept: application/octet-stream",
    )


def _asset_bytes(asset: dict, label: str) -> bytes:
    body = _download(asset)
    if asset.get("size") != len(body):
        raise PublishError(f"{label} size differs from its bytes")
    actual = hashlib.sha256(body).hexdigest()
    if asset.get("digest") is not None and asset.get("digest") != f"sha256:{actual}":
        raise PublishError(f"{label} API digest differs from its bytes")
    return body


def _checksums(body: bytes, expected_names: set[str], label: str) -> dict[str, str]:
    try:
        lines = body.decode("ascii").splitlines()
    except UnicodeDecodeError as error:
        raise PublishError(f"{label} is not ASCII") from error
    entries: dict[str, str] = {}
    for line in lines:
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9_.+-]+)", line)
        if match is None:
            raise PublishError(f"{label} has a malformed line: {line[:80]!r}")
        if match.group(2) in entries:
            raise PublishError(f"{label} contains a duplicate name")
        entries[match.group(2)] = match.group(1)
    if set(entries) != expected_names:
        raise PublishError(f"{label} does not name exactly {sorted(expected_names)}")
    return entries


def _require_release_flags(release: dict, tag: str, *, prerelease: bool) -> None:
    if release.get("draft") is not False or release.get("prerelease") is not prerelease:
        raise PublishError(f"Release {tag} does not have the required draft/prerelease flags")


def _require_macos_signing(mode: str) -> None:
    if mode not in MACOS_SIGNING_MODES:
        raise PublishError("macOS signing must be formal or candidate")


def _require_target_release(release: dict, tag: str, macos_signing: str) -> None:
    _require_release_flags(release, tag, prerelease=False)
    if macos_signing == "candidate":
        body = release.get("body")
        if not isinstance(body, str) or f"- {MACOS_NOTARIZATION_NOTICE}" not in body.splitlines():
            raise PublishError(f"Release {tag} must say: {MACOS_NOTARIZATION_NOTICE}")


def admit(tracks: Tracks, tag: str, *, dry_run: bool, macos_signing: str = "formal") -> int:
    """Validate version, tag, dev, Release, wheel, and public visibility evidence."""

    _require_macos_signing(macos_signing)
    if not VERSION_TAG.fullmatch(tag):
        raise PublishError("tag must be v followed by numeric dot-separated components")
    version = tag[1:]
    _raw, source_sha = tracks.tag(tag)
    if not SHA.fullmatch(source_sha):
        raise PublishError(f"{tag} does not resolve to a full commit")
    _raw, stable_sha = tracks.tag("stable")
    if stable_sha != source_sha:
        raise PublishError(f"stable resolves to {stable_sha or '<absent>'}, not {source_sha}")
    if tracks.git("show", f"{source_sha}:VERSION") != version:
        raise PublishError(f"VERSION at {source_sha} does not equal {version}")
    require_dev_history(tracks, source_sha)

    _require_target_release(_release(tag), tag, macos_signing)
    stable = _release("stable")
    stable_assets = _assets(stable, "stable Release")
    wheel_names = [name for name in stable_assets if name != "SHA256SUMS"]
    try:
        expected = set(asset_plan(wheel_names, version))
    except WheelSetError as error:
        raise PublishError(f"stable Release does not carry the {version} wheel set: {error}") from error
    if set(stable_assets) != expected:
        raise PublishError(f"stable Release assets differ from the five {version} wheels and SHA256SUMS")
    try:
        release_manifest = _asset_bytes(stable_assets["SHA256SUMS"], "stable SHA256SUMS")
        visible_manifest = public_wheel_manifest("stable", public_base=PUBLIC_BASE, fetch=public_manifest)
    except (OSError, urllib.error.URLError) as error:
        raise PublishError(f"could not read stable wheel visibility evidence: {error}") from error
    if visible_manifest != release_manifest:
        raise PublishError("public stable SHA256SUMS differs from the stable Release asset")
    entries = _checksums(release_manifest, expected - {"SHA256SUMS"}, "stable SHA256SUMS")
    for name, recorded in entries.items():
        body = _asset_bytes(stable_assets[name], f"stable wheel {name}")
        if hashlib.sha256(body).hexdigest() != recorded:
            raise PublishError(f"stable wheel {name} bytes differ from SHA256SUMS")

    summary = (
        f"Desktop release admission for `{tag}` at `{source_sha}`:\n\n"
        "- Version and stable tags agree; the commit is on dev.\n"
        "- The formal version Release exists and is not a draft or prerelease.\n"
        "- The exact five-wheel stable set is hashed against its five-entry SHA256SUMS; the same manifest is public.\n"
        + ("- Dry run passed; no dispatch was requested.\n" if dry_run else "- Admission passed.\n")
    )
    print(summary)
    report(summary, output=f"source_sha={source_sha}\nshort_sha={source_sha[:7]}\nversion={version}\n")
    return 0


def dispatch(source_sha: str, *, dry_run: bool, macos_signing: str = "formal") -> int | None:
    """Start stable desktop packaging; return its server-assigned run id."""

    _require_macos_signing(macos_signing)
    if not SHA.fullmatch(source_sha):
        raise PublishError("dispatch takes a full source commit")
    shape = f"stable/{macos_signing}/{PACKAGING_PLATFORMS}"
    if dry_run:
        print(f"dry run: would dispatch {WORKFLOW} {shape} for {source_sha}; no dispatch")
        return None
    fields = [
        "-f", "ref=dev",
        "-F", "return_run_details=true",
        "-f", "inputs[track]=stable",
        "-f", f"inputs[signing]={macos_signing}",
        "-f", f"inputs[platforms]={PACKAGING_PLATFORMS}",
        "-f", f"inputs[sha]={source_sha}",
    ]
    endpoint = f"repos/{repo()}/actions/workflows/{WORKFLOW}/dispatches"
    answer = gh("--method", "POST", "-H", "X-GitHub-Api-Version: 2022-11-28", endpoint, *fields)
    payload = _json(answer, "packaging dispatch response")
    run_id = payload.get("workflow_run_id")
    if type(run_id) is not int or run_id < 1:
        raise PublishError(f"packaging dispatch returned an invalid run id: {run_id!r}")
    print(f"dispatched {WORKFLOW} {shape} for {source_sha} as run {run_id}")
    report(f"Packaging run `{run_id}` dispatched for `{source_sha}`.\n", output=f"run_id={run_id}\n")
    return run_id


def wait_for(run_id: int) -> dict:
    """Wait without spending the active poll budget on queued or waiting runs."""

    seen = False
    unseen = 0
    active = 0
    while True:
        try:
            run = read_run(run_id)
        except subprocess.CalledProcessError as error:
            if seen or not is_not_found(error):
                raise
            unseen += 1
            if unseen >= MAX_UNSEEN_READINGS:
                raise PublishError(f"run {run_id} was not visible after {unseen} readings") from error
            sleep(POLL_SECONDS)
            continue
        except json.JSONDecodeError as error:
            raise PublishError(f"run {run_id} returned invalid JSON") from error
        if not isinstance(run, dict):
            raise PublishError(f"run {run_id} returned a non-object record")
        seen = True
        if run.get("id") != run_id:
            raise PublishError(f"run {run_id} returned id {run.get('id')!r}")
        status = run.get("status")
        if status == "completed":
            return run
        if status not in PREACTIVE_STATUSES:
            active += 1
            if active >= ACTIVE_MAX_POLLS:
                raise PublishError(
                    f"run {run_id} stayed active for {ACTIVE_MAX_POLLS} polls; "
                    f"resume with clients_run_id={run_id}"
                )
        sleep(POLL_SECONDS)


def verified(run: dict, run_id: int, source_sha: str, macos_signing: str) -> dict:
    """Require the exact successful stable desktop packaging run."""

    expected = {
        "path": f".github/workflows/{WORKFLOW}",
        "event": "workflow_dispatch",
        "head_branch": "dev",
        "status": "completed",
        "conclusion": "success",
        "display_title": f"package-clients stable {source_sha} platforms={PACKAGING_PLATFORMS} signing={macos_signing}",
    }
    wrong = sorted(key for key, value in expected.items() if run.get(key) != value)
    if wrong:
        raise PublishError(f"run {run_id} has incorrect packaging provenance: {wrong} differ")
    if (run.get("head_repository") or {}).get("full_name") != repo():
        raise PublishError(f"run {run_id} belongs to another repository")
    if type(run.get("run_attempt")) is not int or run["run_attempt"] < 1:
        raise PublishError(f"run {run_id} has an invalid run_attempt")
    return run


def _signing_records(combined: dict, macos_signing: str) -> dict:
    signing = combined.get("signing")
    if not isinstance(signing, dict) or signing.get("mode") != macos_signing or signing.get("distributable") is not False:
        raise PublishError(f"combined manifest does not match the selected {macos_signing} signing mode")
    formal_platforms, candidate_platforms = (
        (["macos"], UNSIGNED_PLATFORMS) if macos_signing == "formal" else ([], list(DESKTOP))
    )
    if signing.get("formalPlatforms") != formal_platforms or signing.get("candidatePlatforms") != candidate_platforms:
        raise PublishError("combined manifest has unexpected signing platforms")
    records = signing.get("byPlatform")
    if not isinstance(records, dict) or set(records) != set(DESKTOP):
        raise PublishError("combined manifest has unexpected platform signing records")
    for key in UNSIGNED_PLATFORMS:
        unsigned = records[key]
        if (not isinstance(unsigned, dict) or unsigned.get("mode") != "candidate" or unsigned.get("method") != "none"
                or unsigned.get("distributable") is not False):
            raise PublishError(f"{key} does not have the required unsigned signing record")
    record = records["macos"]
    if macos_signing == "candidate":
        if record != {"mode": "candidate", "method": "ad-hoc", "distributable": False} or record["distributable"] is not False:
            raise PublishError("candidate macOS signing record is not ad-hoc")
        return records
    if not isinstance(record, dict) or record.get("mode") != "formal" or record.get("distributable") != "yes":
        raise PublishError("combined manifest has no formal macOS signing record")
    if record.get("method") != "developer-id" or record.get("teamId") != EXPECTED_TEAM_ID:
        raise PublishError("macOS signing method or Team ID is incorrect")
    if record.get("notarized") is not True or record.get("stapled") is not True:
        raise PublishError("macOS artifact is not recorded as notarized and stapled")
    submissions = record.get("notarySubmissions")
    if not isinstance(submissions, list) or any(not isinstance(item, dict) for item in submissions):
        raise PublishError("macOS notary submissions are unreadable")
    for item in submissions:
        if str(item.get("status") or "").casefold() in FAILED_NOTARY_STATUSES:
            raise PublishError(f"macOS notary submission {item.get('label')!r} failed")
    accepted = {item.get("label") for item in submissions if item.get("status") == "Accepted"}
    if not {"app", "dmg"} <= accepted:
        raise PublishError("macOS notary evidence lacks Accepted app and dmg submissions")
    return records


def _require_run_bundle(run: dict, run_id: int, source_sha: str, bodies: dict[str, bytes]) -> None:
    name = f"mobe-clients-stable-{source_sha[:7]}-{run['run_attempt']}"
    endpoint = f"repos/{repo()}/actions/runs/{run_id}/artifacts"
    answer = _json(gh(endpoint, "--method", "GET", "-f", f"name={name}"), f"artifact listing for run {run_id}")
    rows = answer.get("artifacts")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PublishError(f"artifact listing for run {run_id} is unreadable")
    matches = [row for row in rows if row.get("name") == name]
    if len(matches) != 1:
        raise PublishError(f"expected one run artifact named {name}, found {len(matches)}")
    artifact = matches[0]
    if artifact.get("expired") is not False or (artifact.get("workflow_run") or {}).get("id") != run_id:
        raise PublishError(f"run artifact {name} is expired or belongs to another run")
    artifact_id = artifact.get("id")
    if type(artifact_id) is not int or artifact_id < 1:
        raise PublishError(f"run artifact {name} has an invalid id")
    archive = gh_bytes(f"repos/{repo()}/actions/artifacts/{artifact_id}/zip")
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = [info for info in bundle.infolist() if not info.is_dir()]
            names = [info.filename for info in members]
            if len(names) != len(set(names)) or set(names) != set(bodies):
                raise PublishError(f"run artifact {name} does not contain the exact desktop release asset set")
            for info in members:
                if info.file_size != len(bodies[info.filename]) or bundle.read(info) != bodies[info.filename]:
                    raise PublishError(f"run artifact {name} bytes differ from prerelease asset {info.filename}")
    except PublishError:
        raise
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
        raise PublishError(f"run artifact {name} is not a readable ZIP") from error


def _require_identity(record: dict, expected: dict, label: str) -> None:
    for key, value in expected.items():
        if record.get(key) != value:
            raise PublishError(f"{label} {key} does not match the expected packaging record")


def _require_file_records(records: object, expected: list[dict], label: str) -> None:
    if (not isinstance(records, list) or records != expected
            or any(type(record["bytes"]) is not int for record in records)):
        raise PublishError(f"{label} file records do not match the verified installers")


def _desktop_layout(version: str, macos_signing: str) -> tuple[dict[str, str], dict[str, tuple[str, str, str]]]:
    manifests = {key: f"manifest-{key}-{arch}.json" for key, (arch, _kinds) in DESKTOP.items()}
    candidate_suffixes = {"macos": "aarch64.dmg", "windows": "x64-setup.exe"}
    installers = {}
    for key, (arch, kinds) in DESKTOP.items():
        for kind, formal_suffix in kinds.items():
            suffix = candidate_suffixes.get(key, formal_suffix) if macos_signing == "candidate" else formal_suffix
            installers[f"mobe_{version}_{suffix}"] = (key, arch, kind)
    return manifests, installers


def _read_desktop_assets(release: dict, tag: str, version: str, macos_signing: str, *, exact: bool) -> dict[str, bytes]:
    assets = _assets(release, tag)
    manifests, installers = _desktop_layout(version, macos_signing)
    expected = {"SHA256SUMS", "clients-manifest.json", *manifests.values(), *installers}
    if exact and set(assets) != expected:
        raise PublishError(f"Release {tag} must contain exactly {sorted(expected)}")
    if not expected <= assets.keys():
        raise PublishError(f"Release {tag} is missing desktop assets: {sorted(expected - assets.keys())}")
    return {name: _asset_bytes(assets[name], f"source asset {name}") for name in sorted(expected)}


def _validate_desktop_assets(bodies: dict[str, bytes], source_sha: str, version: str, macos_signing: str) -> dict:
    manifests, installers = _desktop_layout(version, macos_signing)
    entries = _checksums(bodies["SHA256SUMS"], set(bodies) - {"SHA256SUMS"}, "source SHA256SUMS")
    for name, recorded in entries.items():
        if hashlib.sha256(bodies[name]).hexdigest() != recorded:
            raise PublishError(f"source SHA256SUMS digest differs for {name}")

    identity = {"sourceCommit": source_sha, "track": "stable", "version": version}
    combined = _json_bytes(bodies["clients-manifest.json"], "clients-manifest.json")
    _require_identity(combined, identity, "combined manifest")
    if combined.get("builtPlatforms") != list(DESKTOP) or combined.get("requestedPlatforms") != list(DESKTOP):
        raise PublishError("combined manifest does not describe the three requested desktop platforms")
    wheels = combined.get("wheels")
    expected_wheels = ["linux-amd64", "windows-amd64"]
    if macos_signing == "candidate":
        expected_wheels.insert(0, "darwin-arm64")
    if (not isinstance(wheels, list) or not all(isinstance(wheel, dict) for wheel in wheels)
            or sorted(str(wheel.get("slug")) for wheel in wheels) != expected_wheels):
        raise PublishError(f"combined manifest does not describe the expected build wheels: {expected_wheels}")
    for wheel in wheels:
        _require_identity(wheel, identity, "build wheel record")

    signing = _signing_records(combined, macos_signing)
    platform_files: dict[str, list[dict]] = {key: [] for key in DESKTOP}
    combined_files = []
    for name, (key, arch, kind) in installers.items():
        record = {"filename": name, "kind": kind, "bytes": len(bodies[name]), "sha256": entries[name]}
        platform_files[key].append(record)
        combined_files.append({**record, "platform": key, "arch": arch, "signing": signing[key]})
    _require_file_records(combined.get("files"), combined_files, "combined manifest")
    for key, name in manifests.items():
        platform = _json_bytes(bodies[name], name)
        _require_identity(platform, {**identity, "platform": key, "arch": DESKTOP[key][0], "signing": signing[key]}, name)
        _require_file_records(platform.get("artifacts"), platform_files[key], name)

    return combined


def _verified_bundle(run: dict, run_id: int, source_sha: str, version: str, macos_signing: str) -> dict[str, bytes]:
    source_tag = f"clients-stable-{source_sha[:7]}" + ("-candidate" if macos_signing == "candidate" else "")
    source = _release(source_tag)
    _require_release_flags(source, source_tag, prerelease=True)
    if source.get("target_commitish") != source_sha:
        raise PublishError(f"Release {source_tag} targets {source.get('target_commitish')!r}, not {source_sha}")
    bodies = _read_desktop_assets(source, source_tag, version, macos_signing, exact=True)
    _validate_desktop_assets(bodies, source_sha, version, macos_signing)
    _require_run_bundle(run, run_id, source_sha, bodies)
    return bodies


def upload_missing(tag: str, bodies: dict[str, bytes], macos_signing: str) -> int:
    """Attach only absent assets, then verify every target asset from readback."""

    target = _release(tag)
    _require_target_release(target, tag, macos_signing)
    existing = _assets(target, f"Release {tag}")
    missing: dict[str, bytes] = {}
    for name, body in sorted(bodies.items()):
        if name in existing:
            if _download(existing[name]) != body:
                raise PublishError(f"target Release already contains different bytes for {name}")
        else:
            missing[name] = body
    if missing:
        release_id = target.get("id")
        expected_prefix = f"https://uploads.github.com/repos/{repo()}/releases/{release_id}/assets"
        upload_url = str(target.get("upload_url") or "").split("{", 1)[0].rstrip("/")
        if type(release_id) is not int or release_id < 1 or upload_url != expected_prefix:
            raise PublishError("target Release has an invalid upload URL")
        with tempfile.TemporaryDirectory(prefix="desktop-release-") as folder:
            for name, body in sorted(missing.items()):
                _upload_one(folder, upload_url, name, body)

    readback = _assets(_release(tag), f"Release {tag} readback")
    for name, body in sorted(bodies.items()):
        asset = readback.get(name)
        if asset is None or asset.get("size") != len(body):
            raise PublishError(f"target readback has the wrong name or size for {name}")
        expected_digest = hashlib.sha256(body).hexdigest()
        if asset.get("digest") is not None and asset.get("digest") != f"sha256:{expected_digest}":
            raise PublishError(f"target readback has the wrong digest for {name}")
        if _download(asset) != body:
            raise PublishError(f"target readback bytes differ for {name}")
    return len(missing)


def _upload_one(folder: str, upload_url: str, name: str, body: bytes) -> None:
    path = Path(folder) / name
    path.write_bytes(body)
    endpoint = f"{upload_url}?name={urllib.parse.quote(name, safe='')}"
    answer = gh(
        endpoint,
        "--method",
        "POST",
        "-H",
        "Accept: application/vnd.github+json",
        "-H",
        "Content-Type: application/octet-stream",
        "--input",
        str(path),
    )
    uploaded = _json(answer, f"upload response for {name}")
    if uploaded.get("name") != name:
        raise PublishError(f"upload response did not preserve asset name {name}")


def publish(tag: str, source_sha: str, run_id: int, *, macos_signing: str = "formal") -> int:
    """Verify one packaging run and attach its immutable assets to ``tag``."""

    _require_macos_signing(macos_signing)
    if not VERSION_TAG.fullmatch(tag) or not SHA.fullmatch(source_sha) or type(run_id) is not int or run_id < 1:
        raise PublishError("publish requires a version tag, full source commit, and positive run id")
    run = verified(wait_for(run_id), run_id, source_sha, macos_signing)
    bodies = _verified_bundle(run, run_id, source_sha, tag[1:], macos_signing)
    attached = upload_missing(tag, bodies, macos_signing)
    summary = (
        f"Desktop release `{tag}` verified against packaging run={run_id}:\n\n"
        f"- Source: `{source_sha}`\n"
        f"- Run attempt {run['run_attempt']}: all {len(bodies)} prerelease assets matched the bundle byte-for-byte.\n"
        f"- Attached: {attached}; already identical: {len(bodies) - attached}\n"
        f"- Final target readback matched all {len(bodies)} names, sizes, digests, and bytes.\n"
    )
    if macos_signing == "candidate":
        summary += f"- {MACOS_NOTARIZATION_NOTICE}\n"
    print(summary)
    report(summary, output=f"attached={attached}\nrun_id={run_id}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    admission = commands.add_parser("admit")
    admission.add_argument("tag")
    admission.add_argument("--dry-run", action="store_true")
    start = commands.add_parser("dispatch")
    start.add_argument("source_sha")
    start.add_argument("--dry-run", action="store_true")
    attach = commands.add_parser("publish")
    attach.add_argument("tag")
    attach.add_argument("source_sha")
    attach.add_argument("run_id", type=int)
    for command in (admission, start, attach):
        command.add_argument("--macos-signing", choices=MACOS_SIGNING_MODES, default="formal")
    args = parser.parse_args(argv)
    try:
        if args.command == "admit":
            return admit(Tracks(), args.tag, dry_run=args.dry_run, macos_signing=args.macos_signing)
        if args.command == "dispatch":
            dispatch(args.source_sha, dry_run=args.dry_run, macos_signing=args.macos_signing)
            return 0
        return publish(args.tag, args.source_sha, args.run_id, macos_signing=args.macos_signing)
    except (PublishError, TrackError) as error:
        print(f"desktop-release: {error}", file=sys.stderr)
        return 1
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, urllib.error.URLError) as error:
        print(f"desktop-release: evidence I/O failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
