"""Exercise the locked publication and retries without reaching a real remote."""
from __future__ import annotations

import hashlib
import json

import pytest

from tests.tooling.release.track.orchestrator.test_track_manifest import SHA, VERSION, bundled_parts
from tests.tooling.release.track.test_release_tracks import SCRIPTS


@pytest.fixture
def rolling(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import rolling_publication as rp

    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setenv("GITHUB_REPOSITORY", "test/project")
    monkeypatch.setattr(rp, "require_current_track", lambda *_: None)
    return rp


def document(rp):
    parts = bundled_parts("internal")
    parts["wheels"]["sha256sums"] = hashlib.sha256(b"table").hexdigest()
    return rp.tm.assemble("internal", SHA, VERSION, parts)


class Bucket(dict):
    def read_manifest(self, key):
        return self[key]

    def snapshot(self, prefix):
        return {key: ("etag", len(body)) for key, body in self.items() if key.startswith(prefix)}


@pytest.mark.parametrize("case", ["later", "other-receipt", "body", "wheel", "missing-pointer", "current", "new"])
def test_generation_before_any_write(rolling, monkeypatch, case):
    rp = rolling
    doc = document(rp)
    prior = document(rp)
    if case == "later":
        prior.update(sourceCommit="b" * 40, version="0.5.6+gbbbbbbb")
    if case == "other-receipt":
        prior["parts"]["clients"]["artifactId"] += 1
    raw = rp.tm.encode(prior)
    pointer = rp.tm.pointer(prior, raw)
    store = Bucket({rp.tm.pointer_key("internal"): rp.tm.encode(pointer),
                    rp.tm.manifest_key("internal", prior["version"]): raw,
                    "wheel/internal/SHA256SUMS": b"table"})
    if case == "body":
        store[rp.tm.manifest_key("internal", VERSION)] += b" "
    if case == "wheel":
        store["wheel/internal/SHA256SUMS"] = b"different table"
    if case == "missing-pointer":
        del store[rp.tm.pointer_key("internal")]
        store["release/internal/0.5.5+gccccccc/release-manifest.json"] = b"prior"
    if case == "new":
        store.clear()
    monkeypatch.setattr(rp, "public_manifest", lambda url: {rp.tm.public_url(k): v for k, v in store.items()}[url])
    monkeypatch.setattr(rp, "published_sha7", lambda _: SHA[:7])
    monkeypatch.setattr(rp, "is_ancestor", lambda *_: False)
    if case in ("current", "new"):
        assert rp.committed(doc, store) is (case == "current")
    else:
        with pytest.raises(RuntimeError):
            rp.committed(doc, store)


@pytest.mark.parametrize("key", ["release/internal.json", "wheel/internal/SHA256SUMS"])
def test_cached_receipts_cannot_authorize_writes(rolling, monkeypatch, key):
    rp = rolling
    doc = document(rp)
    raw = rp.tm.encode(doc)
    origin = Bucket({rp.tm.pointer_key("internal"): rp.tm.encode(rp.tm.pointer(doc, raw)),
                     rp.tm.manifest_key("internal", VERSION): raw, "wheel/internal/SHA256SUMS": b"table"})
    cache = {rp.tm.public_url(k): v for k, v in origin.items()}
    origin[key] = b"new generation"
    monkeypatch.setattr(rp, "public_manifest", cache.__getitem__)
    monkeypatch.setattr(rp, "published_sha7", lambda _: SHA[:7])
    with pytest.raises(RuntimeError, match="origin"):
        rp.committed(doc, origin)


def test_signed_manifest_read_is_scoped_to_bucket(rolling, monkeypatch):
    import r2_upload

    env = dict.fromkeys(r2_upload.SECRET_NAMES, "fixture")
    env["R2_ENDPOINT"] = f"https://{'0' * 32}.r2.cloudflarestorage.com"
    bucket = rolling.R2(env, endpoint="https://example.invalid")

    def transfer(request, *, limit):
        assert request.get_method() == "GET" and request.has_header("Authorization")
        assert request.full_url == "https://example.invalid/fixture/release/internal.json"
        assert limit == 65536
        return b"receipt"

    monkeypatch.setattr(r2_upload, "transfer", transfer)
    assert bucket.read_manifest("release/internal.json") == b"receipt"


@pytest.mark.parametrize("resume", [True, False])
def test_publish_order_and_title_only_retry(rolling, monkeypatch, tmp_path, resume):
    rp = rolling
    doc = document(rp)
    events = []
    current = resume

    def commit(body, env):
        nonlocal current
        assert json.loads(body) == doc
        events.append("commit")
        current = True

    monkeypatch.setattr(rp, "R2", lambda _: {})
    monkeypatch.setattr(rp, "committed", lambda *_: current)
    monkeypatch.setattr(rp, "verified_clients", lambda _: {"clients-SHA256SUMS": b"ok"})
    monkeypatch.setattr(rp, "wheel_bodies", lambda *_: {"SHA256SUMS": b"table"})
    monkeypatch.setattr(rp.track_desktop, "publish", lambda *a, **kw: events.append("mirror"))
    monkeypatch.setattr(rp.publish_wheels, "publish", lambda *a, **kw: events.append("wheel"))
    monkeypatch.setattr(rp.assets, "main", lambda *a, **kw: events.append("attach") or 0)
    monkeypatch.setattr(rp, "attach_clients", lambda *_: events.append("clients"))
    monkeypatch.setattr(rp, "read_back", lambda *_: events.append("both"))
    monkeypatch.setattr(rp.tm, "publish", commit)
    monkeypatch.setattr(rp, "finish", lambda *_: events.append("title"))
    rp.publish(rp.tm.encode(doc), tmp_path)
    assert events == (["both", "title"] if resume else ["mirror", "wheel", "attach", "clients", "both", "commit", "title"])


def test_client_cleanup_and_retry_never_touch_wheels_or_foreign_assets(rolling, monkeypatch):
    rp = rolling
    kept = {"a.whl", "SHA256SUMS", "SHA256SUMS.previous-1", "notes.txt"}
    remote = {name: b"old" for name in kept | {"old.dmg", "app.apk", "clients-SHA256SUMS"}}
    wanted = {"app.apk": b"new", "clients-manifest.json": b"manifest", "clients-SHA256SUMS": b"sums"}
    sent = []

    def upload(repo, release, url, token, data, name, **kwargs):
        sent.append(name)
        remote[name] = data
        return {"name": name}

    def release(*args, **kwargs):
        return {"id": 1, "upload_url": "upload", "tag_name": "internal", "draft": False,
                "assets": [{"name": key, "id": key} for key in remote]}

    monkeypatch.setattr(rp.assets, "_release", release)
    monkeypatch.setattr(rp.assets, "_asset_bytes", lambda item, _: remote[item["name"]])
    monkeypatch.setattr(rp.assets, "_upload", upload)
    monkeypatch.setattr(rp.assets, "_delete_asset", lambda repo, name, token, **kw: bool(remote.pop(name)))
    for _ in range(2):
        rp.attach_clients(document(rp), wanted)
    assert remote == {**wanted, **dict.fromkeys(kept, b"old")}
    assert sent == list(wanted)
    with pytest.raises(RuntimeError):
        rp.attach_clients(document(rp), {**wanted, "SHA256SUMS": b"collision"})
    assert remote["SHA256SUMS"] == b"old"
