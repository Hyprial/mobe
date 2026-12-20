"""The client app version has one source: the repository VERSION file.

Decisions (owner ruling 2026-12-20, #1409):
- No Tauri configuration (clients/native/src-tauri/tauri*.conf.json and the
  packaging overlays packaging/clients/tauri*.json) and no app crate manifest
  (mobe-desktop, mobe-mobile-bridge) states a version. Cargo then records its
  0.0.0 default in both lockfiles, which a local ``cargo tauri dev`` build
  reports; it claims no release.
- Every packaging path turns VERSION into Tauri's version through
  ``client_packaging_manifest.py desktop-version-config <platform> VERSION``:
  macOS, Linux and Windows pass it to ``cargo tauri build --config``; Android and
  iOS pass it to their cargo build as TAURI_CONFIG. SemVer-only fields get the
  X.Y.Z part, the macOS bundleVersion keeps all of VERSION and Windows gets
  X.Y.Z+minor.
- The checks read the real files, and the helper runs on the real VERSION and on
  temporary three- and four-part files, so a stale literal anywhere fails here.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
HELPER = ROOT / "scripts" / "build" / "client_packaging_manifest.py"
NATIVE = ROOT / "clients" / "native"
APP_CRATES = {"mobe-desktop": NATIVE / "src-tauri" / "Cargo.toml", "mobe-mobile-bridge": NATIVE / "mobile-bridge" / "Cargo.toml"}
LOCKFILES = (NATIVE / "Cargo.lock", NATIVE / "src-tauri" / "Cargo.lock")
INJECTORS = {
    "macos": (ROOT / "scripts" / "build" / "package-macos-shell.sh", '--config "${version_config}"'),
    "linux": (ROOT / "scripts" / "build" / "package-linux-shell.sh", '--config "${version_config}"'),
    "windows": (ROOT / "scripts" / "build" / "package-windows-shell.ps1", "--config"),
    "android": (ROOT / "scripts" / "build" / "package-android-apk.sh", 'TAURI_CONFIG="$TAURI_VERSION_CONFIG"'),
    "ios": (ROOT / "scripts" / "build" / "package-ios-app.sh", 'TAURI_CONFIG="$TAURI_VERSION_CONFIG"'),
}


def _tauri_configs() -> list[Path]:
    found = sorted((NATIVE / "src-tauri").glob("tauri*.conf.json")) + sorted((ROOT / "packaging" / "clients").glob("tauri*.json"))
    assert len(found) >= 4, found
    return found


def _version_config(platform: str, version_file: Path) -> dict[str, object]:
    out = subprocess.run(
        [sys.executable, str(HELPER), "desktop-version-config", platform, str(version_file)],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)


def test_no_tauri_config_states_a_version() -> None:
    stated = {str(path.relative_to(ROOT)): data["version"] for path in _tauri_configs() if "version" in (data := json.loads(path.read_text(encoding="utf-8")))}
    assert stated == {}, f"VERSION is the only source; these Tauri configs state their own: {stated}"


def test_app_crates_state_no_version_and_lock_the_cargo_default() -> None:
    for name, manifest in APP_CRATES.items():
        package = tomllib.loads(manifest.read_text(encoding="utf-8"))["package"]
        assert package["name"] == name
        assert "version" not in package, f"{manifest.relative_to(ROOT)} states version {package['version']!r}; VERSION is the only source"
    for lock in LOCKFILES:
        packages = tomllib.loads(lock.read_text(encoding="utf-8"))["package"]
        locked = {p["name"]: p["version"] for p in packages if p["name"] in APP_CRATES}
        assert locked and set(locked.values()) == {"0.0.0"}, (lock.relative_to(ROOT), locked)


@pytest.mark.parametrize("version", [VERSION, "1.2.3", "1.2.3.4"])
def test_the_version_config_follows_the_version_file(tmp_path: Path, version: str) -> None:
    version_file = tmp_path / "VERSION"
    version_file.write_text(version + "\n", encoding="utf-8")
    semver = ".".join(version.split(".")[:3])
    minor = version.split(".")[3] if version.count(".") == 3 else None
    for platform in ("linux", "android", "ios"):
        assert _version_config(platform, version_file) == {"version": semver}, platform
    macos = _version_config("macos", version_file)
    assert macos["version"] == semver
    if minor is not None:
        assert macos["bundle"] == {"macOS": {"bundleVersion": version}}
        assert _version_config("windows", version_file) == {"version": f"{semver}+{minor}"}
    else:
        assert _version_config("windows", version_file) == {"version": semver}


def test_every_packaging_path_injects_the_version_file() -> None:
    for platform, (script, injection) in INJECTORS.items():
        text = script.read_text(encoding="utf-8")
        assert f"desktop-version-config {platform}" in text, (script.name, platform)
        assert "VERSION" in text and injection in text, (script.name, injection)
    ios = INJECTORS["ios"][0].read_text(encoding="utf-8")
    assert 'MARKETING_VERSION=""' in ios and "0.2.0" not in ios
