"""No cloud credentials or uploads: exercise publication on loopback only."""
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from tests.tooling.release.track.orchestrator.fakes import REPO, Hub
from tests.tooling.release.track.orchestrator.test_track_manifest import SHA, VERSION, parts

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
def desktop(request, monkeypatch, s3):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    r2_upload = import_module("r2_upload")
    track_desktop = import_module("track_desktop")
    track_manifest = import_module("track_manifest")
    track_release = import_module("track_release")

    track = getattr(request, "param", "internal")
    hub = Hub(track)
    hub.publish_prerelease(SHA)
    tag = f"clients-{track}-{SHA[:7]}"
    assets = {row["name"]: row["id"] for row in hub.releases[tag]["assets"]}
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setattr(track_release, "gh", hub.gh)
    monkeypatch.setattr(track_release, "gh_bytes", hub.gh_bytes)
    monkeypatch.setattr(r2_upload.time, "sleep", lambda _: None)
    checks = []
    monkeypatch.setattr(track_desktop, "require_current_track", lambda *args: checks.append(args))
    part_records = parts()
    files = track_release.clients_files(track, SHA, VERSION)
    part_records["clients"].update(files=files, prerelease=tag)
    document = track_manifest.assemble(track, SHA, VERSION, part_records)
    bucket = r2_upload.R2(CREDS, endpoint=s3.url)
    return SimpleNamespace(
        document=document, hub=hub, assets=assets, checks=checks, files=files,
        prefix=f"desktop/{track}/{VERSION}/",
        publish=lambda: track_desktop.publish(document, bucket, public_base=s3.url),
    )


@pytest.mark.parametrize("desktop", ["internal", "nightly"], indirect=True)
def test_track_desktop_mirrors_checked_assets_and_reads_only_after_put(desktop, monkeypatch, s3):
    r2_upload = import_module("r2_upload")

    content_types = {
        ".dmg": "application/x-apple-diskimage",
        ".exe": "application/vnd.microsoft.portable-executable",
        ".AppImage": "application/octet-stream",
        ".deb": "application/vnd.debian.binary-package",
        ".apk": "application/vnd.android.package-archive",
        ".json": "application/json; charset=utf-8",
    }
    urls = []
    public_request = r2_upload.public_request

    def capture(url):
        urls.append(url)
        return public_request(url)

    monkeypatch.setattr(r2_upload, "public_request", capture)
    names = sorted({row["filename"] for row in desktop.files} | {
        "manifest-android-arm64.json", "manifest-linux-x86_64.json",
        "manifest-macos-arm64.json", "manifest-windows-x86_64.json",
    })
    keys = [desktop.prefix + name for name in [*names, "SHA256SUMS"]]
    desktop.publish()

    events = [(method, key) for method, key in s3.events if method != "LIST"]
    assert events == [(method, key) for key in keys for method in ("PUT", "GET")]
    assert urls == [f"{s3.url}/{key.replace('+', '%2B')}" for key in keys]
    assert desktop.checks == [(desktop.document["track"], SHA)] * len(keys)
    assert {key for key in s3.objects if key.startswith(desktop.prefix)} == set(keys)
    for name, key in zip(names, keys[:-1], strict=True):
        assert s3.objects[key] == desktop.hub.assets[desktop.assets[name]]
        assert s3.metadata[key] == (r2_upload.IMMUTABLE_CACHE_CONTROL, content_types[Path(name).suffix])
    assert s3.metadata[keys[-1]] == (r2_upload.CACHE_CONTROL, "text/plain; charset=utf-8")
    expected = "".join(
        f"{sha256(s3.objects[desktop.prefix + name]).hexdigest()}  {name}\n" for name in names
    ).encode()
    assert s3.objects[keys[-1]] == expected

    s3.events.clear()
    desktop.checks.clear()
    desktop.publish()
    assert s3.events[0][0] == "LIST"
    assert [(method, key) for method, key in s3.events if method != "LIST"] == [("GET", key) for key in keys]
    assert desktop.checks == []


@pytest.mark.parametrize("damage,match", [
    ("size", "size mismatch"),
    ("sha256", "SHA-256 mismatch"),
    ("prerelease-sums", "SHA256SUMS differs from the bound release manifest"),
    ("platform-manifest", "SHA-256 mismatch"),
])
def test_track_desktop_validates_the_entire_bundle_before_any_r2_call(desktop, s3, damage, match):
    installer = desktop.files[0]
    asset_id = desktop.assets[installer["filename"]]
    if damage == "size":
        desktop.hub.assets[asset_id] += b"extra byte count"
    elif damage == "sha256":
        desktop.hub.assets[asset_id] = b"x" * installer["bytes"]
    elif damage == "prerelease-sums":
        sums_id = desktop.assets["SHA256SUMS"]
        desktop.hub.assets[sums_id] = desktop.hub.assets[sums_id].replace(installer["sha256"].encode(), b"1" * 64)
    else:
        desktop.hub.assets[desktop.assets["manifest-macos-arm64.json"]] = b"{}"
    with pytest.raises(RuntimeError, match=match):
        desktop.publish()
    assert s3.events == []


@pytest.mark.parametrize("target", ["package", "checksums"])
def test_track_desktop_refuses_existing_different_bytes(desktop, s3, target):
    desktop.publish()
    name = desktop.files[0]["filename"] if target == "package" else "SHA256SUMS"
    key = desktop.prefix + name
    s3.objects[key] = b"different bytes"
    s3.events.clear()
    with pytest.raises(RuntimeError, match="Anonymous read-back mismatch"):
        desktop.publish()
    assert s3.objects[key] == b"different bytes"
    assert all(method != "PUT" for method, _ in s3.events)


@pytest.mark.parametrize("fault,match", [("fail_put", "HTTP 503"), ("bad_read", "Anonymous read-back mismatch")])
def test_track_desktop_resumes_after_package_failure_without_rewriting_assets(desktop, s3, fault, match):
    key = desktop.prefix + desktop.files[0]["filename"]
    setattr(s3, fault, key)
    with pytest.raises(RuntimeError, match=match):
        desktop.publish()
    sums_key = desktop.prefix + "SHA256SUMS"
    assert sums_key not in s3.objects
    already_uploaded = {key for key in s3.objects if key.startswith(desktop.prefix)}
    assert already_uploaded

    setattr(s3, fault, None)
    s3.events.clear()
    desktop.publish()
    uploaded = {key for method, key in s3.events if method == "PUT"}
    assert sums_key in uploaded
    assert not uploaded & already_uploaded


def test_track_desktop_entry_command_rejects_an_invalid_binding(monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    track_desktop = import_module("track_desktop")

    monkeypatch.setenv("RELEASE_MANIFEST", "invalid")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("MOBE_RELEASE_TRACK", "internal")
    monkeypatch.setenv("SOURCE_SHA", SHA)
    monkeypatch.setenv("MOBE_TAILCAT_WHEEL_VERSION", VERSION)
    monkeypatch.setenv("STAGED_RUN_ID", "1")
    monkeypatch.setenv("STAGED_RUN_ATTEMPT", "1")
    monkeypatch.setenv("STAGED_ARTIFACT_ID", "11")
    monkeypatch.setenv("STAGED_MANIFEST_SHA256", "b" * 64)
    monkeypatch.setattr(track_desktop, "R2", lambda _: pytest.fail("invalid binding reached R2"))
    assert track_desktop.main() == 1
    assert "release_manifest must be" in capsys.readouterr().err
