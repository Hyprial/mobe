"""No cloud credentials or uploads: exercise publication on loopback only."""
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts/ci/publish_installers.py"
CREDS = {"R2_ENDPOINT": "https://" + "a" * 32 + ".r2.cloudflarestorage.com",
         "R2_ACCESS_KEY_ID": "test-access", "R2_SECRET_ACCESS_KEY": "test-secret",
         "R2_BUCKET": "test-bucket"}
NAMES = ["install.sh", "install.sh.sha256", "install.ps1", "install.ps1.sha256"]

@pytest.fixture


def publisher(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    module = runpy.run_path(str(SCRIPT))
    import time
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    return module


def sources(tmp_path):
    for name in ("install.sh", "install.ps1"):
        (tmp_path / name).write_bytes(f"test {name}\n".encode())
    return tmp_path


def test_signed_put_shape(publisher):
    request = publisher["signed_put"](
        "https://example.r2.cloudflarestorage.com/bucket/install.sh", b"hello",
        "text/x-shellscript", "test-access", "test-secret",
        datetime(2026, 10, 26, tzinfo=timezone.utc),
    )
    headers = {key.lower(): value for key, value in request.header_items()}
    assert request.method == "PUT" and request.data == b"hello"
    assert headers["x-amz-content-sha256"] == sha256(b"hello").hexdigest()
    assert headers["x-amz-date"] == "20261026T000000Z"
    assert headers["cache-control"] == "max-age=60, must-revalidate"
    assert headers["content-type"] == "text/x-shellscript"
    assert "Credential=test-access/20261026/auto/s3/aws4_request" in headers["authorization"]
    assert "SignedHeaders=cache-control;content-type;host;x-amz-content-sha256;x-amz-date" in headers["authorization"]
    assert "test-secret" not in str(headers)

@pytest.mark.parametrize("missing", CREDS)


def test_credentials_fail_explicitly_before_network(publisher, tmp_path, missing):
    env = {key: value for key, value in CREDS.items() if key != missing}
    with pytest.raises(RuntimeError, match="R2 credentials not configured"):
        publisher["publish"](tmp_path, env)

@pytest.mark.parametrize("mismatch", [False, True])


def test_upload_order_and_anonymous_readback(publisher, tmp_path, s3, mismatch):
    if mismatch:
        s3.bad_read = "install.sh"
        with pytest.raises(RuntimeError, match="Anonymous read-back mismatch"):
            publisher["publish"](sources(tmp_path), CREDS, endpoint=s3.url, public_base=s3.url)
    else:
        publisher["publish"](sources(tmp_path), CREDS, endpoint=s3.url, public_base=s3.url)
        assert [key for method, key in s3.events if method == "PUT"] == NAMES
        assert [key for method, key in s3.events if method == "GET"] == NAMES
        for name in ("install.sh", "install.ps1"):
            expected = f"{sha256(s3.objects[name]).hexdigest()}  {name}\n".encode()
            assert s3.objects[f"{name}.sha256"] == expected
    assert s3.events[0][0] == "LIST"
    assert s3.events[-1][0] == "LIST", "guard must run even after read-back failure"
    assert any("continuation-token" in query for method, query in s3.events if method == "LIST")

@pytest.mark.parametrize("change", ["added", "removed", "changed"])


def test_unrelated_bucket_changes_fail(publisher, tmp_path, s3, change):
    s3.outside_change = change
    with pytest.raises(RuntimeError, match="outside allowed scope"):
        publisher["publish"](sources(tmp_path), CREDS, endpoint=s3.url, public_base=s3.url)

@pytest.mark.parametrize("broken", ["list_denied", "wrong_list"])


def test_bucket_guard_fails_closed_before_put(publisher, tmp_path, s3, broken):
    setattr(s3, broken, True)
    with pytest.raises(RuntimeError):
        publisher["publish"](sources(tmp_path), CREDS, endpoint=s3.url, public_base=s3.url)
    assert all(method == "LIST" for method, _key in s3.events)


def test_installer_allowlist(publisher, tmp_path):
    objects = publisher["installer_objects"](sources(tmp_path))
    assert [obj.key for obj in objects] == NAMES
    assert publisher["INSTALLER_KEYS"] == frozenset(NAMES)

@pytest.mark.parametrize("drift", [False, True])
def test_drift_check_needs_no_credentials_or_s3(publisher, tmp_path, s3, drift, monkeypatch):
    sources(tmp_path)
    for name in ("install.sh", "install.ps1"):
        body = (tmp_path / name).read_bytes()
        s3.objects[name] = body
        s3.objects[name + ".sha256"] = f"{sha256(body).hexdigest()}  {name}\n".encode()
    for name in CREDS:
        monkeypatch.delenv(name, raising=False)
    if drift:
        s3.bad_read = "install.ps1.sha256"
        with pytest.raises(RuntimeError, match="dl out of sync with repo"):
            publisher["check_drift"](tmp_path, public_base=s3.url)
    else:
        publisher["check_drift"](tmp_path, public_base=s3.url)
    assert all(method == "GET" for method, _key in s3.events)


@pytest.fixture
def rolling_mirror(request, s3, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    mirror = import_module("track_desktop")
    transport = import_module("r2_upload")
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    track = getattr(request, "param", "internal")
    sha = "a" * 40
    version = "0.5.7+gaaaaaaa"
    packages = (
        ("macos", "arm64", "dmg", "mobe_0.5.7_aarch64-signed.dmg"),
        ("windows", "x86_64", "nsis-installer", "mobe_0.5.7_x64-setup.exe"),
        ("linux", "x86_64", "appimage", "mobe_0.5.7_amd64.AppImage"),
        ("linux", "x86_64", "deb", "mobe_0.5.7_amd64.deb"),
        ("android", "arm64", "apk", "mobe-mobile-arm64-v8a.apk"),
    )
    platforms = list(dict.fromkeys(platform for platform, *_ in packages))
    bodies = {}
    files = []
    for platform, arch, kind, name in packages:
        bodies[name] = f"fixture {name}".encode()
        manifest = f"manifest-{platform}-{arch}.json"
        bodies[manifest] = json.dumps({"platform": platform, "arch": arch, "sourceCommit": sha}).encode()
        files.append({
            "platform": platform, "arch": arch, "kind": kind, "filename": name,
            "bytes": len(bodies[name]), "sha256": sha256(bodies[name]).hexdigest(),
            "signing": {"mode": "formal" if platform in {"macos", "android"} else "candidate"},
        })
    combined = {
        "sourceCommit": sha, "track": track, "version": version, "expectedVersion": version,
        "runId": 81, "runAttempt": 2, "signing": {"mode": "formal"},
        "requestedPlatforms": platforms, "builtPlatforms": platforms, "files": files,
    }
    clients = {
        "workflow": "package-clients.yml", "conclusion": "success", "releaseTag": track,
        "runId": 81, "runAttempt": 2, "artifactId": 82, "platforms": platforms,
        "files": [row.copy() for row in files],
    }
    document = {
        "schema": "mobe-track-release@1", "track": track, "sourceCommit": sha, "version": version,
        "status": "complete", "failed": [], "parts": {"clients": clients},
    }
    sums_name = "clients-SHA256SUMS"
    manifest_name = "clients-manifest.json"

    def bind_sums():
        bodies[sums_name] = "".join(
            f"{sha256(body).hexdigest()}  {name}\n"
            for name, body in sorted(bodies.items()) if name != sums_name
        ).encode("ascii")
        clients["clientsSha256sumsSha256"] = sha256(bodies[sums_name]).hexdigest()

    def bind_bundle():
        bodies[manifest_name] = json.dumps(combined).encode()
        clients["clientsManifestSha256"] = sha256(bodies[manifest_name]).hexdigest()
        bind_sums()

    bind_bundle()
    bucket = transport.R2(CREDS, endpoint=s3.url)
    attempts = []

    def publish(before_put=lambda _: None):
        def guard(obj):
            attempts.append(obj.key)
            before_put(obj)

        mirror.publish(document, bodies, bucket, before_put=guard, public_base=s3.url)

    return SimpleNamespace(
        publish=publish, attempts=attempts, document=document, clients=clients, combined=combined,
        bodies=bodies, bind_sums=bind_sums, bind_bundle=bind_bundle,
        prefix=f"desktop/{track}/{version}/", sums_name=sums_name, manifest_name=manifest_name,
    )


@pytest.mark.parametrize("rolling_mirror", ["internal", "nightly"], indirect=True)
def test_rolling_mirror_writes_exact_assets_and_verifies_in_order(rolling_mirror, s3, monkeypatch):
    transport = import_module("r2_upload")
    public_urls = []
    signed_urls = []
    public_request = transport.public_request
    signed_put = transport.signed_put

    def capture_public(url):
        public_urls.append(url)
        return public_request(url)

    def capture_signed(url, *args, **kwargs):
        signed_urls.append(url)
        return signed_put(url, *args, **kwargs)

    monkeypatch.setattr(transport, "public_request", capture_public)
    monkeypatch.setattr(transport, "signed_put", capture_signed)
    mirror = rolling_mirror
    names = sorted(mirror.bodies.keys() - {mirror.sums_name})
    keys = [mirror.prefix + name for name in [*names, "SHA256SUMS"]]
    mirror.publish()

    events = [(method, key) for method, key in s3.events if method != "LIST"]
    assert events == [(method, key) for key in keys for method in ("PUT", "GET")]
    assert mirror.attempts == keys
    encoded_keys = [key.replace("+", "%2B") for key in keys]
    assert public_urls == [f"{s3.url}/{key}" for key in encoded_keys]
    assert signed_urls == [f"{s3.url}/test-bucket/{key}" for key in encoded_keys]
    assert {key for key in s3.objects if key.startswith(mirror.prefix)} == set(keys)
    for name, key in zip(names, keys[:-1], strict=True):
        assert s3.objects[key] == mirror.bodies[name]
        assert s3.metadata[key][0] == transport.IMMUTABLE_CACHE_CONTROL
    apk_key = next(key for key in keys if key.endswith(".apk"))
    assert s3.metadata[apk_key][1] == "application/vnd.android.package-archive"
    assert s3.metadata[keys[-1]] == (transport.CACHE_CONTROL, "text/plain; charset=utf-8")
    assert s3.objects[keys[-1]] == mirror.bodies[mirror.sums_name]

    s3.events.clear()
    mirror.attempts.clear()
    mirror.publish()
    assert [(method, key) for method, key in s3.events if method != "LIST"] == [("GET", key) for key in keys]
    assert mirror.attempts == []


@pytest.mark.parametrize("damage,match", [
    ("missing-apk", "asset set"),
    ("missing-manifest", "asset set"),
    ("extra-asset", "asset set"),
    ("client-manifest-digest", "clients-manifest.json.*digest"),
    ("client-sums-digest", "clients-SHA256SUMS.*digest"),
    ("checksum-omission", "does not name exactly"),
    ("duplicate-checksum-entry", "duplicate"),
    ("installer-bytes", "SHA-256 mismatch"),
    ("receipt-size", "size mismatch"),
    ("wrong-attempt", "runAttempt"),
    ("wrong-source", "sourceCommit"),
    ("candidate-signing", "formal signing"),
    ("legacy-receipt", "releaseTag"),
])
def test_rolling_mirror_rejects_invalid_bundle_before_storage(rolling_mirror, s3, damage, match):
    mirror = rolling_mirror
    installer = mirror.clients["files"][0]["filename"]
    if damage == "missing-apk":
        del mirror.bodies["mobe-mobile-arm64-v8a.apk"]
        mirror.bind_sums()
    elif damage == "missing-manifest":
        del mirror.bodies["manifest-macos-arm64.json"]
        mirror.bind_sums()
    elif damage == "extra-asset":
        mirror.bodies["unrelated.whl"] = b"extra"
        mirror.bind_sums()
    elif damage == "client-manifest-digest":
        mirror.clients["clientsManifestSha256"] = "b" * 64
    elif damage == "client-sums-digest":
        mirror.clients["clientsSha256sumsSha256"] = "b" * 64
    elif damage in {"checksum-omission", "duplicate-checksum-entry"}:
        sums = mirror.bodies[mirror.sums_name]
        sums = sums.split(b"\n", 1)[1] if damage == "checksum-omission" else sums * 2
        mirror.bodies[mirror.sums_name] = sums
        mirror.clients["clientsSha256sumsSha256"] = sha256(sums).hexdigest()
    elif damage == "installer-bytes":
        mirror.bodies[installer] = b"x" * len(mirror.bodies[installer])
    elif damage == "receipt-size":
        mirror.clients["files"][0]["bytes"] += 1
    elif damage == "wrong-attempt":
        mirror.combined["runAttempt"] -= 1
        mirror.bind_bundle()
    elif damage == "wrong-source":
        mirror.combined["sourceCommit"] = "a" * 7 + "b" * 33
        mirror.bind_bundle()
    elif damage == "candidate-signing":
        mirror.combined["signing"]["mode"] = "candidate"
        mirror.bind_bundle()
    elif damage == "legacy-receipt":
        del mirror.clients["releaseTag"]
        mirror.clients["prerelease"] = "clients-internal-aaaaaaa"
    with pytest.raises(RuntimeError, match=match):
        mirror.publish()
    assert s3.events == []
    assert mirror.attempts == []


@pytest.mark.parametrize("name", ["clients-manifest.json", "SHA256SUMS"])
def test_rolling_mirror_refuses_different_existing_bytes(rolling_mirror, s3, name):
    mirror = rolling_mirror
    mirror.publish()
    key = mirror.prefix + name
    s3.objects[key] = b"different bytes"
    s3.events.clear()
    with pytest.raises(RuntimeError, match="Anonymous read-back mismatch"):
        mirror.publish()
    assert s3.objects[key] == b"different bytes"
    assert all(method != "PUT" for method, _ in s3.events)


@pytest.mark.parametrize("fault,match", [("fail_put", "HTTP 503"), ("bad_read", "Anonymous read-back mismatch")])
def test_rolling_mirror_resumes_partial_write(rolling_mirror, s3, fault, match):
    mirror = rolling_mirror
    key = mirror.prefix + "manifest-macos-arm64.json"
    setattr(s3, fault, key)
    with pytest.raises(RuntimeError, match=match):
        mirror.publish()
    sums_key = mirror.prefix + "SHA256SUMS"
    assert sums_key not in s3.objects
    written = {key for key in s3.objects if key.startswith(mirror.prefix)}
    assert mirror.prefix + mirror.manifest_name in written

    setattr(s3, fault, None)
    s3.events.clear()
    mirror.publish()
    uploads = {key for method, key in s3.events if method == "PUT"}
    assert uploads.isdisjoint(written)
    assert uploads | written == {mirror.prefix + name for name in mirror.bodies if name != mirror.sums_name} | {sums_key}
    assert [(method, key) for method, key in s3.events if method != "LIST"][-2:] == [
        ("PUT", sums_key), ("GET", sums_key),
    ]


@pytest.mark.parametrize("rejected_attempt", [1, 2])
def test_rolling_mirror_checks_generation_before_each_put_attempt(rolling_mirror, s3, rejected_attempt):
    mirror = rolling_mirror
    first = mirror.prefix + mirror.manifest_name
    s3.fail_put = first

    def require_current(obj):
        assert obj.key == first
        if len(mirror.attempts) == rejected_attempt:
            raise RuntimeError("another generation owns the track")

    with pytest.raises(RuntimeError, match="another generation owns the track"):
        mirror.publish(require_current)
    assert mirror.attempts == [first] * rejected_attempt
    assert [(method, key) for method, key in s3.events if method != "LIST"] == [("PUT", first)] * (rejected_attempt - 1)
    assert all(not key.startswith(mirror.prefix) for key in s3.objects)


def test_rolling_mirror_checks_generation_before_install_index(rolling_mirror, s3):
    mirror = rolling_mirror
    index_key = mirror.prefix + "SHA256SUMS"

    def require_current(obj):
        if obj.key == index_key:
            raise RuntimeError("another generation owns the track")

    with pytest.raises(RuntimeError, match="another generation owns the track"):
        mirror.publish(require_current)
    assert mirror.attempts[-1] == index_key
    assert all(key != index_key for _, key in s3.events)
    assert {key for method, key in s3.events if method == "GET"} == {
        mirror.prefix + name for name in mirror.bodies if name != mirror.sums_name
    }
