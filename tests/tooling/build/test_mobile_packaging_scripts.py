"""Fail-closed CLI, isolation, and toolchain validation tests for mobile packaging scripts.

Decisions (W4c feat/mobile-packaging-verify, 2026-12-07):
- Verifies package-android-apk.sh and package-ios-app.sh usage, required/missing
  toolchain checks, HOME/ancestor MOBE_*_OUT rejection, iOS keychain-identity
  rejection (KP-100: the iOS script signs ad hoc only), explicit keystore
  fail-closed behavior, semantic build-tools selection, NDK tool checks, and
  zero writes to ~/.android or ~/Library/Android.
- Verifies build-tailcat-mobile.sh Linux host compatibility (GNU stat -c %s and
  linux-x86_64 NDK prebuilt detection) plus fail-closed behavior on an empty NDK.
- Parses the iOS Info.plist heredoc statically for both target modes and requires a
  UILaunchScreen dictionary plus the script's plutil check for it (#1353, 2026-12-20),
  so the check runs on Linux CI without Xcode.
- Pairing by QR uses the WebView camera (#1478, 2026-12-20): the iOS plist carries
  NSCameraUsageDescription (checked by the script with plutil) and the Android
  manifest asks for CAMERA without requiring camera hardware.
- The iOS camera reason is also written in Simplified Chinese (#2527, 2026-12-24).
- The name shown on the phone equals the Tauri productName, lowercase mobe
  (owner decision 2026-12-24).
- The Android launcher icon is adaptive and generated from mobe-mark.svg, with the
  whole leaves and face inside the 66/108 safe zone; the build refuses an APK
  without an icon before signing (#2551, 2026-12-24).
- Android versionName is VERSION and versionCode is MOBE_ANDROID_VERSION_CODE
  (#1373 follow-up, 2026-12-20): a copy of the script under a temporary root
  with its own VERSION file shows both are read and validated before any
  toolchain check, and package-clients.yml must pass a code that grows with
  run_number and run_attempt.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ANDROID_SCRIPT = ROOT / "scripts" / "build" / "package-android-apk.sh"
IOS_SCRIPT = ROOT / "scripts" / "build" / "package-ios-app.sh"
TAILCAT_MOBILE_SCRIPT = ROOT / "scripts" / "build" / "build-tailcat-mobile.sh"
TAILCAT_GO_MOD = ROOT / "sidecar" / "mobe-tailcat" / "go.mod"
LAUNCHER_ICON = ROOT / "scripts" / "build" / "android-package" / "launcher_icon.py"
BRAND_MARK = ROOT / "gui" / "src" / "assets" / "brand" / "mobe-mark.svg"
ANDROID_SIGN = ROOT / "scripts" / "build" / "android-package" / "sign.sh"
PACKAGE_CLIENTS = ROOT / ".github" / "workflows" / "package-clients.yml"


def _env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), **(extra or {})}


def _run(script: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=env, check=False)


def _exec(path: Path, script: str = "exit 0\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{script}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _fake_android(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    out, sdk, ndk, jdk = tmp_path / "android-out", tmp_path / "sdk", tmp_path / "ndk", tmp_path / "jdk"
    for d in (sdk, ndk, jdk):
        d.mkdir(parents=True, exist_ok=True)
    _exec(jdk / "bin" / "javac")
    _exec(jdk / "bin" / "keytool")
    return out, sdk, ndk, jdk


def test_android_packaging_script_help_and_required_env_fail_closed(tmp_path: Path) -> None:
    """Android packaging script prints usage and rejects missing or invalid required env vars."""

    env = _env(tmp_path)
    help_run = _run(ANDROID_SCRIPT, env, "--help")
    assert help_run.returncode == 0
    for token in ("MOBE_ANDROID_OUT", "ANDROID_SDK_ROOT", "CARGO_HOME"):
        assert token in help_run.stdout

    out, sdk, ndk, jdk = _fake_android(tmp_path)
    cases = [
        ({}, "MOBE_ANDROID_OUT"),
        ({"MOBE_ANDROID_OUT": str(out)}, "ANDROID_SDK_ROOT"),
        ({"MOBE_ANDROID_OUT": str(out), "ANDROID_SDK_ROOT": str(sdk)}, "ANDROID_NDK_ROOT"),
        ({"MOBE_ANDROID_OUT": str(out), "ANDROID_SDK_ROOT": str(sdk), "ANDROID_NDK_ROOT": str(ndk)}, "JAVA_HOME"),
        ({"MOBE_ANDROID_OUT": str(out), "ANDROID_SDK_ROOT": str(tmp_path / "no-sdk"), "ANDROID_NDK_ROOT": str(ndk), "JAVA_HOME": str(jdk)}, "ANDROID_SDK_ROOT does not exist"),
        ({"MOBE_ANDROID_OUT": str(out), "ANDROID_SDK_ROOT": str(sdk), "ANDROID_NDK_ROOT": str(tmp_path / "no-ndk"), "JAVA_HOME": str(jdk)}, "ANDROID_NDK_ROOT does not exist"),
        ({"MOBE_ANDROID_OUT": str(out), "ANDROID_SDK_ROOT": str(sdk), "ANDROID_NDK_ROOT": str(ndk), "JAVA_HOME": str(tmp_path / "no-jdk")}, "JAVA_HOME does not exist"),
    ]
    for extra, expected in cases:
        res = _run(ANDROID_SCRIPT, _env(tmp_path, extra))
        assert res.returncode != 0 and expected in res.stderr

    bad_abi = _run(ANDROID_SCRIPT, _env(tmp_path, {"MOBE_ANDROID_OUT": str(out)}), "mips64")
    assert bad_abi.returncode != 0 and "unsupported target ABI mode" in bad_abi.stderr
    assert list(Path(env["HOME"]).iterdir()) == []


def test_android_packaging_rejects_home_out_missing_keystore_and_validates_sdk_ndk(tmp_path: Path) -> None:
    """Android script rejects HOME/ancestor out dirs, missing explicit keystore, and NDK gaps."""

    out, sdk, ndk, jdk = _fake_android(tmp_path)
    base = {"MOBE_ANDROID_OUT": str(out), "ANDROID_SDK_ROOT": str(sdk), "ANDROID_NDK_ROOT": str(ndk), "JAVA_HOME": str(jdk)}
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)

    for unsafe in (home, tmp_path):
        res = _run(ANDROID_SCRIPT, _env(tmp_path, {**base, "MOBE_ANDROID_OUT": str(unsafe)}))
        assert res.returncode != 0 and "unsafe MOBE_ANDROID_OUT" in res.stderr

    ks_res = _run(ANDROID_SCRIPT, _env(tmp_path, {**base, "MOBE_ANDROID_KEYSTORE": str(tmp_path / "missing.p12")}))
    assert ks_res.returncode != 0 and "explicit MOBE_ANDROID_KEYSTORE does not exist" in ks_res.stderr

    jar_res = _run(ANDROID_SCRIPT, _env(tmp_path, base))
    assert jar_res.returncode != 0 and "missing Android platform jar" in jar_res.stderr

    jar = sdk / "platforms" / "android-34" / "android.jar"
    jar.parent.mkdir(parents=True, exist_ok=True)
    jar.write_bytes(b"")
    for ver in ("9.0.0", "30.0.3"):
        (sdk / "build-tools" / ver).mkdir(parents=True, exist_ok=True)
    for tool in ("zipalign", "apksigner", "dexdump", "aapt2"):
        _exec(sdk / "build-tools" / "34.0.0" / tool)

    ndk_bin = ndk / "toolchains" / "llvm" / "prebuilt" / "darwin-x86_64" / "bin"
    _exec(ndk_bin / "aarch64-linux-android26-clang")
    _exec(ndk_bin / "llvm-ar")

    strip_res = _run(ANDROID_SCRIPT, _env(tmp_path, base))
    assert strip_res.returncode != 0 and "missing NDK llvm-strip" in strip_res.stderr

    _exec(ndk_bin / "llvm-strip")
    readobj_res = _run(ANDROID_SCRIPT, _env(tmp_path, base))
    assert readobj_res.returncode != 0 and "missing NDK llvm-readobj" in readobj_res.stderr

    x86_res = _run(ANDROID_SCRIPT, _env(tmp_path, base), "x86_64")
    assert x86_res.returncode != 0 and "x86_64-linux-android26-clang" in x86_res.stderr
    assert list(home.iterdir()) == []


def _android_script_under(root: Path, version: str) -> Path:
    script = root / "scripts" / "build" / ANDROID_SCRIPT.name
    script.parent.mkdir(parents=True)
    shutil.copy2(ANDROID_SCRIPT, script)
    (root / "VERSION").write_text(version + "\n", encoding="utf-8")
    return script


def test_android_version_name_is_read_from_the_version_file(tmp_path: Path) -> None:
    """versionName comes from VERSION, not a literal; a malformed VERSION stops the build before any toolchain check."""

    good = _android_script_under(tmp_path / "good", "9.8.7.6")
    res = _run(good, _env(tmp_path))
    assert res.returncode != 0 and "MOBE_ANDROID_OUT is required" in res.stderr
    for bad_version in ("0.5.6.3+gabc1234", "0.5", "0.05.6", "1.2.3.4.5"):
        bad = _android_script_under(tmp_path / f"bad-{bad_version}", bad_version)
        res = _run(bad, _env(tmp_path))
        assert res.returncode != 0 and "VERSION must be three or four" in res.stderr, bad_version
    text = ANDROID_SCRIPT.read_text(encoding="utf-8") + ANDROID_SIGN.read_text(encoding="utf-8")
    assert "0.2.0" not in text
    assert 'versionCode = $VERSION_CODE; versionName = "$VERSION_NAME"' in text
    assert '"versionName": version_name, "versionCode": int(version_code),' in text
    assert "versionCode='$VERSION_CODE' versionName='$VERSION_NAME'" in text


def test_android_version_code_is_a_bounded_positive_integer(tmp_path: Path) -> None:
    """MOBE_ANDROID_VERSION_CODE must be 1..2100000000 (Play limit); anything else fails closed."""

    script = _android_script_under(tmp_path / "root", "0.5.6.3")
    for bad in ("0", "-1", "01", "1.5", "abc", "2100000001", "99999999999"):
        res = _run(script, _env(tmp_path, {"MOBE_ANDROID_VERSION_CODE": bad}))
        assert res.returncode != 0 and "MOBE_ANDROID_VERSION_CODE must be an integer" in res.stderr, bad
    for good in ("1", "507301", "2100000000"):
        res = _run(script, _env(tmp_path, {"MOBE_ANDROID_VERSION_CODE": good}))
        assert res.returncode != 0 and "MOBE_ANDROID_OUT is required" in res.stderr, good


def test_android_build_and_sign_stages_keep_the_key_out_of_the_build(tmp_path: Path) -> None:
    """--build-only refuses any key input; --sign-staged needs all of it and a pinned certificate, and never falls back to a generated key."""

    script = _android_script_under(tmp_path / "root", "0.5.6.3")
    pin = {"MOBE_ANDROID_CERT_SHA256": "8d6254deb4775d8b0d24551b717ab22e3f6105ca39b7ee36f24b4d4ae52bc0cc"}
    for extra in ({"MOBE_ANDROID_KEYSTORE": "/k.p12"}, {"MOBE_ANDROID_STORE_PASS": "p"}):
        res = _run(script, _env(tmp_path, extra), "--build-only", "arm64")
        assert res.returncode != 0 and "--build-only refuses" in res.stderr, extra
    full = {"MOBE_ANDROID_KEYSTORE": "/k.p12", "MOBE_ANDROID_STORE_PASS": "p", "MOBE_ANDROID_KEY_ALIAS": "mobe-mobile", **pin}
    for missing in full:
        partial = {k: v for k, v in full.items() if k != missing}
        res = _run(script, _env(tmp_path, partial), "--sign-staged", "arm64")
        assert res.returncode != 0 and f"--sign-staged needs {missing}" in res.stderr, missing
    for bad in ("8D6254DEB4775D8B0D24551B717AB22E3F6105CA39B7EE36F24B4D4AE52BC0CC", "8d:62", "0" * 63):
        res = _run(script, _env(tmp_path, {**full, "MOBE_ANDROID_CERT_SHA256": bad}), "--sign-staged", "arm64")
        assert res.returncode != 0 and "64 lowercase hex digits" in res.stderr, bad
    for args in (("--build-only", "arm64"), ("--sign-staged", "arm64")):
        res = _run(script, _env(tmp_path, full if args[0] == "--sign-staged" else {}), *args)
        assert res.returncode != 0 and "MOBE_ANDROID_OUT is required" in res.stderr, args
    out, sdk, ndk, jdk = _fake_android(tmp_path)
    keystore = tmp_path / "k.p12"
    keystore.write_bytes(b"")
    staged = _run(script, _env(tmp_path, {**full, "MOBE_ANDROID_KEYSTORE": str(keystore), "MOBE_ANDROID_OUT": str(out), "ANDROID_SDK_ROOT": str(sdk), "ANDROID_NDK_ROOT": str(ndk), "JAVA_HOME": str(jdk)}), "--sign-staged", "arm64")
    assert staged.returncode != 0
    text = ANDROID_SCRIPT.read_text(encoding="utf-8")
    sign_branch = text[text.index('if [[ "$STAGE" == "sign" ]]; then\n    [[ -f "$STAGED_ENV" ]]') : text.index("sign_verify_and_record\n    exit 0\nfi")]
    assert 'SIGNING_METHOD="persistent-keystore"' in sign_branch and "genkeypair" not in sign_branch
    assert 'fail "MOBE_ANDROID_CERT_SHA256 pins a key, so it needs MOBE_ANDROID_KEYSTORE"' in text


def test_package_clients_gives_each_android_build_a_higher_version_code() -> None:
    """A later candidate APK must install as an upgrade over an earlier one."""

    workflow = PACKAGE_CLIENTS.read_text(encoding="utf-8")
    step = workflow[workflow.index("id: build_android_apk") : workflow.index("bash scripts/build/package-android-apk.sh --build-only arm64")]
    assert 'test "$GITHUB_RUN_ATTEMPT" -le 99' in step
    assert 'export MOBE_ANDROID_VERSION_CODE="$(( GITHUB_RUN_NUMBER * 100 + GITHUB_RUN_ATTEMPT ))"' in step


def test_android_manifest_resizes_the_window_for_the_soft_keyboard() -> None:
    """The keyboard must shrink the WebView so the pairing form can scroll above it (#1354)."""

    text = ANDROID_SCRIPT.read_text(encoding="utf-8")
    start = text.index('cat > "$ANDROID_APP_DIR/app/src/main/AndroidManifest.xml" <<EOF\n')
    manifest = text[start : text.index("\nEOF\n", start)]
    activity = next(line for line in manifest.splitlines() if 'android:name=".MainActivity"' in line)
    assert 'android:windowSoftInputMode="adjustResize"' in activity


def test_ios_packaging_script_help_and_fail_closed_env(tmp_path: Path) -> None:
    """iOS packaging script prints usage and rejects missing/unsafe MOBE_IOS_OUT, bad mode or a keychain identity.

    The identity rejection is asserted on the real host and behind a fake ``uname`` that reports ``Linux``: a
    platform-independent argument check must give the same fail-closed message before the script looks at the host,
    so macOS and Linux CI agree on it.
    """

    env = _env(tmp_path)
    help_run = _run(IOS_SCRIPT, env, "--help")
    assert help_run.returncode == 0
    for token in ("MOBE_IOS_OUT", "simulator|device", "default: 16.0", "CARGO_HOME"):
        assert token in help_run.stdout

    missing = _run(IOS_SCRIPT, env, "simulator")
    assert missing.returncode != 0 and "MOBE_IOS_OUT" in missing.stderr

    home = Path(env["HOME"])
    for unsafe in (home, tmp_path):
        res = _run(IOS_SCRIPT, _env(tmp_path, {"MOBE_IOS_OUT": str(unsafe)}), "simulator")
        assert res.returncode != 0 and "unsafe MOBE_IOS_OUT" in res.stderr

    bad_mode = _run(IOS_SCRIPT, _env(tmp_path, {"MOBE_IOS_OUT": str(tmp_path / "ios-out")}), "tvos")
    assert bad_mode.returncode != 0 and "unsupported iOS target mode" in bad_mode.stderr

    identity_env = {"MOBE_IOS_OUT": str(tmp_path / "ios-out"), "MOBE_IOS_SIGN_IDENTITY": "Apple Development: Test"}
    keychain_identity = _run(IOS_SCRIPT, _env(tmp_path, identity_env), "simulator")
    assert keychain_identity.returncode != 0 and "ad-hoc signing (-) only" in keychain_identity.stderr

    fake_bin = tmp_path / "fake-bin"
    _exec(fake_bin / "uname", "printf 'Linux\\n'\n")
    linux_env = _env(tmp_path, identity_env)
    linux_env["PATH"] = f"{fake_bin}:{linux_env['PATH']}"
    linux_identity = _run(IOS_SCRIPT, linux_env, "simulator")
    assert linux_identity.returncode != 0 and "ad-hoc signing (-) only" in linux_identity.stderr
    assert list(home.iterdir()) == []


def test_ios_app_store_mode_requires_versions_and_stays_ad_hoc(tmp_path: Path) -> None:
    """app-store mode checks its versions, team ID and the ad-hoc identity before the host check, on any host."""

    help_run = _run(IOS_SCRIPT, _env(tmp_path), "--help")
    for token in ("app-store", "MOBE_IOS_MARKETING_VERSION", "MOBE_IOS_BUILD_NUMBER", "MOBE_IOS_TEAM_ID"):
        assert token in help_run.stdout
    fake_bin = tmp_path / "fake-bin"
    _exec(fake_bin / "uname", "printf 'Linux\\n'\n")
    out = str(tmp_path / "ios-out")
    cases = [
        ({}, "MOBE_IOS_MARKETING_VERSION"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.6.3", "MOBE_IOS_BUILD_NUMBER": "7"}, "MOBE_IOS_MARKETING_VERSION"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.06", "MOBE_IOS_BUILD_NUMBER": "7"}, "MOBE_IOS_MARKETING_VERSION"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.6"}, "MOBE_IOS_BUILD_NUMBER"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.6", "MOBE_IOS_BUILD_NUMBER": "0"}, "MOBE_IOS_BUILD_NUMBER"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.6", "MOBE_IOS_BUILD_NUMBER": "7.1.2.3"}, "MOBE_IOS_BUILD_NUMBER"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.6", "MOBE_IOS_BUILD_NUMBER": "7.1"}, "MOBE_IOS_TEAM_ID"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.6", "MOBE_IOS_BUILD_NUMBER": "7.1", "MOBE_IOS_TEAM_ID": "abcde12345"}, "MOBE_IOS_TEAM_ID"),
        ({"MOBE_IOS_MARKETING_VERSION": "0.5.6", "MOBE_IOS_BUILD_NUMBER": "7.1", "MOBE_IOS_TEAM_ID": "ABCDE1234"}, "MOBE_IOS_TEAM_ID"),
        (
            {"MOBE_IOS_MARKETING_VERSION": "0.5.6", "MOBE_IOS_BUILD_NUMBER": "7.1", "MOBE_IOS_TEAM_ID": "ABCDE12345",
             "MOBE_IOS_SIGN_IDENTITY": "Apple Distribution: X"},
            "ad-hoc signing (-) only",
        ),
    ]
    for extra, message in cases:
        env = _env(tmp_path, {"MOBE_IOS_OUT": out, **extra})
        env["PATH"] = f"{fake_bin}:{env['PATH']}"
        res = _run(IOS_SCRIPT, env, "app-store")
        assert res.returncode != 0 and message in res.stderr, (extra, res.stderr)
    valid = _env(tmp_path, {"MOBE_IOS_OUT": out, "MOBE_IOS_MARKETING_VERSION": "0.5.6", "MOBE_IOS_BUILD_NUMBER": "12.1", "MOBE_IOS_TEAM_ID": "ABCDE12345"})
    valid["PATH"] = f"{fake_bin}:{valid['PATH']}"
    res = _run(IOS_SCRIPT, valid, "app-store")
    assert res.returncode != 0 and "requires macOS with full Xcode" in res.stderr
    assert list((tmp_path / "home").iterdir()) == []


def _go_mod_version() -> str:
    for line in TAILCAT_GO_MOD.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "go":
            return parts[1]
    raise AssertionError("go directive not found in sidecar/mobe-tailcat/go.mod")


def test_build_tailcat_mobile_supports_linux_ndk_and_gnu_stat(tmp_path: Path) -> None:
    """build-tailcat-mobile.sh selects linux-x86_64 NDK and GNU stat -c %s on Linux hosts."""

    required_go = _go_mod_version()
    fake_bin = tmp_path / "fake-bin"
    cc_log = tmp_path / "cc.log"
    _exec(fake_bin / "uname", "printf 'Linux\\n'\n")
    _exec(
        fake_bin / "stat",
        "if [ \"$1\" = \"-c\" ] && [ \"$2\" = \"%s\" ]; then\n"
        "  wc -c < \"$3\" | tr -d ' '\n"
        "  exit 0\n"
        "fi\n"
        "printf 'unexpected stat args: %s\\n' \"$*\" >&2\n"
        "exit 1\n",
    )
    _exec(
        fake_bin / "file",
        "case \"$1\" in\n"
        "  *android-arm64-v8a*) printf '%s: ELF 64-bit LSB shared object, ARM aarch64\\n' \"$1\" ;;\n"
        "  *android-x86_64*) printf '%s: ELF 64-bit LSB shared object, x86-64\\n' \"$1\" ;;\n"
        "  *) printf '%s: data\\n' \"$1\" ;;\n"
        "esac\n",
    )
    _exec(
        fake_bin / "go",
        f"if [ \"$1\" = \"version\" ]; then\n"
        f"  printf 'go version go{required_go} linux/amd64\\n'\n"
        f"  exit 0\n"
        f"fi\n"
        f"printf '%s\\n' \"$CC\" >> \"{cc_log}\"\n"
        f"out=''\n"
        f"while [ $# -gt 0 ]; do\n"
        f"  if [ \"$1\" = \"-o\" ]; then out=\"$2\"; shift 2; continue; fi\n"
        f"  shift\n"
        f"done\n"
        f"printf 'stub-so' > \"$out\"\n",
    )

    ndk = tmp_path / "ndk"
    (ndk / "toolchains" / "llvm" / "prebuilt" / "linux-x86_64" / "bin").mkdir(parents=True)
    out = tmp_path / "out"
    env = _env(
        tmp_path,
        {
            "MOBE_MOBILE_OUT": str(out),
            "ANDROID_NDK_ROOT": str(ndk),
            "GO_BIN": str(fake_bin / "go"),
        },
    )
    env["PATH"] = f"{fake_bin}:{env['PATH']}"

    ok = _run(TAILCAT_MOBILE_SCRIPT, env, "android")
    assert ok.returncode == 0, ok.stderr
    artifacts = (out / "artifacts.tsv").read_text(encoding="utf-8")
    assert "android-arm64-v8a\traw\t7\t" in artifacts
    assert "android-x86_64\tstripped\t7\t" in artifacts
    recorded_cc = cc_log.read_text(encoding="utf-8")
    assert "linux-x86_64/bin/aarch64-linux-android26-clang" in recorded_cc
    assert "linux-x86_64/bin/x86_64-linux-android26-clang" in recorded_cc

    empty_ndk = tmp_path / "empty-ndk"
    empty_ndk.mkdir()
    bad = _run(
        TAILCAT_MOBILE_SCRIPT,
        {**env, "MOBE_MOBILE_OUT": str(tmp_path / "out-bad"), "ANDROID_NDK_ROOT": str(empty_ndk)},
        "android",
    )
    assert bad.returncode != 0
    assert "Android NDK has no supported host toolchain" in bad.stderr


def _ios_info_plist(mode: str) -> dict[str, object]:
    text = IOS_SCRIPT.read_text(encoding="utf-8")
    start = text.index('cat > "$APP_BUNDLE/Info.plist" <<EOF\n') + len('cat > "$APP_BUNDLE/Info.plist" <<EOF\n')
    body = text[start : text.index("\nEOF\n", start)]
    values = {
        "simulator": {"SUPPORTED_PLATFORM": "iPhoneSimulator", "SDK_NAME": "iphonesimulator"},
        "device": {"SUPPORTED_PLATFORM": "iPhoneOS", "SDK_NAME": "iphoneos"},
    }[mode] | {"MIN_IOS_VERSION": "15.0", "MARKETING_VERSION": "0.2.0", "BUILD_NUMBER": "1"}
    for name, value in values.items():
        body = body.replace(f"${name}", value)
    assert "$" not in body, body
    return plistlib.loads(body.encode("utf-8"))


def test_ios_info_plist_declares_a_launch_screen_for_native_size() -> None:
    """Without UILaunchScreen iOS runs the app letterboxed at 320x480; the script must also refuse a bundle without it (#1353)."""

    for mode in ("simulator", "device"):
        info = _ios_info_plist(mode)
        assert isinstance(info.get("UILaunchScreen"), dict), mode
        assert info["CFBundleIdentifier"] == "app.mobe.mobile"
    script = IOS_SCRIPT.read_text(encoding="utf-8")
    assert 'plutil -extract UILaunchScreen raw -expect dictionary "$APP_BUNDLE/Info.plist"' in script


def test_mobile_packages_declare_camera_use_for_pairing_qr() -> None:
    """The phone scans the pairing QR with the WebView camera; iOS needs a usage string, Android the CAMERA permission (#1478)."""

    for mode in ("simulator", "device"):
        reason = _ios_info_plist(mode).get("NSCameraUsageDescription")
        assert isinstance(reason, str) and "QR" in reason, mode
    assert 'plutil -extract NSCameraUsageDescription raw -expect string "$APP_BUNDLE/Info.plist"' in IOS_SCRIPT.read_text(encoding="utf-8")
    text = ANDROID_SCRIPT.read_text(encoding="utf-8")
    start = text.index('cat > "$ANDROID_APP_DIR/app/src/main/AndroidManifest.xml" <<EOF\n')
    manifest = text[start : text.index("\nEOF\n", start)]
    assert '<uses-permission android:name="android.permission.CAMERA" />' in manifest
    assert '<uses-feature android:name="android.hardware.camera" android:required="false" />' in manifest


def test_mobile_packages_show_the_lowercase_product_name() -> None:
    """The home screen name equals the Tauri productName on both platforms."""

    tauri = ROOT / "clients" / "native" / "src-tauri"
    for platform in ("ios", "android"):
        assert json.loads((tauri / f"tauri.{platform}.conf.json").read_text(encoding="utf-8"))["productName"] == "mobe"
    for mode in ("simulator", "device"):
        info = _ios_info_plist(mode)
        assert (info["CFBundleDisplayName"], info["CFBundleName"]) == ("mobe", "mobe"), mode
    labels = re.findall(r'android:label="([^"]*)"', ANDROID_SCRIPT.read_text(encoding="utf-8"))
    assert labels == ["mobe"]


def _launcher_icon(mark: Path, res: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(LAUNCHER_ICON), str(mark), str(res)], capture_output=True, text=True, check=False)


def _curve_points(data: str) -> list[tuple[float, float]]:
    """Sample absolute M, C, L and Z path data."""

    points: list[tuple[float, float]] = []
    here = (0.0, 0.0)
    for command, body in re.findall(r"([A-Za-z])([^A-Za-z]*)", data):
        assert command in "MCLZ"
        numbers = [float(value) for value in re.findall(r"-?[\d.]+", body)]
        pairs = list(zip(numbers[::2], numbers[1::2], strict=True))
        if command == "M":
            assert len(pairs) == 1
            here = pairs[0]
        step = 3 if command == "C" else 1
        for index in range(0, len(pairs), step):
            first, second, end = pairs[index : index + 3] if command == "C" else (here, pairs[index], pairs[index])
            for tick in range(41):
                t, u = tick / 40, 1 - tick / 40
                points.append(
                    tuple(  # type: ignore[arg-type]
                        u**3 * here[axis] + 3 * u * u * t * first[axis] + 3 * u * t * t * second[axis] + t**3 * end[axis]
                        for axis in (0, 1)
                    )
                )
            here = end
    return points


def test_android_launcher_icon_shows_the_whole_leaves_and_face(tmp_path: Path) -> None:
    """Launchers may mask all but the central 66 of 108 units; the body alone may run past it (#2551)."""

    script = ANDROID_SCRIPT.read_text(encoding="utf-8")
    call = script.index('run_python "$ROOT/scripts/build/android-package/launcher_icon.py"')
    assert '"$ROOT/gui/src/assets/brand/mobe-mark.svg" "$ANDROID_APP_DIR/app/src/main/res"' in script[call : call + 200]
    result = _launcher_icon(BRAND_MARK, tmp_path)
    assert result.returncode == 0, result.stderr

    android = "{http://schemas.android.com/apk/res/android}"
    start = script.index("\n", script.index('/app/src/main/AndroidManifest.xml" <<')) + 1
    application = ET.fromstring(script[start : script.index("\nEOF\n", start)]).find("application")
    assert application is not None and application.get(f"{android}icon") == "@mipmap/ic_launcher"
    icon = ET.parse(tmp_path / "mipmap-anydpi-v26" / "ic_launcher.xml").getroot()
    assert icon.tag == "adaptive-icon"
    assert [(layer.tag, layer.get(f"{android}drawable")) for layer in icon] == [
        ("background", "@color/ic_launcher_background"),
        ("foreground", "@drawable/ic_launcher_foreground"),
    ]
    svg = "{http://www.w3.org/2000/svg}"
    tile = ET.parse(BRAND_MARK).getroot().find(f"{svg}g")
    assert tile is not None
    color = ET.parse(tmp_path / "values" / "ic_launcher.xml").getroot().findtext("color[@name='ic_launcher_background']")
    assert color == tile.find(f"{svg}rect").get("fill")  # type: ignore[union-attr]

    vector = ET.parse(tmp_path / "drawable" / "ic_launcher_foreground.xml").getroot()
    assert vector.get(f"{android}viewportWidth") == vector.get(f"{android}viewportHeight") == "108"
    group = vector.find("group")
    assert group is not None
    drawn = [(path.get(f"{android}fillColor"), path.get(f"{android}pathData")) for path in group]
    assert drawn == [(path.get("fill"), path.get("d")) for path in tile.iter(f"{svg}path")]
    scale, scale_y, left, top = (
        float(group.get(f"{android}{name}", "nan")) for name in ("scaleX", "scaleY", "translateX", "translateY")
    )
    assert scale == scale_y
    reach = [
        max(((x * scale + left - 54) ** 2 + (y * scale + top - 54) ** 2) ** 0.5 for x, y in _curve_points(data or ""))
        for _, data in drawn
    ]
    assert max(reach[1:]) <= 33 < reach[0]
    assert max(reach[1:]) > 32


def test_android_launcher_icon_stops_on_unknown_artwork(tmp_path: Path) -> None:
    """A mark the generator cannot copy whole must fail the build, not lose a shape."""

    mark = tmp_path / "mark.svg"
    text = BRAND_MARK.read_text(encoding="utf-8")
    for changed in (text.replace("<path ", '<path opacity=".5" ', 1), text.replace('fill="#A9C45B"', 'fill="url(#leaf)"', 1)):
        assert changed != text
        mark.write_text(changed, encoding="utf-8")
        result = _launcher_icon(mark, tmp_path / "res")
        assert result.returncode != 0 and "unexpected artwork" in result.stderr
        assert not (tmp_path / "res").exists()


def test_android_build_requires_the_name_and_a_launcher_icon_before_signing() -> None:
    """The check reads the built APK, so it also covers resources Gradle drops, in both build modes."""

    script = ANDROID_SCRIPT.read_text(encoding="utf-8")
    pattern = re.search(r"""grep -Eq "(\^application: [^"]+)" "\$ICON_LOG\"""", script)
    assert pattern is not None
    aligned = script.index('"$ZIPALIGN_BIN" -f -p 4 "$UNSIGNED_APK" "$ALIGNED_APK"')
    assert aligned < pattern.start() < script.index('if [[ "$STAGE" == "build" ]]; then', aligned)
    assert re.search(pattern[1], "application: label='mobe' icon='res/mipmap-anydpi-v26/ic_launcher.xml'")
    assert not re.search(pattern[1], "application: label='mobe' icon=''")
    assert not re.search(pattern[1], "application: label='Mobe' icon='res/a.xml'")


def test_ios_camera_reason_is_written_in_english_and_simplified_chinese() -> None:
    """The system camera prompt follows the phone's language; the script refuses a bundle without either text (#2527)."""

    script = IOS_SCRIPT.read_text(encoding="utf-8")
    assert re.search(r'^write_camera_reason en "\$\(plutil -extract NSCameraUsageDescription ', script, re.MULTILINE)
    chinese = re.search(r'^write_camera_reason zh-Hans "([^"]+)"$', script, re.MULTILINE)
    assert chinese is not None and "相机" in chinese[1] and "二维码" in chinese[1]
    check = script.index("for locale in en zh-Hans; do")
    assert script.index("write_camera_reason zh-Hans") < check < script.index('codesign --force --sign - --deep "$APP_BUNDLE"')
    assert '"$APP_BUNDLE/$locale.lproj/InfoPlist.strings"' in script[check:]


def test_ios_simulator_bundle_carries_keychain_entitlements() -> None:
    """Simulator builds link the entitlements SecItemAdd needs (-34018) but keep them out of the ad-hoc signature."""

    text = IOS_SCRIPT.read_text(encoding="utf-8")
    start = text.index("<<'PLIST'\n") + len("<<'PLIST'\n")
    entitlements = plistlib.loads(text[start : text.index("\nPLIST\n", start)].encode("utf-8"))
    app_id = entitlements["application-identifier"]
    assert app_id.endswith(".app.mobe.mobile")
    assert entitlements["keychain-access-groups"] == [app_id]
    assert "-sectcreate,__TEXT,__entitlements,$ENTITLEMENTS" in text
    assert 'otool -l "$APP_BUNDLE/Mobe" | grep "sectname __entitlements" >/dev/null' in text
    assert "--entitlements" not in text
