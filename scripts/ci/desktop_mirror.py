"""Mirror a published stable desktop release and promote its homepage manifests."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote

from desktop_release import (
    CLIENT_SUMS,
    MACOS_SIGNING_MODES,
    VERSION_TAG,
    _json_bytes,
    _read_desktop_assets,
    _release,
    _require_generation,
    _require_public_wheel_manifest,
    _require_stable_wheels,
    _require_target_release,
    _validate_desktop_assets,
)
from internal_publish import SHA, PublishError, gh, is_not_found, report, repo
import r2_upload
from r2_upload import PUBLIC_BASE, Object, R2, publish_objects
from release_tracks import Tracks

STABLE_KEY = "release/stable.json"
STABLE_LIMIT = 4 * 1024 * 1024
HISTORY_KEY = "release/changelog.json"
VERSION_HEADING = re.compile(r"##[ \t]+(?:\[(\d+(?:\.\d+)+)\]|(\d+(?:\.\d+)+))(?=[ \t\r\n]|$)")
H2_OR_FENCE = re.compile(r"^ {0,3}(?:(`{3,}|~{3,})([^\r\n]*)|##(?:[ \t]|\r?$))", re.MULTILINE)
CONTENT_TYPES = {
    ".json": "application/json; charset=utf-8",
    ".dmg": "application/x-apple-diskimage",
    ".exe": "application/vnd.microsoft.portable-executable",
    ".AppImage": "application/octet-stream",
    ".deb": "application/vnd.debian.binary-package",
}


def _released_tags() -> set[str]:
    """Select version Releases using the title convention of release-tag.yml."""
    rows = gh(
        f"repos/{repo()}/releases?per_page=100", "--paginate", "--jq",
        ".[] | {tag_name, name, draft, prerelease, published_at, empty: (.assets == [])}",
    )
    tags = set()
    for line in rows.splitlines():
        row = json.loads(line)
        tag = row["tag_name"]
        if tag == "v0.5.4" and row.get("empty") is True:
            continue
        if (VERSION_TAG.fullmatch(tag) and row["name"] == tag and row["draft"] is False
                and row["prerelease"] is False and row["published_at"]):
            tags.add(tag)
    return tags


def _read_changelog(tracks: Tracks, sha: str) -> str:
    return subprocess.check_output(
        ["git", "show", f"{sha}:CHANGELOG.md"], cwd=tracks.cwd, timeout=30,
    ).decode("utf-8")


def _changelogs(markdown: str, stable_tags: set[str], tag: str) -> list[dict]:
    if tag not in stable_tags:
        raise PublishError(f"published stable version {tag} not listed by GitHub")
    sections: dict[str, str] = {}
    headings = []
    fence = ""
    for marker in H2_OR_FENCE.finditer(markdown):
        run, suffix = marker.groups()
        if run:
            if not fence and (run[0] == "~" or "`" not in suffix):
                fence = run
            elif fence and run.startswith(fence) and not suffix.strip():
                fence = ""
        elif not fence:
            headings.append(marker.start())
    for start, stop in zip(headings, headings[1:] + [len(markdown)]):
        section = markdown[start:stop]
        match = VERSION_HEADING.match(section.lstrip(" "))
        if match is not None:
            version = match[1] or match[2]
            if f"v{version}" in stable_tags:
                if version in sections:
                    raise PublishError(f"duplicate changelog section for {version}")
                sections[version] = section
    missing = sorted(item[1:] for item in stable_tags if item[1:] not in sections)
    if missing:
        raise PublishError(f"missing changelog section for {', '.join(missing)}")
    versions = sorted(sections, key=lambda version: tuple(map(int, version.split("."))), reverse=True)
    if versions[0] != tag[1:]:
        raise PublishError("stable is not the newest published version in the changelog")
    return [{"version": version, "tag": f"v{version}", "changelog": sections[version]} for version in versions]


def _published_at(release: dict) -> str:
    stamp = release.get("published_at")
    try:
        if isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp):
            datetime.fromisoformat(stamp)
            return stamp
    except ValueError:
        pass
    raise PublishError("version Release has no valid UTC publication timestamp")


def _desktop_rows(prefix: str, combined: dict) -> list[dict]:
    return [{
        "os": item["platform"],
        "arch": "x64" if item["arch"] == "x86_64" else item["arch"],
        "kind": "exe" if item["kind"] == "nsis-installer" else item["kind"],
        "signed": item["platform"] == "macos" and item["signing"]["mode"] == "formal",
        "name": item["filename"],
        "bytes": item["bytes"],
        "sha256": item["sha256"],
        "url": f"{PUBLIC_BASE}/{prefix}{quote(item['filename'], safe='')}",
    } for item in combined["files"]]


def _json_object(key: str, data: dict) -> Object:
    return Object(key, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), "application/json; charset=utf-8")


def _latest_tag() -> str:
    try:
        return gh(f"repos/{repo()}/releases/latest", "--method", "GET", "--jq", ".tag_name")
    except subprocess.CalledProcessError as error:
        if is_not_found(error):
            return ""
        raise


def _set_latest(tag: str) -> None:
    subprocess.run(["gh", "release", "edit", tag, "--repo", repo(), "--latest"], check=True, timeout=120)


def _version_key(tag: str) -> tuple[int, ...]:
    if not VERSION_TAG.fullmatch(tag):
        raise PublishError(f"expected a numeric version tag, got {tag!r}")
    return tuple(map(int, tag[1:].split(".")))


def _require_latest_not_ahead(tag: str) -> str:
    latest = _latest_tag()
    if latest not in {"", "stable"} and _version_key(latest) > _version_key(tag):
        raise PublishError(f"Latest already points to the newer release {latest}")
    return latest


def _stable_pointer_matches(bucket: R2, obj: Object, tag: str) -> bool:
    if len(obj.body) > STABLE_LIMIT:
        raise PublishError("stable homepage pointer exceeds the read-back limit")
    if obj.key not in bucket.snapshot(obj.key):
        return False
    body = bucket.read_manifest(obj.key, limit=STABLE_LIMIT)
    r2_upload.transfer(r2_upload.public_request(f"{PUBLIC_BASE}/{obj.key}"), expected=body)
    current = _json_bytes(body, obj.key)
    current_tag = current.get("tag")
    if not isinstance(current_tag, str) or current.get("version") != current_tag[1:]:
        raise PublishError("stable homepage pointer has an invalid version")
    if _version_key(current_tag) > _version_key(tag):
        raise PublishError(f"stable homepage pointer already points to newer release {current_tag}")
    if current_tag == tag and body != obj.body:
        raise PublishError(f"stable homepage pointer contains different bytes for {tag}")
    return body == obj.body


def _mirror_objects(prefix: str, bodies: dict[str, bytes]) -> list[Object]:
    return [
        Object(f"{prefix}{name}", bodies[name], CONTENT_TYPES[os.path.splitext(name)[1]])
        for name in sorted(bodies.keys() - {CLIENT_SUMS})
    ] + [Object(f"{prefix}SHA256SUMS", bodies[CLIENT_SUMS], "text/plain; charset=utf-8")]


def _preflight_mirror(bucket: R2, prefix: str, objects: list[Object]) -> None:
    existing = bucket.snapshot(prefix)
    for obj in objects:
        if obj.key in existing:
            r2_upload.verify_public(obj, PUBLIC_BASE)


def publish(tracks: Tracks, bucket: R2, tag: str, sha: str, macos_signing: str) -> None:
    """Verify both release domains, mirror the clients and promote the version."""
    if not VERSION_TAG.fullmatch(tag) or not SHA.fullmatch(sha) or macos_signing not in MACOS_SIGNING_MODES:
        raise PublishError("mirror requires a numeric version tag, full source commit and known signing mode")
    _require_generation(tracks, tag, sha)

    version = tag[1:]
    release = _release(tag)
    _require_target_release(release, tag, macos_signing)
    timestamp = _published_at(release)
    bodies = _read_desktop_assets(release, tag, version, macos_signing)
    combined = _validate_desktop_assets(bodies, sha, version, macos_signing)
    if tracks.git("show", f"{sha}:VERSION") != version:
        raise PublishError(f"VERSION at {sha} does not equal {version}")
    history = _changelogs(_read_changelog(tracks, sha), _released_tags(), tag)
    prefix = f"desktop/{tag}/"
    install_prefix = f"desktop/stable/{version}/"
    mirrors = {path: _mirror_objects(path, bodies) for path in (prefix, install_prefix)}
    history_obj = _json_object(HISTORY_KEY, {"schema": "mobe-changelog@1", "track": "stable", "releases": history})
    stable_obj = _json_object(STABLE_KEY, {
        "schema": "mobe-release@1",
        "track": "stable",
        "version": version,
        "tag": tag,
        "commit": sha,
        "released_at": timestamp,
        "install": {"sh": f"{PUBLIC_BASE}/install.sh", "ps1": f"{PUBLIC_BASE}/install.ps1"},
        "desktop": _desktop_rows(prefix, combined),
        "release_notes": f"https://github.com/{repo()}/releases/tag/{tag}",
        "changelog": history[0]["changelog"],
    })
    _require_latest_not_ahead(tag)
    _stable_pointer_matches(bucket, stable_obj, tag)
    wheel_manifest = _require_stable_wheels(release, tag, verify_mirror=True)

    def require_wheel_origin() -> None:
        if bucket.read_manifest("wheel/stable/SHA256SUMS") != wheel_manifest:
            raise PublishError("stable wheels differ from the R2 origin")

    require_wheel_origin()
    for path, objects in mirrors.items():
        _preflight_mirror(bucket, path, objects)

    def require_current(_obj: Object) -> None:
        _require_generation(tracks, tag, sha)

    def require_current_public(obj: Object) -> None:
        _require_public_wheel_manifest(wheel_manifest)
        require_wheel_origin()
        _require_latest_not_ahead(tag)
        _stable_pointer_matches(bucket, stable_obj, tag)
        require_current(obj)

    for path, objects in mirrors.items():
        immutable = frozenset(obj.key for obj in objects)
        publish_objects(bucket, objects, immutable.__contains__, snapshot_prefix=path,
                        immutable_keys=immutable, verify_each=True, before_put=require_current)

    publish_objects(bucket, [history_obj], {HISTORY_KEY}.__contains__, snapshot_prefix=HISTORY_KEY,
                    verify_each=True, before_put=require_current_public)
    already_current = _stable_pointer_matches(bucket, stable_obj, tag)
    immutable_pointer = frozenset({STABLE_KEY}) if already_current else frozenset()
    publish_objects(bucket, [stable_obj], {STABLE_KEY}.__contains__, snapshot_prefix=STABLE_KEY,
                    immutable_keys=immutable_pointer, verify_each=True, before_put=require_current_public)
    _require_public_wheel_manifest(wheel_manifest)
    require_wheel_origin()
    if not _stable_pointer_matches(bucket, stable_obj, tag):
        raise PublishError(f"stable homepage pointer no longer matches {tag}")
    latest = _require_latest_not_ahead(tag)
    _require_generation(tracks, tag, sha)
    if latest != tag:
        _set_latest(tag)
        if _latest_tag() != tag:
            raise PublishError(f"Latest did not read back as {tag}")
    report(f"Verified both desktop mirrors, the homepage manifests and Latest for `{tag}`.\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("source_sha")
    parser.add_argument("--macos-signing", choices=MACOS_SIGNING_MODES, required=True)
    parser.add_argument("--check-history", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check_history:
            if not VERSION_TAG.fullmatch(args.tag) or not SHA.fullmatch(args.source_sha):
                raise PublishError("history requires a numeric version tag and full source commit")
            _changelogs(_read_changelog(Tracks(), args.source_sha), _released_tags(), args.tag)
            return 0
        publish(Tracks(), R2(dict(os.environ)), args.tag, args.source_sha, args.macos_signing)
    except (subprocess.SubprocessError, UnicodeError, OSError, RuntimeError) as error:
        print(f"desktop-mirror: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
