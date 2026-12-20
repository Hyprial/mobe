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

import os
import plistlib
import stat
import subprocess
import sys
from pathlib import Path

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


def _plist(tmp_path: Path, extra: dict[str, object]) -> Path:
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
