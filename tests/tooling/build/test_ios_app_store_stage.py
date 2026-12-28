"""The App Store stage reads the Xcode version safely and writes the export-compliance keys.

Decisions (2026-12-20, mobile-guard runs 50577921284 and 50585565356):
- ``xcodebuild -version | awk '...; exit'`` let awk close the pipe after the
  first line; xcodebuild then wrote its second line into the closed pipe and
  aborted with NSFileHandleOperationException (Broken pipe), and pipefail
  failed the app-store build. The fake xcodebuild here writes its two lines
  apart, so a reader that exits after the first one closes the pipe first;
  bash's printf then dies of SIGPIPE, as xcodebuild did.
- The control runs the old pipeline with the same fake and must fail, so the
  test can tell the two forms apart on any host, Linux CI included.
- Export compliance (owner approved 2026-12-20): app_store_export_compliance
  writes the keys of export_compliance.py into the bundle's Info.plist and
  mobile-guard checks the archived copy; the check rejects a missing key and
  a key of the wrong type (Apple reads a boolean, not the string "NO"). The
  declared value is exactly what Apple recorded for build 0.5.6 (1.1): uses
  non-exempt encryption = No, and no compliance code.
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
import stat
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
APP_STORE = ROOT / "scripts" / "build" / "ios-package" / "app-store.sh"
OLD_PIPELINE = "xcode_version=\"$(xcodebuild -version | awk '/^Xcode /{print $2; exit}')\""


def _fake_xcodebuild(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "xcodebuild"
    fake.write_text("#!/bin/bash\nprintf 'Xcode 26.3\\n'\nsleep 0.5\nprintf 'Build version 17C52\\n'\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    return {"PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"}


def _bash(script: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", "-c", f"set -euo pipefail\n{script}"], capture_output=True, text=True, env=env, check=False)


def test_the_xcode_version_survives_a_slow_second_line(tmp_path: Path) -> None:
    env = _fake_xcodebuild(tmp_path)
    run = _bash(f'source "{APP_STORE}"\nxcode_version=""; xcode_build=""\napp_store_xcode_versions\nprintf "%s %s\\n" "$xcode_version" "$xcode_build"', env)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "26.3 17C52"


def test_the_old_pipeline_fails_with_the_same_fake(tmp_path: Path) -> None:
    env = _fake_xcodebuild(tmp_path)
    run = _bash(OLD_PIPELINE, env)
    assert run.returncode != 0


def test_no_apple_tool_is_piped_into_an_early_exit() -> None:
    text = APP_STORE.read_text(encoding="utf-8")
    assert "xcodebuild -version |" not in text
    assert OLD_PIPELINE not in text


EXPORT_COMPLIANCE = ROOT / "scripts" / "build" / "ios-package" / "export_compliance.py"
MOBILE_GUARD = ROOT / ".github" / "workflows" / "mobile-guard.yml"


def _export_compliance_keys() -> dict[str, object]:
    namespace: dict[str, object] = {}
    exec(compile(EXPORT_COMPLIANCE.read_text(encoding="utf-8"), str(EXPORT_COMPLIANCE), "exec"), namespace)
    return dict(namespace["EXPORT_COMPLIANCE"])


def _plist(tmp_path: Path, extra: Mapping[str, object]) -> Path:
    path = tmp_path / "Info.plist"
    path.write_bytes(plistlib.dumps({"CFBundleIdentifier": "app.mobe.mobile", **extra}, fmt=plistlib.FMT_XML))
    return path


def _check(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(EXPORT_COMPLIANCE), "--check", str(path)], capture_output=True, text=True, check=False)


def test_the_export_compliance_keys_are_apples_info_plist_keys() -> None:
    keys = _export_compliance_keys()
    assert keys
    assert all(key.startswith("ITS") for key in keys), keys
    assert keys == {"ITSAppUsesNonExemptEncryption": False}


def test_the_app_store_stage_writes_the_export_compliance_keys(tmp_path: Path) -> None:
    plist = _plist(tmp_path, {})
    script = (
        f'SCRIPT_DIR="{APP_STORE.parent.parent}"\n'
        f'run_python() {{ "{sys.executable}" "$@"; }}\n'
        'fail() { echo "$*" >&2; exit 1; }\n'
        f'source "{APP_STORE}"\n'
        f'app_store_export_compliance "{plist}"'
    )
    run = _bash(script, dict(os.environ))
    assert run.returncode == 0, run.stderr
    info = plistlib.loads(plist.read_bytes())
    assert info["CFBundleIdentifier"] == "app.mobe.mobile"
    assert {key: info.get(key) for key in _export_compliance_keys()} == _export_compliance_keys()
    assert _check(plist).returncode == 0


def test_the_check_rejects_a_missing_or_retyped_key(tmp_path: Path) -> None:
    keys = _export_compliance_keys()
    assert _check(_plist(tmp_path, {})).returncode == 1
    retyped = {key: str(value) for key, value in keys.items()}
    assert _check(_plist(tmp_path, retyped)).returncode == 1


def test_mobile_guard_checks_the_archived_info_plist() -> None:
    text = MOBILE_GUARD.read_text(encoding="utf-8")
    assert 'export_compliance.py --check "$app/Info.plist"' in text
    assert "app_store_export_compliance \"$plist\"" in APP_STORE.read_text(encoding="utf-8")


SDK_CHECK = APP_STORE.with_name("verify_sdk.py")
SDK_FIELDS = {
    "DTSDKName": "iphoneos27.2",
    "DTSDKBuild": "24C100",
    "DTXcode": "2720",
    "DTXcodeBuild": "27B52",
}


def _check_sdk(path: Path, sdk: str, *args: str, platform: str = "2", xcode_build: str = "27B52") -> subprocess.CompletedProcess[str]:
    otool = path.with_name("otool")
    otool.write_text(
        f'#!/bin/bash\n[[ "$1" == -l && "$2" == */Mobe ]] || exit 2\n'
        f"printf 'Load command 9\\n cmd LC_BUILD_VERSION\\n cmdsize 32\\n platform {platform}\\n minos 16.0\\n sdk {sdk}\\n'\n",
        encoding="utf-8",
    )
    otool.chmod(0o700)
    xcode = path.with_name("xcodebuild")
    xcode.write_text(f"#!/bin/bash\nprintf 'Xcode 27.2\\nBuild version {xcode_build}\\n'\n", encoding="utf-8")
    xcode.chmod(0o700)
    env = {**os.environ, "PATH": f"{path.parent}:{os.environ.get('PATH', '/usr/bin:/bin')}"}
    return subprocess.run([sys.executable, str(SDK_CHECK), str(path), *args], capture_output=True, text=True, env=env, check=False)


def test_hosted_evidence_identifies_the_signed_archive_files(tmp_path: Path) -> None:
    archived_app = tmp_path / "Mobe.xcarchive" / "Products" / "Applications" / "Mobe.app"
    archived_app.mkdir(parents=True)
    plist = _plist(archived_app, SDK_FIELDS)
    executable = b"re-signed archive executable"
    (archived_app / "Mobe").write_bytes(executable)
    (tmp_path / "Mobe").write_bytes(b"pre-archive executable")
    sha = "1a" * 20
    checked = _check_sdk(plist, "27.2", "--source-sha", sha)
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout) == {
        **SDK_FIELDS,
        "machOSdkVersion": "27.2",
        "sourceSha": sha,
        "archivedInfoPlistSha256": hashlib.sha256(plist.read_bytes()).hexdigest(),
        "archivedMobeSha256": hashlib.sha256(executable).hexdigest(),
        "machOBuildVersion": " cmd LC_BUILD_VERSION\n cmdsize 32\n platform 2\n minos 16.0\n sdk 27.2",
        "xcodeVersion": "27.2",
        "xcodeBuild": "27B52",
    }
    assert str(tmp_path) not in checked.stdout


@pytest.mark.parametrize(("sha", "build", "expected"), [("abc", "27B52", "GITHUB_SHA"), ("1a" * 20, "27A9275", "DTXcodeBuild")])
def test_hosted_evidence_rejects_an_unbound_commit_or_xcode(tmp_path: Path, sha: str, build: str, expected: str) -> None:
    (tmp_path / "Mobe").write_bytes(b"archive executable")
    rejected = _check_sdk(_plist(tmp_path, SDK_FIELDS), "27.2", "--source-sha", sha, xcode_build=build)
    assert rejected.returncode == 1
    assert expected in rejected.stderr
    assert not rejected.stdout


@pytest.mark.parametrize(("version", "linked_sdk", "xcode"), [("27.0", "27.0", "2700"), ("27.2", "27.2", "2720"), ("28.0.0", "28.0", "2800")])
def test_archive_sdk_check_reports_verified_evidence(tmp_path: Path, version: str, linked_sdk: str, xcode: str) -> None:
    fields = {**SDK_FIELDS, "DTSDKName": f"iphoneos{version}", "DTXcode": xcode}
    plist = _plist(tmp_path, fields)
    checked = _check_sdk(plist, linked_sdk)
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout) == {**fields, "machOSdkVersion": linked_sdk}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("DTSDKName", "iphoneos26.2"),
        ("DTSDKName", "iphonesimulator27.2"),
        ("DTSDKName", "iphoneos27.2beta"),
        ("DTXcode", "2699"),
        ("DTXcode", "27.2"),
        ("DTXcode", 2720),
        ("DTSDKBuild", ""),
        ("DTXcodeBuild", None),
    ],
)
def test_archive_sdk_check_refuses_invalid_metadata(tmp_path: Path, key: str, value: object) -> None:
    fields: dict[str, object] = dict(SDK_FIELDS)
    if value is None:
        fields.pop(key)
    else:
        fields[key] = value
    rejected = _check_sdk(_plist(tmp_path, fields), "27.2")
    assert rejected.returncode == 1
    assert key in rejected.stderr
    assert not rejected.stdout


@pytest.mark.parametrize(("linked_sdk", "platform"), [("26.2", "2"), ("27.1", "2"), ("27.2", "7")])
def test_archive_sdk_check_refuses_a_mismatched_executable(tmp_path: Path, linked_sdk: str, platform: str) -> None:
    rejected = _check_sdk(_plist(tmp_path, SDK_FIELDS), linked_sdk, platform=platform)
    assert rejected.returncode == 1
    assert "LC_BUILD_VERSION" in rejected.stderr
    assert not rejected.stdout


@pytest.mark.parametrize(("matching_runtime", "competing_runtime"), [("27-2", "27-1"), ("27-2-10-iPhone19", "27-2-2")])
def test_simulator_smoke_prefers_a_standard_iphone_on_the_selected_sdk_runtime(
    tmp_path: Path, matching_runtime: str, competing_runtime: str,
) -> None:
    smoke = ROOT / "scripts" / "ci" / "smoke-ios-simulator.sh"
    app = tmp_path / "Mobe.app"
    app.mkdir()
    runtimes = {
        matching_runtime: [("iPhone 17", "MATCH", True), ("iPhone Duo", "DUO", True), ("iPhone 99", "UNAVAILABLE", False)],
        competing_runtime: [("iPhone 18 Pro", "COMPETING", True)],
        "27-3": [("iPhone 18 Pro", "NEWER", True)],
    }
    devices = {
        f"com.apple.CoreSimulator.SimRuntime.iOS-{version}": [
            {"isAvailable": available, "name": name, "udid": udid} for name, udid, available in phones
        ]
        for version, phones in runtimes.items()
    }
    scripts = {
        "uv": f'#!/bin/bash\nexec "{sys.executable}" -\n',
        "xcrun": (
            '#!/bin/bash\ncase "$1 $2 $3" in\n'
            '  "--sdk iphonesimulator --show-sdk-version") printf "27.2\\n";;\n'
            f'  "simctl list devices") printf \'%s\\n\' \'{json.dumps({"devices": devices})}\';;\n'
            '  "simctl bootstatus "*) printf "%s\\n" "$3"; exit 79;;\nesac\n'
        ),
    }
    for name, text in scripts.items():
        tool = tmp_path / name
        tool.write_text(text, encoding="utf-8")
        tool.chmod(0o700)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "MOBE_IOS_SMOKE_OUT": str(tmp_path / "smoke")}
    run = subprocess.run(["bash", str(smoke), str(app)], capture_output=True, text=True, env=env, check=False)
    assert run.returncode == 79, run.stderr
    assert run.stdout.strip() == "MATCH"
