"""Check desktop release filenames at the combined manifest gate."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.build.client_packaging_manifest import main

ROOT = Path(__file__).resolve().parents[4]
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
def test_desktop_release_filenames_match_version(tmp_path, monkeypatch, stale_suffix):
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    release_version = f"{version}+gaaaaaaa"
    source_commit = "a" * 40
    monkeypatch.setenv("SOURCE_SHA", source_commit)
    monkeypatch.setenv("SHORT_SHA", source_commit[:7])
    monkeypatch.setenv("MOBE_RELEASE_TRACK", "internal")
    monkeypatch.setenv("EXPECTED_VERSION", release_version)
    monkeypatch.setenv("SIGNING_MODE", "candidate")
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
            file_version = "0.2.0" if suffix == stale_suffix else version
            filename = f"mobe_{file_version}_{suffix}"
            data = filename.encode("utf-8")
            (directory / filename).write_bytes(data)
            files.append({"filename": filename, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            filenames.add(filename)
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
        assert all((bundle_dir / name).is_file() for name in filenames)
