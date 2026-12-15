"""Exercise the public mirror against the existing desktop release fixtures."""
from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
import pytest

from tests.tooling.release.desktop.test_desktop_release import SHA, TAG, VERSION, hub as hub

ROOT = Path(__file__).resolve().parents[4]
PREFIX = f"desktop/{TAG}/"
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

    attached = {row["name"]: row["_body"] for row in github.releases[TAG]["assets"]}
    assert len(attached) == 9
    assert {key.removeprefix(PREFIX): body for key, body in bucket.objects.items() if key.startswith(PREFIX)} == attached
    assert bucket.events[-4:] == [
        ("put", "release/changelog.json"), ("read", "release/changelog.json"),
        ("put", "release/stable.json"), ("read", "release/stable.json"),
    ]
    assert {key for event, key in bucket.events[:-4] if event == "read"} == {PREFIX + name for name in attached}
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


@pytest.mark.parametrize("key", [PREFIX + "SHA256SUMS", "release/changelog.json"])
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
    github.releases[TAG]["assets"][0]["_body"] += b"!"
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


def test_existing_version_object_with_different_bytes_is_never_overwritten(mirror):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    key = PREFIX + "SHA256SUMS"
    bucket.objects[key] = b"different existing checksum"
    with pytest.raises(RuntimeError, match="read-back mismatch"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert bucket.objects[key] == b"different existing checksum"
    assert ("put", key) not in bucket.events
    assert "release/stable.json" not in bucket.objects


def test_release_listing_excludes_internal_rollups_candidate_and_drafts(hub, monkeypatch):
    import desktop_mirror as module

    rows = [
        {"tag_name": tag, "name": name, "draft": draft, "prerelease": prerelease, "published_at": stamp}
        for tag, name, draft, prerelease, stamp in [
            (TAG, TAG, False, False, "2026-12-14T19:00:53Z"),
            ("v0.5.4", "Historical internal build", False, False, "2026-10-19T14:30:09Z"),
            ("v0.5.7", "v0.5.7", False, True, "2026-12-16T01:00:00Z"),
            ("v0.5.8", "v0.5.8", True, False, None),
            ("stable", "stable (v0.5.6.1)", False, False, "2026-12-14T19:00:53Z"),
        ]
    ]
    monkeypatch.setattr(module, "repo", lambda: "example-org/mobe")
    monkeypatch.setattr(module, "gh", lambda *_args: "\n".join(map(json.dumps, rows)))
    assert module._released_tags() == {TAG}


def test_missing_stable_history_section_fails_closed(mirror, monkeypatch):
    module, github, tracks, bucket = mirror
    github.copy_source_assets_to_target()
    monkeypatch.setattr(module, "_released_tags", lambda: {TAG, "v0.5.4"})
    with pytest.raises(module.PublishError, match="missing changelog section.*0.5.4"):
        module.publish(tracks, bucket, TAG, SHA, "formal")
    assert not bucket.events
