"""Mirror a published stable desktop release and promote its homepage manifests."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import re
import subprocess
import sys

from desktop_release import (
    MACOS_SIGNING_MODES,
    VERSION_TAG,
    _read_desktop_assets,
    _release,
    _require_target_release,
    _validate_desktop_assets,
)
from internal_publish import SHA, PublishError, gh, report, repo
from r2_upload import PUBLIC_BASE, Object, R2, publish_objects
from release_tracks import Tracks

STABLE_KEY = "release/stable.json"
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
        ".[] | {tag_name, name, draft, prerelease, published_at}",
    )
    tags = set()
    for line in rows.splitlines():
        row = json.loads(line)
        tag = row["tag_name"]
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
        "url": f"{PUBLIC_BASE}/{prefix}{item['filename']}",
    } for item in combined["files"]]


def _json_object(key: str, data: dict) -> Object:
    return Object(key, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), "application/json; charset=utf-8")


def publish(tracks: Tracks, bucket: R2, tag: str, sha: str, macos_signing: str) -> None:
    """Revalidate the attached bundle before writing any publicly served object."""
    if not VERSION_TAG.fullmatch(tag) or not SHA.fullmatch(sha) or macos_signing not in MACOS_SIGNING_MODES:
        raise PublishError("mirror requires a numeric version tag, full source commit and known signing mode")
    if tracks.tag(tag)[1] != sha:
        raise PublishError(f"{tag} no longer points to the admitted source commit")

    def require_stable(_obj: Object | None = None) -> None:
        if tracks.tag("stable")[1] != sha:
            raise PublishError("stable no longer points to the admitted source commit")

    require_stable()
    version = tag[1:]
    release = _release(tag)
    _require_target_release(release, tag, macos_signing)
    timestamp = _published_at(release)
    bodies = _read_desktop_assets(release, tag, version, macos_signing, exact=False)
    combined = _validate_desktop_assets(bodies, sha, version, macos_signing)
    if any(not body for body in bodies.values()):
        raise PublishError("version Release has an empty desktop asset")
    history = _changelogs(_read_changelog(tracks, sha), _released_tags(), tag)
    prefix = f"desktop/{tag}/"
    objects = [Object(
        f"{prefix}{name}", body, CONTENT_TYPES.get(os.path.splitext(name)[1], "text/plain; charset=utf-8"),
    ) for name, body in bodies.items()]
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
    immutable = frozenset(obj.key for obj in objects)
    publish_objects(bucket, objects, immutable.__contains__, snapshot_prefix=prefix,
                    immutable_keys=immutable, verify_each=True, before_put=require_stable)
    publish_objects(bucket, [history_obj, stable_obj], {HISTORY_KEY, STABLE_KEY}.__contains__,
                    snapshot_prefix="release/", verify_each=True, before_put=require_stable)
    report(f"Mirrored and anonymously verified all {len(objects)} desktop assets for `{tag}` and both homepage manifests.\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("source_sha")
    parser.add_argument("--macos-signing", choices=MACOS_SIGNING_MODES, required=True)
    args = parser.parse_args(argv)
    try:
        publish(Tracks(), R2(dict(os.environ)), args.tag, args.source_sha, args.macos_signing)
    except (subprocess.SubprocessError, UnicodeError, OSError, RuntimeError) as error:
        print(f"desktop-mirror: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
