"""The version Release is immutable, including on partial publication and retry."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.tooling.release.track.test_release_tracks import SCRIPTS


@pytest.fixture
def stable(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import stable_wheels as sw

    monkeypatch.setenv("GITHUB_REPOSITORY", "test/project")
    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setenv("SOURCE_SHA", "a" * 40)
    monkeypatch.setenv("MOBE_TAILCAT_WHEEL_VERSION", "1.2.3")
    monkeypatch.setenv("STAGED_MANIFEST_SHA256", hashlib.sha256(b"table").hexdigest())
    return sw


@pytest.mark.parametrize("cached", [None, b"older"])
def test_stable_guard_rejects_cached_wheel_generation(stable, monkeypatch, cached):
    from types import SimpleNamespace

    for key in ("STABLE_BEFORE", "FORMAL_RUN_ID", "FORMAL_RUN_ATTEMPT"):
        monkeypatch.setenv(key, "fixture")
    monkeypatch.setattr(stable.candidate, "check_publication", lambda *_: cached)
    bucket = SimpleNamespace(snapshot=lambda key: {key}, read_manifest=lambda _: b"newer")
    with pytest.raises(stable.PublishError, match="origin"):
        stable.guard(bucket)


@pytest.mark.parametrize("case", ["empty", "retry", "collision", "extra", "readback", "stale"])
def test_stable_preflight_and_version_readback_before_r2(stable, monkeypatch, tmp_path, case):
    sw = stable
    names = [f"mobe-1.2.3-cp312-abi3-{platform}.whl" for platform in sw.assets.PLATFORM_TAGS]
    wanted = {**{name: name.encode() for name in names}, "SHA256SUMS": b"table"}
    objects = [sw.Object(f"wheel/stable/{name}", body, "test") for name, body in wanted.items()]
    public = {"clients-SHA256SUMS": b"unrelated"}
    if case == "retry":
        public.update(wanted)
    if case == "collision":
        public["SHA256SUMS"] = b"different"
    if case == "extra":
        public["other.whl"] = b"other"
    events = []

    def guard(_bucket):
        if case == "stale":
            raise RuntimeError("stale")

    def release(repo, tag, token, *, dry_run):
        assert tag == "v1.2.3" and dry_run
        return {"id": 1, "tag_name": tag, "draft": False, "prerelease": False, "upload_url": "upload",
                "assets": [{"name": name} for name in public]}

    def send(repo, identity, url, token, body, name, *, dry_run):
        assert name not in public and not dry_run
        events.append(name)
        public[name] = b"bad" if case == "readback" else body
        return {"name": name}

    def r2(bucket, batch, allowed, **kwargs):
        assert public.items() >= wanted.items()
        assert kwargs["verify_each"] and all(allowed(obj.key) for obj in batch)
        assert not allowed("wheel/stable/other.whl")
        assert Path(batch[-1].key).name == "SHA256SUMS"
        events.append("r2")

    monkeypatch.setattr(sw, "guard", guard)
    monkeypatch.setattr(sw, "wheel_objects", lambda *_: objects)
    monkeypatch.setattr(sw.assets, "_release", release)
    monkeypatch.setattr(sw.assets, "_upload", send)
    monkeypatch.setattr(sw.assets, "_asset_bytes", lambda row, _: public[row["name"]])
    monkeypatch.setattr(sw, "R2", lambda env: None)
    monkeypatch.setattr(sw, "publish_objects", r2)
    if case in ("empty", "retry"):
        sw.publish(tmp_path)
        assert events == ([*wanted, "r2"] if case == "empty" else ["r2"])
    else:
        with pytest.raises(RuntimeError):
            sw.publish(tmp_path)
        assert not events or (case == "readback" and "r2" not in events)
    assert public["clients-SHA256SUMS"] == b"unrelated"
