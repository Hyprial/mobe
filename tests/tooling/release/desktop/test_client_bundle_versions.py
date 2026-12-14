"""Check desktop release filenames at the combined manifest gate."""

from __future__ import annotations

import hashlib
import json

import pytest

from scripts.build.client_packaging_manifest import main

DESKTOP = {
    "macos": ("arm64", ("aarch64.dmg",)),
    "windows": ("x86_64", ("x64-setup.exe",)),
    "linux": ("x86_64", ("amd64.AppImage", "amd64.deb")),
}


@pytest.mark.parametrize(
    "stale_suffix",
    [None, "aarch64.dmg", "x64-setup.exe", "amd64.AppImage", "amd64.deb"],
    ids=["current", "macos", "windows", "appimage", "deb"],
)
@pytest.mark.parametrize("version", ["0.5.6", "0.5.6.1"])
@pytest.mark.parametrize("track", ["internal", "stable"])
def test_desktop_release_filenames_match_version(tmp_path, monkeypatch, version, track, stale_suffix):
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
        checksums = dict(line.split("  ")[::-1] for line in (bundle_dir / "SHA256SUMS").read_text().splitlines())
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
