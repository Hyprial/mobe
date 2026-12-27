"""Exercise the public mirror against the existing desktop release fixtures."""
from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
import pytest

from tests.tooling.release.desktop.test_desktop_release import BUNDLE_SUMS, SHA, TAG, VERSION, hub as hub

ROOT = Path(__file__).resolve().parents[4]
PREFIX = f"desktop/{TAG}/"
INSTALL_PREFIX = f"desktop/stable/{VERSION}/"
CHANGELOG = (
    "# Changelog\r\n\r\n## [Unreleased]\r\n\r\n- Private draft\r\n\r\n"
    f"## [{VERSION}] - 2026-12-15\r\n\r\n### Fixed\r\n\r\n- Current release  \r\n\r\n"
    "```markdown\r\n## Example heading within a fence\r\n```\r\n\r\n"
    "## [0.5.5.7] - 2026-12-10\r\n\r\n- Released version\r\n\r\n"
    "## [0.5.5.6] - 2026-12-10\r\n\r\n- Internal version\r\n"
)


class Bucket:
    def __init__(self):
        self.events = []
        self.objects = {}
        self.fail_key = None
        self.after_read = lambda _key: None

    def read_manifest(self, key, *, limit=65536):
        assert len(self.objects[key]) <= limit
        return self.objects[key]

    def snapshot(self, prefix):
        return {key: ("etag", len(body)) for key, body in self.objects.items() if key.startswith(prefix)}

    def put(self, obj, *, before_attempt):
        before_attempt()
        self.events.append(("put", obj.key))
        self.objects[obj.key] = obj.body

    def read(self, obj, _base):
        self.events.append(("read", obj.key))
        if obj.key == self.fail_key or self.objects[obj.key] != obj.body:
            raise RuntimeError("Anonymous read-back mismatch")
        self.after_read(obj.key)


@pytest.fixture
def mirror(hub, monkeypatch):
    import desktop_mirror as module
    import r2_upload

    _, github, tracks, _, _ = hub
    github.releases[TAG]["published_at"] = "2026-12-14T19:00:53Z"
    bucket = Bucket()
    bucket.objects.update({f"wheel/stable/{row['name']}": row["_body"] for row in github.releases[TAG]["assets"]})
    github.latest = "v0.5.5.7"

    def set_latest(tag):
        assert "release/stable.json" in bucket.objects
        bucket.events.append(("latest", tag))
        github.latest = tag

    monkeypatch.setattr(module, "_latest_tag", lambda: github.latest)
    monkeypatch.setattr(module, "_set_latest", set_latest)
    def anonymous(request, *, expected):
        assert request.full_url == f"{module.PUBLIC_BASE}/{module.STABLE_KEY}"
        assert not request.has_header("Authorization")
        if expected != bucket.objects[module.STABLE_KEY]:
            raise RuntimeError("Anonymous read-back mismatch")
        return expected

    monkeypatch.setattr(r2_upload, "transfer", anonymous)
    monkeypatch.setattr(module, "repo", lambda: "example-org/mobe")
    monkeypatch.setattr(module, "_released_tags", lambda: {"v0.5.5.7", TAG})
    monkeypatch.setattr(module, "_read_changelog", lambda _tracks, sha: CHANGELOG if sha == SHA else None)
    monkeypatch.setattr(r2_upload, "verify_public", bucket.read)
    return module, github, tracks, bucket


def validate(key, data):
    schema = json.loads((ROOT / "contract" / "release" / f"{key}.schema.json").read_bytes())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(data)


@pytest.mark.parametrize("mode", ["formal", "candidate"])
def test_mirror_posts_exact_release_assets_then_history_then_stable(mirror, mode):
    module, github, tracks, bucket = mirror
    if mode == "candidate":
        github.select_candidate()
    github.copy_source_assets_to_target()
    module.publish(tracks, bucket, TAG, SHA, mode)

    attached = github.bundle.copy()
    attached["SHA256SUMS"] = attached.pop(BUNDLE_SUMS)
    assert len(attached) == 9
    for prefix in (PREFIX, INSTALL_PREFIX):
        assert {key.removeprefix(prefix): body for key, body in bucket.objects.items() if key.startswith(prefix)} == attached
        reads = [key for event, key in bucket.events if event == "read" and key.startswith(prefix)]
        assert set(reads) == {prefix + name for name in attached}
        assert reads[-1] == prefix + "SHA256SUMS"
        assert bucket.events.index(("read", reads[-1])) < bucket.events.index(("put", "release/changelog.json"))
    assert bucket.events[-5:] == [
        ("put", "release/changelog.json"), ("read", "release/changelog.json"),
        ("put", "release/stable.json"), ("read", "release/stable.json"), ("latest", TAG),
    ]
    stable = json.loads(bucket.objects["release/stable.json"])
    history = json.loads(bucket.objects["release/changelog.json"])
    validate("stable", stable)
    validate("changelog", history)
    assert stable["tag"] == TAG and stable["commit"] == SHA
    assert stable["released_at"] == "2026-12-14T19:00:53Z"
    start = CHANGELOG.index(f"## [{VERSION}]")
    stop = CHANGELOG.index("## [0.5.5.7]")
    assert stable["changelog"] == CHANGELOG[start:stop]
    assert [row["version"] for row in history["releases"]] == [VERSION, "0.5.5.7"]
    assert history["releases"][0]["changelog"] == stable["changelog"]
    assert [(row["os"], row["kind"], row["signed"]) for row in stable["desktop"]] == [
        ("macos", "dmg", mode == "formal"), ("windows", "exe", False),
        ("linux", "appimage", False), ("linux", "deb", False),
    ]
    for row in stable["desktop"]:
        assert row["url"] == "https://dl.hyprial.com/" + PREFIX + row["name"]
        assert row["bytes"] == len(attached[row["name"]])
    assert github.uploads == [] and github.dispatches == []


@pytest.mark.parametrize("key", [PREFIX + "SHA256SUMS", INSTALL_PREFIX + "SHA256SUMS", "release/changelog.json"])
def test_failed_public_read_does_not_publish_stable(mirror, key):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    bucket.fail_key = key
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert "release/stable.json" not in bucket.objects


def test_missing_or_corrupt_release_asset_stops_before_any_r2_write(mirror):
    module, github, tracks, bucket = mirror
    with pytest.raises(module.PublishError, match="desktop assets"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    github.copy_source_assets_to_target()
    next(row for row in github.releases[TAG]["assets"] if row["name"] == BUNDLE_SUMS)["_body"] += b"!"
    with pytest.raises(module.PublishError, match="size differs"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert not bucket.events


def test_stable_advancing_between_manifests_blocks_pointer_write(mirror):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()

    def advance(key):
        if key == "release/changelog.json":
            tracks.tags["stable"] = "b" * 40

    bucket.after_read = advance
    with pytest.raises(module.PublishError, match="stable no longer points"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert "release/stable.json" not in bucket.objects


@pytest.mark.parametrize("prefix", [PREFIX, INSTALL_PREFIX])
def test_conflict_in_either_version_directory_stops_all_mirror_writes(mirror, prefix):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    key = prefix + "SHA256SUMS"
    bucket.objects[key] = b"different existing checksum"
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert bucket.objects[key] == b"different existing checksum"
    assert not any(event == "put" for event, _key in bucket.events)
    assert "release/stable.json" not in bucket.objects


def test_release_listing_excludes_internal_rollups_candidate_and_drafts(hub, monkeypatch):
    import desktop_mirror as module

    rows = [
        {"tag_name": tag, "name": name, "draft": draft, "prerelease": prerelease, "published_at": stamp}
        for tag, name, draft, prerelease, stamp in [
            (TAG, TAG, False, False, "2026-12-14T19:00:53Z"),
            ("v0.5.4", "v0.5.4", False, False, "2026-10-19T14:30:09Z"),
            ("v0.5.7", "v0.5.7", False, True, "2026-12-16T01:00:00Z"),
            ("v0.5.8", "v0.5.8", True, False, None),
            ("stable", "stable (v0.5.6.1)", False, False, "2026-12-14T19:00:53Z"),
        ]
    ]
    monkeypatch.setattr(module, "repo", lambda: "example-org/mobe")
    rows[0]["empty"] = rows[1]["empty"] = True
    monkeypatch.setattr(module, "gh", lambda *_args: "\n".join(map(json.dumps, rows)))
    assert module._released_tags() == {TAG}
    rows[1]["empty"] = False
    assert module._released_tags() == {TAG, "v0.5.4"}


def test_history_preflight_needs_no_bucket_or_assets(mirror, monkeypatch):
    module, github, _tracks, bucket = mirror
    args = [TAG, SHA, "--macos-signing", "formal", "--check-history"]
    assert module.main(args) == 0
    monkeypatch.setattr(module, "_released_tags", lambda: {TAG, "v0.5.5.5"})
    assert module.main(args) == 1
    assert not bucket.events and not github.uploads


def test_large_stable_pointer_roundtrips_and_retries(mirror, monkeypatch):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    markdown = CHANGELOG.replace("Current release", "发布说明" * 8000)
    monkeypatch.setattr(module, "_read_changelog", lambda *_: markdown)
    module.publish(tracks, bucket, TAG, SHA, "formal")
    body = bucket.objects[module.STABLE_KEY]
    assert len(body) > 65537
    github.latest = "stable"
    module.publish(tracks, bucket, TAG, SHA, "formal")
    assert github.latest == TAG and bucket.objects[module.STABLE_KEY] == body
    assert not module._stable_pointer_matches(bucket, module.Object(module.STABLE_KEY, b"{}", "test"), "v0.5.7")


def test_oversize_or_cached_stable_pointer_stops_before_writes(mirror, monkeypatch):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    with monkeypatch.context() as patch:
        patch.setattr(module, "STABLE_LIMIT", 10)
        with pytest.raises(module.PublishError, match="limit"):
            module.publish(tracks, bucket, TAG, SHA, "formal")
    bucket.objects[module.STABLE_KEY] = b'{"tag":"v0.5.5","version":"0.5.5"}'
    monkeypatch.setattr(bucket, "read_manifest", lambda *a, **kw: b"new generation")
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert not any(event in {"put", "latest"} for event, _ in bucket.events)


def test_missing_stable_history_section_fails_closed(mirror, monkeypatch):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    monkeypatch.setattr(module, "_released_tags", lambda: {TAG, "v0.5.4"})
    with pytest.raises(module.PublishError, match="missing changelog section.*0.5.4"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert not bucket.events


@pytest.mark.parametrize("stale_surface", ["latest", "pointer", "wheel-origin", "wheel-bytes"])
def test_newer_generation_or_bad_wheels_prevents_any_r2_write(mirror, stale_surface):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    if stale_surface == "latest":
        github.latest = "v0.5.7"
    elif stale_surface == "pointer":
        bucket.objects["release/stable.json"] = b'{"tag":"v0.5.7","version":"0.5.7","commit":"new"}'
    elif stale_surface == "wheel-origin":
        bucket.objects["wheel/stable/SHA256SUMS"] += b"!"
    else:
        wheel = next(key for key in bucket.objects if key.endswith(".whl"))
        bucket.objects[wheel] += b"!"
    with pytest.raises(RuntimeError):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert not any(event in {"put", "latest"} for event, _key in bucket.events)


def test_mirror_only_retries_latest_after_pointer_commit(mirror, monkeypatch):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    edit = module._set_latest

    def fail(_tag):
        raise RuntimeError("Latest edit failed")

    monkeypatch.setattr(module, "_set_latest", fail)
    with pytest.raises(RuntimeError, match="Latest edit failed"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert json.loads(bucket.objects["release/stable.json"])["tag"] == TAG
    assert github.latest != TAG
    bucket.events.clear()
    monkeypatch.setattr(module, "_set_latest", edit)
    module.publish(tracks, bucket, TAG, SHA, "formal")
    assert github.latest == TAG and bucket.events[-1] == ("latest", TAG)
    assert not any(event == "put" and key != "release/changelog.json" for event, key in bucket.events)
    bucket.events.clear()
    module.publish(tracks, bucket, TAG, SHA, "formal")
    assert not any(event == "latest" for event, _key in bucket.events)


def test_stable_advancing_after_pointer_read_blocks_latest(mirror):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()

    def advance(key):
        if key == "release/stable.json":
            tracks.tags["stable"] = "b" * 40

    bucket.after_read = advance
    with pytest.raises(module.PublishError, match="stable no longer points"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert bucket.events[-1] == ("read", "release/stable.json")
    assert github.latest != TAG


def test_desktop_urls_encode_plus_once(mirror):
    module, github, _tracks, _bucket = mirror
    filename = "mobe_0.5.7+1_aarch64-signed.dmg"
    github.combined["files"][0]["filename"] = filename
    row = module._desktop_rows(PREFIX, github.combined)[0]
    assert row["name"] == filename
    assert row["url"].endswith("mobe_0.5.7%2B1_aarch64-signed.dmg")
