"""Check desktop release filenames at the combined manifest gate."""

from __future__ import annotations

import hashlib
import json
import runpy
from pathlib import Path

import pytest

from scripts.build.client_packaging_manifest import main

DESKTOP = {
    "macos": ("arm64", ("aarch64.dmg",)),
    "windows": ("x86_64", ("x64-setup.exe",)),
    "linux": ("x86_64", ("amd64.AppImage", "amd64.deb")),
}
SCRIPT = Path(__file__).resolve().parents[4] / "scripts/build/client_packaging_manifest.py"


@pytest.fixture(autouse=True)
def default_bundle_format(monkeypatch):
    monkeypatch.delenv("MOBE_CLIENT_BUNDLE_V2", raising=False)


def test_combine_v2_rebinds_old_platform_artifacts_under_the_current_attempt(tmp_path, monkeypatch):
    root, bundle = tmp_path / "artifacts", tmp_path / "bundle"
    source = "a" * 40
    version = "0.5.6.2+gaaaaaaa"
    for key, value in {
        "SOURCE_SHA": source, "SHORT_SHA": source[:7], "MOBE_RELEASE_TRACK": "internal",
        "EXPECTED_VERSION": version, "SIGNING_MODE": "formal", "REQUESTED_PLATFORMS": "macos,android",
        "RUN_WHEELS": "false", "RUN_MACOS": "true", "RUN_ANDROID": "true", "RUN_WINDOWS": "false",
        "RUN_LINUX": "false", "RUN_IOS": "false", "GITHUB_RUN_ID": "801", "GITHUB_RUN_ATTEMPT": "3",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    for platform, name, signing in [
        ("macos", "mobe_0.5.6_aarch64.dmg", {"mode": "formal", "method": "developer-id"}),
        ("android", "mobe-mobile-arm64-v8a.apk", {"mode": "candidate", "method": "persistent-keystore"}),
    ]:
        directory = root / f"client-{platform}-arm64"
        directory.mkdir(parents=True)
        data = name.encode("utf-8")
        (directory / name).write_bytes(data)
        (directory / "manifest.json").write_text(json.dumps({
            "sourceCommit": source, "platform": platform, "arch": "arm64", "signing": signing,
            "track": "internal", "version": version,
            "artifacts": [{"filename": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}],
        }), encoding="utf-8")
    args = ["combine", str(root), str(bundle)]
    assert main(args) == 0
    legacy = {path.name: path.read_bytes() for path in bundle.iterdir()}
    legacy_manifest = json.loads(legacy["clients-manifest.json"])
    assert "expectedVersion" not in legacy_manifest and "runId" not in legacy_manifest
    assert "runAttempt" not in legacy_manifest and "clients-SHA256SUMS" not in legacy

    monkeypatch.setenv("MOBE_CLIENT_BUNDLE_V2", "1")
    assert runpy.run_path(str(SCRIPT))["main"](args) == 0
    bodies = {path.name: path.read_bytes() for path in bundle.iterdir()}
    covered = {"mobe_0.5.6.2_aarch64.dmg", "mobe-mobile-arm64-v8a.apk", "manifest-macos-arm64.json",
               "manifest-android-arm64.json", "clients-manifest.json"}
    assert set(bodies) == covered | {"clients-SHA256SUMS"}
    assert bodies["clients-SHA256SUMS"] == "".join(
        f"{hashlib.sha256(bodies[name]).hexdigest()}  {name}\n" for name in sorted(covered)
    ).encode("utf-8")
    manifest = json.loads(bodies["clients-manifest.json"])
    assert manifest == {**legacy_manifest, "expectedVersion": version, "runId": 801, "runAttempt": 3}
    assert manifest["sourceCommit"] == source and manifest["version"] == version
    assert manifest["requestedPlatforms"] == manifest["builtPlatforms"] == ["macos", "android"]
    assert manifest["signing"]["mode"] == "formal"
    for row in manifest["files"]:
        name = row["filename"]
        assert row["bytes"] == len(bodies[name])
        assert row["sha256"] == hashlib.sha256(bodies[name]).hexdigest()
        filename = manifest["platforms"][row["platform"]]["manifestFile"]
        item, = json.loads(bodies[filename])["artifacts"]
        assert all(item[key] == row[key] for key in ("filename", "bytes", "sha256"))

    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "4")
    assert main(args) == 0
    retry = {path.name: path.read_bytes() for path in bundle.iterdir()}
    assert json.loads(retry["clients-manifest.json"]) == {**manifest, "runAttempt": 4}
    assert all(retry[name] == bodies[name] for name in covered - {"clients-manifest.json"})
    assert retry["clients-SHA256SUMS"] != bodies["clients-SHA256SUMS"]


@pytest.mark.parametrize("missing", ["platform", "track", "version"])
def test_v2_requires_explicit_platform_identity(tmp_path, monkeypatch, missing):
    root, bundle = tmp_path / "artifacts", tmp_path / "bundle"
    for key, value in {
        "MOBE_CLIENT_BUNDLE_V2": "1", "SOURCE_SHA": "a" * 40, "SHORT_SHA": "aaaaaaa",
        "MOBE_RELEASE_TRACK": "internal", "EXPECTED_VERSION": "0.5.6+gaaaaaaa", "SIGNING_MODE": "formal",
        "REQUESTED_PLATFORMS": "linux", "RUN_LINUX": "true", "RUN_WHEELS": "false",
        "GITHUB_RUN_ID": "801", "GITHUB_RUN_ATTEMPT": "1",
    }.items():
        monkeypatch.setenv(key, value)
    folder = root / "client-linux-x86_64"
    folder.mkdir(parents=True)
    name = "mobe_0.5.6_amd64.deb"
    (folder / name).write_bytes(b"deb")
    record = {"platform": "linux", "arch": "x86_64", "track": "internal", "version": "0.5.6+gaaaaaaa",
              "sourceCommit": "a" * 40, "signing": {"method": "none"},
              "artifacts": [{"filename": name, "bytes": 3, "sha256": hashlib.sha256(b"deb").hexdigest()}]}
    del record[missing]
    (folder / "manifest.json").write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(SystemExit, match="linux manifest .* mismatch"):
        main(["combine", str(root), str(bundle)])
    assert not (bundle / "clients-manifest.json").exists()


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_RUN_ID", None), ("GITHUB_RUN_ID", "0"), ("GITHUB_RUN_ID", "-1"), ("GITHUB_RUN_ID", "yes"),
    ("GITHUB_RUN_ATTEMPT", None), ("GITHUB_RUN_ATTEMPT", "0"), ("GITHUB_RUN_ATTEMPT", "1.0"),
    ("GITHUB_RUN_ATTEMPT", "2\n"),
    ("SOURCE_SHA", "a" * 7), ("SHORT_SHA", "b" * 7), ("EXPECTED_VERSION", "0.5.6+gbbbbbbb"),
])
def test_combine_v2_rejects_invalid_bundle_identity(tmp_path, monkeypatch, key, value):
    for env_key, env_value in {
        "MOBE_CLIENT_BUNDLE_V2": "1", "SOURCE_SHA": "a" * 40, "SHORT_SHA": "a" * 7,
        "MOBE_RELEASE_TRACK": "nightly", "EXPECTED_VERSION": "0.5.6+gaaaaaaa", "SIGNING_MODE": "formal",
        "GITHUB_RUN_ID": "801", "GITHUB_RUN_ATTEMPT": "3",
    }.items():
        monkeypatch.setenv(env_key, env_value)
    if value is None:
        monkeypatch.delenv(key)
    else:
        monkeypatch.setenv(key, value)
    bundle = tmp_path / "bundle"
    with pytest.raises(SystemExit, match=key):
        main(["combine", str(tmp_path / "artifacts"), str(bundle)])
    assert not bundle.exists()


@pytest.mark.parametrize(
    "stale_suffix",
    [None, "aarch64.dmg", "x64-setup.exe", "amd64.AppImage", "amd64.deb"],
    ids=["current", "macos", "windows", "appimage", "deb"],
)
@pytest.mark.parametrize("version", ["0.5.6", "0.5.6.1"])
@pytest.mark.parametrize("track", ["internal", "stable"])
@pytest.mark.parametrize("v2", [False, True])
def test_desktop_release_filenames_match_version(tmp_path, monkeypatch, version, track, stale_suffix, v2):
    if v2:
        monkeypatch.setenv("MOBE_CLIENT_BUNDLE_V2", "1")
        monkeypatch.setenv("GITHUB_RUN_ID", "801")
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    release_version = version if track == "stable" else f"{version}+gaaaaaaa"
    signing = "formal" if track == "stable" else "candidate"
    source_commit = "a" * 40
    monkeypatch.setenv("SOURCE_SHA", source_commit)
    monkeypatch.setenv("SHORT_SHA", source_commit[:7])
    monkeypatch.setenv("MOBE_RELEASE_TRACK", track)
    monkeypatch.setenv("EXPECTED_VERSION", release_version)
    monkeypatch.setenv("SIGNING_MODE", signing)
    for platform in ("android", "ios", "wheels"):
        monkeypatch.setenv(f"RUN_{platform.upper()}", "false")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    artifacts_root = tmp_path / "artifacts"
    bundle_dir = tmp_path / "bundle"

    filenames = set()
    for platform, (arch, suffixes) in DESKTOP.items():
        monkeypatch.setenv(f"RUN_{platform.upper()}", "true")
        directory = artifacts_root / f"client-{platform}-{arch}"
        directory.mkdir(parents=True)
        files = []
        for suffix in suffixes:
            parts = version.split(".")
            file_version = ".".join(parts[:3])
            if len(parts) == 4 and platform == "windows":
                file_version += f"+{parts[3]}"
            if suffix == stale_suffix:
                file_version = "0.2.0"
            filename = f"mobe_{file_version}_{suffix}"
            data = filename.encode("utf-8")
            (directory / filename).write_bytes(data)
            files.append({"filename": filename, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            release_suffix = "x64-unsigned-setup.exe" if platform == "windows" and signing == "formal" else suffix
            filenames.add(f"mobe_{version}_{release_suffix}")
        (directory / "manifest.json").write_text(
            json.dumps({
                "sourceCommit": source_commit,
                "platform": platform, "track": track, "version": release_version,
                "arch": arch,
                "signing": {"mode": "candidate", "method": "none"},
                "artifacts": files,
            }),
            encoding="utf-8",
        )

    arguments = ["combine", str(artifacts_root), str(bundle_dir)]
    if stale_suffix is not None:
        with pytest.raises(SystemExit, match="desktop artifact filename"):
            main(arguments)
        assert not (bundle_dir / "clients-manifest.json").exists()
    else:
        assert main(arguments) == 0
        manifest = json.loads((bundle_dir / "clients-manifest.json").read_text(encoding="utf-8"))
        assert manifest["version"] == release_version
        assert {file["filename"] for file in manifest["files"]} == filenames
        table = bundle_dir / ("clients-SHA256SUMS" if v2 else "SHA256SUMS")
        checksums = dict(line.split("  ")[::-1] for line in table.read_text().splitlines())
        for item in manifest["files"]:
            name = item["filename"]
            assert checksums[name] == hashlib.sha256((bundle_dir / name).read_bytes()).hexdigest() == item["sha256"]
            record = manifest["platforms"][item["platform"]]
            platform = json.loads((bundle_dir / record["manifestFile"]).read_text())
            assert name in {artifact["filename"] for artifact in platform["artifacts"]}


@pytest.mark.parametrize(
    ("platform", "config"),
    [
        ("macos", {"version": "0.5.6", "bundle": {"macOS": {"bundleVersion": "0.5.6.1"}}}),
        ("windows", {"version": "0.5.6+1"}),
        ("linux", {"version": "0.5.6"}),
    ],
)
@pytest.mark.parametrize("version", ["0.5.6", "0.5.6.1", "0.5.6.1.2"])
def test_native_config_maps_release_version(tmp_path, capsys, platform, config, version):
    version_file = tmp_path / "VERSION"
    version_file.write_text(f"{version}\n", encoding="utf-8")
    args = ["desktop-version-config", platform, str(version_file)]
    if version == "0.5.6.1.2":
        with pytest.raises(SystemExit, match="invalid desktop release version"):
            main(args)
    else:
        assert main(args) == 0
        expected = config if version == "0.5.6.1" else {"version": "0.5.6"}
        assert json.loads(capsys.readouterr().out) == expected



@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("formal", None),
        ("wrong-platform", "platform or architecture mismatch"),
        ("wrong-arch", "platform or architecture mismatch"),
        ("wrong-source", "sourceCommit mismatch"),
        ("corrupt", "checksum/size mismatch"),
        ("multi-platform", "missing artifact directory for macos"),
        ("with-wheels", "missing artifact directory for macos"),
    ],
)
def test_single_download_at_artifacts_root(tmp_path, monkeypatch, case, error):
    source = "a" * 40
    monkeypatch.setenv("SOURCE_SHA", source)
    monkeypatch.setenv("SHORT_SHA", source[:7])
    monkeypatch.setenv("MOBE_RELEASE_TRACK", "internal")
    monkeypatch.setenv("EXPECTED_VERSION", "0.5.6.2+gaaaaaaa")
    monkeypatch.setenv("SIGNING_MODE", "formal")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    for platform in ("windows", "android", "ios"):
        monkeypatch.setenv(f"RUN_{platform.upper()}", "false")
    monkeypatch.setenv("RUN_MACOS", "true")
    monkeypatch.setenv("RUN_LINUX", "true" if case == "multi-platform" else "false")
    monkeypatch.setenv("RUN_WHEELS", "true" if case == "with-wheels" else "false")

    root = tmp_path / "artifacts"
    root.mkdir()
    bundle = tmp_path / "bundle"
    name = "mobe_0.5.6_aarch64.dmg"
    data = b"test image"
    digest = hashlib.sha256(data).hexdigest()
    (root / name).write_bytes(b"changed" if case == "corrupt" else data)
    record = {
        "sourceCommit": "b" * 40 if case == "wrong-source" else source,
        "platform": "linux" if case == "wrong-platform" else "macos",
        "arch": "x86_64" if case == "wrong-arch" else "arm64",
        "signing": {"mode": "formal"},
        "artifacts": [{"filename": name, "bytes": len(data), "sha256": digest}],
    }
    (root / "manifest.json").write_text(json.dumps(record), encoding="utf-8")

    args = ["combine", str(root), str(bundle)]
    if error:
        with pytest.raises(SystemExit, match=error):
            main(args)
        assert not (bundle / "clients-manifest.json").exists()
    else:
        assert main(args) == 0
        asset = "mobe_0.5.6.2_aarch64.dmg"
        assert (bundle / asset).read_bytes() == data
        assert f"{digest}  {asset}" in (bundle / "SHA256SUMS").read_text().splitlines()
        combined = json.loads((bundle / "clients-manifest.json").read_text())
        assert combined["platforms"]["macos"]["signing"] == record["signing"]
