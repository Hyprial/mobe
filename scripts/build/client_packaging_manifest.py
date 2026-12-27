#!/usr/bin/env python3
"""Input admission and manifest assembly helper for .github/workflows/package-clients.yml.

Decision record (owner 2026-12-09; docs/design/five-platform-packaging-workflow-2026-12-09.md):
- Keeps YAML in .github/workflows/package-clients.yml concise and lets the
  admit, per-platform manifest normalization, and combined SHA-256 verification
  logic be exercised directly in local dry runs without touching CI runners.
- Supports signing=candidate (all platforms ad-hoc / unsigned / local keystore)
  and signing=formal (macOS Developer ID signed + notarized via S4a; remaining
  platforms stay candidate until their S4 credentials arrive). Every packaged
  file is re-hashed and checked against sourceCommit before release, and no
  keychain or certificate file may enter an artifact directory.
- Android (persistent signing key, owner ruling 2026-12-20): emit-android copies
  signing.method and signing.certSha256 from the script's raw manifest instead of
  assuming a generated key, refuses a record without them, and with
  ANDROID_SIGNING_REQUIRED=persistent-keystore refuses any other method. The APK
  stays a candidate (distributable false).
- Automatic-track signing (owner 2026-12-20; docs/design/internal-five-platform-release-2026-12-20.md
  section 4.2): formal signing takes its environment from SIGNING_ENVIRONMENTS
  (stable to the approval-gated release-signing, internal and nightly to the
  non-gated, dev-only macos-auto-signing) and emits it as signing_environment.
  internal and nightly may sign only the commit their track tag names, so no
  other dev commit is signed without approval.
- With one artifact, download-artifact extracts directly into the download root.
  Verify platform and architecture there because no enclosing artifact name remains.
- Desktop release names retain the full numeric version. Tauri uses the three
  SemVer components, a macOS bundleVersion, and numeric NSIS build metadata
  (rendered as a four-part VIProductVersion by Tauri bundler 2.10.2).
- desktop-version-config is the one place that turns VERSION into Tauri's
  version (owner ruling 2026-12-20: one source for desktop, Android and iOS).
  Android and iOS get the three SemVer components; their scripts pass the
  result to cargo as TAURI_CONFIG, and iOS uses it as CFBundleShortVersionString
  outside app-store mode.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import runpy
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

KNOWN_PLATFORMS = ("macos", "windows", "linux", "android", "ios")
ANDROID_SIGNING_METHODS = ("persistent-keystore", "explicit-keystore", "local-ephemeral-keystore")
ENABLED_PLATFORMS = frozenset(KNOWN_PLATFORMS)
TRACKS = frozenset({"internal", "nightly", "stable"})
SIGNING_MODES = frozenset({"candidate", "formal"})
SIGNING_ENVIRONMENTS = {"stable": "release-signing", "internal": "macos-auto-signing", "nightly": "macos-auto-signing"}
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)+$")
FORBIDDEN_KEY_MATERIAL_SUFFIXES = frozenset(
    {".p12", ".pfx", ".cer", ".der", ".p8", ".key", ".mobileprovision", ".provisionprofile", ".keychain", ".keychain-db"}
)


def _sha256_file(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _append_file(env_name: str, text: str) -> None:
    target = os.environ.get(env_name)
    if target:
        with Path(target).open("a", encoding="utf-8") as fh:
            fh.write(text)


def _assert_no_key_material(directory: Path) -> None:
    leaked = sorted(
        p.relative_to(directory).as_posix()
        for p in directory.rglob("*")
        if p.is_file() and p.suffix.lower() in FORBIDDEN_KEY_MATERIAL_SUFFIXES
    )
    if leaked:
        sys.exit(f"refusing to package key or keychain files in {directory}: {leaked}")


def cmd_admit(_args: argparse.Namespace) -> int:
    """Validate workflow inputs, source commit ancestry, and platform plan."""

    event_name = os.environ["EVENT_NAME"]
    head_sha = os.environ["GITHUB_SHA"]
    ref_name = os.environ.get("GITHUB_REF", "")

    if event_name != "workflow_dispatch":
        sys.exit(f"unsupported event: {event_name!r} (only workflow_dispatch on refs/heads/dev is allowed)")
    if ref_name != "refs/heads/dev":
        sys.exit(f"workflow_dispatch is allowed only from refs/heads/dev, got {ref_name!r}")
    track = (os.environ.get("INPUT_TRACK") or "internal").strip()
    signing = (os.environ.get("INPUT_SIGNING") or "candidate").strip()
    raw_sha = (os.environ.get("INPUT_SHA") or "").strip()
    source_sha = raw_sha or head_sha
    raw_platforms = (os.environ.get("INPUT_PLATFORMS") or "all").strip()

    if track not in TRACKS:
        sys.exit(f"unsupported track: {track!r}")
    if signing not in SIGNING_MODES:
        sys.exit(f"unsupported signing mode: {signing!r}")
    if not SHA40_RE.fullmatch(source_sha):
        sys.exit(f"invalid 40-hex source commit SHA: {source_sha!r}")
    if _git("rev-parse", f"{source_sha}^{{commit}}") != source_sha:
        sys.exit(f"source_sha does not resolve to a commit: {source_sha}")
    subprocess.check_call(["git", "merge-base", "--is-ancestor", source_sha, head_sha])

    if raw_platforms.lower() == "all":
        selected = list(KNOWN_PLATFORMS)
    else:
        parts = [p.strip().lower() for p in raw_platforms.split(",") if p.strip()]
        unknown = [p for p in parts if p not in KNOWN_PLATFORMS]
        if not parts or unknown:
            allowed = ",".join(KNOWN_PLATFORMS)
            sys.exit(f"invalid platforms {raw_platforms!r}; allowed: all or comma-separated {allowed}")
        selected = [p for p in KNOWN_PLATFORMS if p in set(parts)]

    active = [p for p in selected if p in ENABLED_PLATFORMS]
    if not active:
        sys.exit(f"no enabled platforms in selection {selected}")

    base_version = _git("show", f"{source_sha}:VERSION")
    if not VERSION_RE.fullmatch(base_version):
        sys.exit(f"invalid VERSION at {source_sha}: {base_version!r}")
    short_sha = source_sha[:7]
    version = base_version if track == "stable" else f"{base_version}+g{short_sha}"

    selected_set = set(selected)
    run_macos_signed = signing == "formal" and "macos" in selected_set
    run_macos_candidate = signing == "candidate" and "macos" in selected_set
    signing_environment = SIGNING_ENVIRONMENTS[track] if run_macos_signed else ""
    if run_macos_signed and track != "stable":
        try:
            pointer = _git("rev-parse", "--verify", "--quiet", f"refs/tags/{track}^{{commit}}")
        except subprocess.CalledProcessError:
            pointer = ""
        lag = runpy.run_path(str(Path(__file__).resolve().parents[1] / "ci/internal_lag.py"))
        if pointer != source_sha and not lag["admitted"](track, source_sha, pointer, os.environ.get("GITHUB_REPOSITORY", "")):
            sys.exit(f"formal {track} signing requires the {track} track's current commit {pointer or '(missing tag)'}, got {source_sha}")
    outputs = {
        "source_sha": source_sha,
        "short_sha": short_sha,
        "version": version,
        "base_version": base_version,
        "track": track,
        "signing": signing,
        "signing_environment": signing_environment,
        "platforms": ",".join(selected),
        "run_wheels": "true" if (run_macos_candidate or "windows" in selected_set or "linux" in selected_set) else "false",
        "run_wheel_macos": "true" if run_macos_candidate else "false",
        "run_wheel_windows": "true" if "windows" in selected_set else "false",
        "run_wheel_linux": "true" if "linux" in selected_set else "false",
        "run_macos": "true" if "macos" in selected_set else "false",
        "run_macos_signed": "true" if run_macos_signed else "false",
        "run_windows": "true" if "windows" in selected_set else "false",
        "run_linux": "true" if "linux" in selected_set else "false",
        "run_android": "true" if "android" in selected_set else "false",
        "run_ios": "true" if "ios" in selected_set else "false",
    }
    _append_file("GITHUB_OUTPUT", "".join(f"{k}={v}\n" for k, v in outputs.items()))

    signing_note = (
        "formal for macOS (Developer ID + notarized); candidate for Windows/Linux/Android/iOS"
        if signing == "formal"
        else "candidate only (ad-hoc / unsigned / local keystore)"
    )
    summary = "\n".join(
        [
            "### Client Packaging Plan",
            f"- Event: `{event_name}` (`{ref_name}`)",
            f"- Source commit: `{source_sha}` (`{short_sha}`)",
            f"- Track / version: `{track}` / `{version}`",
            f"- Signing mode: `{signing}` ({signing_note})",
            f"- Requested platforms: `{','.join(selected)}`",
            f"- Active platforms: `{','.join(active)}`",
            "",
        ]
    )
    _append_file("GITHUB_STEP_SUMMARY", summary)
    return 0


def cmd_emit_wheel(args: argparse.Namespace) -> int:
    """Verify wheel sourceCommit and emit manifest.json plus SHA256SUMS."""

    wheel_path = Path(args.wheel)
    out_dir = Path(args.out_dir)
    digest = _sha256_file(wheel_path)
    with zipfile.ZipFile(wheel_path) as zf:
        release = json.loads(zf.read("mobe/_gui/release.json"))
    if release.get("sourceCommit") != os.environ["SOURCE_SHA"]:
        sys.exit("wheel release.json sourceCommit mismatch")
    manifest = {
        "kind": "wheel",
        "target": os.environ["MOBE_TAILCAT_TARGET"],
        "slug": os.environ["TARGET_SLUG"],
        "sourceCommit": os.environ["SOURCE_SHA"],
        "track": os.environ["MOBE_RELEASE_TRACK"],
        "version": os.environ["EXPECTED_VERSION"],
        "file": {
            "filename": wheel_path.name,
            "bytes": wheel_path.stat().st_size,
            "sha256": digest,
        },
    }
    _write_json(out_dir / "manifest.json", manifest)
    (out_dir / "SHA256SUMS").write_text(f"{digest}  {wheel_path.name}\n", encoding="utf-8")
    return 0


def _parse_signed_build_info(build_info_path: Path) -> tuple[str, list[dict[str, str]]]:
    text = build_info_path.read_text(encoding="utf-8")
    team_matches = re.findall(r"^\s*team id:\s*([A-Z0-9]{10})\s*$", text, re.M)
    if not team_matches:
        sys.exit(f"missing 'team id:' line in {build_info_path}")
    team_id = team_matches[0]
    if any(t != team_id for t in team_matches):
        sys.exit(f"inconsistent team id entries in {build_info_path}: {team_matches}")
    submissions: list[dict[str, str]] = []
    for match in re.finditer(r"^\s*(app|dmg):\s*([0-9a-f-]+)\s+(\S+)\s*$", text, re.M):
        submissions.append({"label": match.group(1), "id": match.group(2), "status": match.group(3)})
    return team_id, submissions


def cmd_emit_macos(args: argparse.Namespace) -> int:
    """Emit normalized manifest.json for a candidate or Developer ID signed macOS arm64 DMG."""

    out_dir = Path(args.out_dir)
    _assert_no_key_material(out_dir)
    mode = (args.mode or os.environ.get("SIGNING_MODE") or "candidate").strip()
    if mode not in SIGNING_MODES:
        sys.exit(f"unsupported macOS emit signing mode: {mode!r}")

    if (out_dir / "NOT-BUILT.txt").exists():
        sys.exit(f"refusing to manifest failed build containing NOT-BUILT.txt in {out_dir}")
    if (out_dir / "NOT-SIGNED.txt").exists():
        sys.exit(f"refusing to manifest failed signed build containing NOT-SIGNED.txt in {out_dir}")

    dmgs = sorted(out_dir.glob("*.dmg"))
    if len(dmgs) != 1:
        sys.exit(f"expected exactly one .dmg in {out_dir}, found {[p.name for p in dmgs]}")
    dmg = dmgs[0]
    bootstrap_manifest = out_dir / "bootstrap-manifest.json"
    if not bootstrap_manifest.is_file():
        sys.exit(f"missing {bootstrap_manifest}")
    try:
        bootstrap = json.loads(bootstrap_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        sys.exit(f"invalid bootstrap manifest {bootstrap_manifest}: {error}")
    if not isinstance(bootstrap, dict):
        sys.exit(f"invalid bootstrap manifest {bootstrap_manifest}: expected a JSON object")
    if bootstrap.get("sourceCommit") != os.environ["SOURCE_SHA"]:
        sys.exit("bootstrap manifest sourceCommit mismatch")
    if bootstrap.get("target") != "aarch64-apple-darwin" or not re.fullmatch(r"[0-9a-f]{64}", str(bootstrap.get("seedSha256"))):
        sys.exit("bootstrap manifest target or seed digest is invalid")
    if bootstrap.get("track") != os.environ["MOBE_RELEASE_TRACK"]:
        sys.exit(f"bootstrap manifest track must be the packaging track {os.environ['MOBE_RELEASE_TRACK']!r}, got {bootstrap.get('track')!r}")
    installer_sha256 = _sha256_file(Path(__file__).resolve().parents[2] / "install.sh")
    if bootstrap.get("installerSha256") != installer_sha256:
        sys.exit("bootstrap manifest installerSha256 does not match the actual install.sh bytes")

    evidence_files = sorted(
        p.name for p in out_dir.glob("*.json")
        if p.name not in {"manifest.json", "bootstrap-manifest.json"}
    )

    extra_fields: dict[str, Any] = {}
    if mode == "formal":
        if not dmg.name.endswith("-signed.dmg"):
            sys.exit(f"formal macOS signing requires a *-signed.dmg artifact, found {dmg.name}")
        build_info_path = out_dir / "BUILD-INFO.txt"
        sign_bundle_path = out_dir / "sign-bundle.json"
        if not build_info_path.is_file():
            sys.exit(f"missing {build_info_path} for formal signed macOS output")
        if not sign_bundle_path.is_file():
            sys.exit(f"missing {sign_bundle_path} for formal signed macOS output")

        info_team, info_submissions = _parse_signed_build_info(build_info_path)
        sign_evidence = json.loads(sign_bundle_path.read_text(encoding="utf-8"))
        if sign_evidence.get("verdict") != "PASS":
            sys.exit(f"sign-bundle.json verdict is not PASS: {sign_evidence.get('verdict')!r}")

        verify_signed_path = out_dir / "verify-signed.json"
        if verify_signed_path.is_file():
            verify_evidence = json.loads(verify_signed_path.read_text(encoding="utf-8"))
            if verify_evidence.get("verdict") != "PASS":
                sys.exit(f"verify-signed.json verdict is not PASS: {verify_evidence.get('verdict')!r}")

        raw_notary = sign_evidence.get("notary") or []
        submissions = [
            {"label": str(item["label"]), "id": str(item["id"]), "status": str(item["status"])}
            for item in raw_notary
            if isinstance(item, dict) and item.get("label") and item.get("id") and item.get("status")
        ]
        if not submissions:
            submissions = info_submissions
        labels_accepted = {item["label"] for item in submissions if item["status"] == "Accepted"}
        if not {"app", "dmg"} <= labels_accepted:
            sys.exit(f"expected Accepted notary submissions for app and dmg, got {submissions}")
        if info_submissions and {s["id"] for s in info_submissions} != {s["id"] for s in submissions}:
            sys.exit("notary submission ids in BUILD-INFO.txt disagree with sign-bundle.json")

        evidence_team = sign_evidence.get("team") or sign_evidence.get("teamId") or info_team
        if evidence_team != info_team:
            sys.exit(f"team id mismatch between BUILD-INFO.txt ({info_team}) and sign-bundle.json ({evidence_team})")
        expected_team = (os.environ.get("EXPECTED_TEAM_ID") or "").strip()
        if expected_team and info_team != expected_team:
            sys.exit(f"signed team id {info_team!r} does not match expected {expected_team!r}")

        signing_record: dict[str, Any] = {
            "mode": "formal",
            "method": "developer-id",
            "teamId": info_team,
            "notarized": True,
            "stapled": True,
            "notaryProfile": os.environ.get("NOTARY_PROFILE") or "mobe-notary",
            "notarySubmissions": submissions,
            "notarySubmissionIds": [item["id"] for item in submissions],
            "distributable": "yes",
        }
        runner_scope = "macos-signing"
        extra_fields["buildInfo"] = {
            "filename": build_info_path.name,
            "bytes": build_info_path.stat().st_size,
            "sha256": _sha256_file(build_info_path),
        }
    else:
        signing_record = {
            "mode": "candidate",
            "method": "ad-hoc",
            "distributable": False,
        }
        runner_scope = "github-hosted-macos-15"

    manifest: dict[str, Any] = {
        "platform": "macos",
        "arch": "arm64",
        "format": "dmg",
        "sourceCommit": os.environ["SOURCE_SHA"],
        "track": os.environ["MOBE_RELEASE_TRACK"],
        "version": os.environ["EXPECTED_VERSION"],
        "runnerScope": runner_scope,
        "signing": signing_record,
        "artifacts": [
            {
                "filename": dmg.name,
                "kind": "dmg",
                "bytes": dmg.stat().st_size,
                "sha256": _sha256_file(dmg),
            }
        ],
        "bootstrapManifest": {
            "filename": bootstrap_manifest.name,
            "bytes": bootstrap_manifest.stat().st_size,
            "sha256": _sha256_file(bootstrap_manifest),
            "sourceCommit": bootstrap["sourceCommit"],
            "track": bootstrap["track"],
            "installerSha256": bootstrap["installerSha256"],
            "target": bootstrap["target"],
            "seedSha256": bootstrap["seedSha256"],
        },
        "evidenceFiles": evidence_files,
        **extra_fields,
    }
    _write_json(out_dir / "manifest.json", manifest)
    return 0


def cmd_emit_windows(args: argparse.Namespace) -> int:
    """Emit normalized manifest.json for candidate Windows x86-64 NSIS output."""

    out_dir = Path(args.out_dir)
    _assert_no_key_material(out_dir)
    if (out_dir / "NOT-BUILT.txt").exists():
        sys.exit(f"refusing to manifest failed Windows build: {out_dir / 'NOT-BUILT.txt'}")
    installers = sorted(out_dir.glob("*-setup.exe"))
    if len(installers) != 1:
        sys.exit(f"expected exactly one *-setup.exe in {out_dir}, found {[p.name for p in installers]}")
    installer = installers[0]
    runtime_manifest = out_dir / "runtime-manifest.json"
    if not runtime_manifest.is_file():
        sys.exit(f"missing {runtime_manifest}")

    evidence_files = sorted(
        p.name for p in out_dir.glob("*.json")
        if p.name not in {"manifest.json", "runtime-manifest.json"}
    )
    manifest = {
        "platform": "windows",
        "arch": "x86_64",
        "format": "nsis",
        "sourceCommit": os.environ["SOURCE_SHA"],
        "track": os.environ["MOBE_RELEASE_TRACK"],
        "version": os.environ["EXPECTED_VERSION"],
        "runnerScope": "github-hosted-windows-2025",
        "signing": {
            "mode": "candidate",
            "method": "none",
            "distributable": False,
        },
        "artifacts": [
            {
                "filename": installer.name,
                "kind": "nsis-installer",
                "bytes": installer.stat().st_size,
                "sha256": _sha256_file(installer),
            }
        ],
        "runtimeManifest": {
            "filename": runtime_manifest.name,
            "bytes": runtime_manifest.stat().st_size,
            "sha256": _sha256_file(runtime_manifest),
        },
        "evidenceFiles": evidence_files,
    }
    _write_json(out_dir / "manifest.json", manifest)
    return 0


def cmd_emit_linux(args: argparse.Namespace) -> int:
    """Emit normalized manifest.json for candidate Linux x86-64 AppImage and deb outputs."""

    out_dir = Path(args.out_dir)
    appimages = sorted(out_dir.glob("*.AppImage"))
    debs = sorted(out_dir.glob("*.deb"))
    if len(appimages) != 1:
        sys.exit(f"expected exactly one .AppImage in {out_dir}, found {[p.name for p in appimages]}")
    if len(debs) != 1:
        sys.exit(f"expected exactly one .deb in {out_dir}, found {[p.name for p in debs]}")
    appimage = appimages[0]
    deb = debs[0]
    runtime_manifest = out_dir / "runtime-manifest.json"
    if not runtime_manifest.is_file():
        sys.exit(f"missing {runtime_manifest}")

    evidence_files = sorted(
        p.name for p in out_dir.glob("*.json")
        if p.name not in {"manifest.json", "runtime-manifest.json"}
    )
    manifest = {
        "platform": "linux",
        "arch": "x86_64",
        "format": "appimage+deb",
        "sourceCommit": os.environ["SOURCE_SHA"],
        "track": os.environ["MOBE_RELEASE_TRACK"],
        "version": os.environ["EXPECTED_VERSION"],
        "runnerScope": "github-hosted-ubuntu-24.04",
        "signing": {
            "mode": "candidate",
            "method": "none",
            "distributable": False,
        },
        "artifacts": [
            {
                "filename": appimage.name,
                "kind": "appimage",
                "bytes": appimage.stat().st_size,
                "sha256": _sha256_file(appimage),
            },
            {
                "filename": deb.name,
                "kind": "deb",
                "bytes": deb.stat().st_size,
                "sha256": _sha256_file(deb),
            },
        ],
        "runtimeManifest": {
            "filename": runtime_manifest.name,
            "bytes": runtime_manifest.stat().st_size,
            "sha256": _sha256_file(runtime_manifest),
        },
        "evidenceFiles": evidence_files,
    }
    _write_json(out_dir / "manifest.json", manifest)
    return 0


def cmd_emit_android(args: argparse.Namespace) -> int:
    """Normalize Android packaging manifest and verify APK digest."""

    raw_manifest_path = Path(args.raw_manifest)
    pub_dir = Path(args.pub_dir)
    apk_path = pub_dir / "mobe-mobile-arm64-v8a.apk"
    raw = json.loads(raw_manifest_path.read_text(encoding="utf-8"))
    apk_sha = _sha256_file(apk_path)
    if raw.get("apk", {}).get("sha256") != apk_sha:
        sys.exit("Android APK sha256 mismatch against raw manifest")
    signing = raw.pop("signing", None)
    if (
        not isinstance(signing, dict)
        or signing.get("method") not in ANDROID_SIGNING_METHODS
        or not re.fullmatch(r"[0-9a-f]{64}", str(signing.get("certSha256", "")))
    ):
        sys.exit(f"Android raw manifest has no valid signing record: {signing!r}")
    if os.environ.get("ANDROID_SIGNING_REQUIRED") == "persistent-keystore" and signing["method"] != "persistent-keystore":
        sys.exit(f"Android APK was signed with {signing['method']}, not the persistent key")
    raw["apk"] = {
        "filename": apk_path.name,
        "bytes": apk_path.stat().st_size,
        "sha256": apk_sha,
    }
    raw.update(
        {
            "arch": "arm64",
            "format": "apk",
            "sourceCommit": os.environ["SOURCE_SHA"],
            "track": os.environ["MOBE_RELEASE_TRACK"],
            "version": os.environ["EXPECTED_VERSION"],
            "runnerScope": "github-hosted-ubuntu-24.04",
            "signing": {
                "mode": "candidate",
                "method": signing["method"],
                "certSha256": signing["certSha256"],
                "distributable": False,
            },
            "artifacts": [
                {
                    "filename": apk_path.name,
                    "kind": "apk",
                    "bytes": apk_path.stat().st_size,
                    "sha256": apk_sha,
                }
            ],
        }
    )
    _write_json(pub_dir / "manifest.json", raw)
    (pub_dir / "SHA256SUMS").write_text(f"{apk_sha}  {apk_path.name}\n", encoding="utf-8")
    return 0


def cmd_emit_ios(args: argparse.Namespace) -> int:
    """Emit normalized manifest.json and SHA256SUMS for archived iOS bundles."""

    pub_dir = Path(args.pub_dir)
    sim_zip = pub_dir / "mobe-ios-arm64-simulator-adhoc.app.zip"
    dev_zip = pub_dir / "mobe-ios-arm64-device-adhoc.app.zip"
    sim_raw = json.loads((pub_dir / "manifest-simulator.json").read_text(encoding="utf-8"))
    dev_raw = json.loads((pub_dir / "manifest-device.json").read_text(encoding="utf-8"))
    sim_sha = _sha256_file(sim_zip)
    dev_sha = _sha256_file(dev_zip)

    for raw in (sim_raw, dev_raw):
        raw.pop("bundlePath", None)
        if isinstance(raw.get("executable"), dict):
            raw["executable"].pop("path", None)

    manifest = {
        "platform": "ios",
        "arch": "arm64",
        "format": "app.zip",
        "sourceCommit": os.environ["SOURCE_SHA"],
        "track": os.environ["MOBE_RELEASE_TRACK"],
        "version": os.environ["EXPECTED_VERSION"],
        "runnerScope": "github-hosted-macos-15",
        "signing": {
            "mode": "candidate",
            "method": "ad-hoc",
            "distributable": False,
        },
        "artifacts": [
            {
                "filename": sim_zip.name,
                "kind": "ios-simulator-app-zip",
                "bytes": sim_zip.stat().st_size,
                "sha256": sim_sha,
            },
            {
                "filename": dev_zip.name,
                "kind": "ios-device-app-zip",
                "bytes": dev_zip.stat().st_size,
                "sha256": dev_sha,
            },
        ],
        "bundles": {
            "simulator": sim_raw,
            "device": dev_raw,
        },
    }
    _write_json(pub_dir / "manifest.json", manifest)
    lines = sorted([f"{dev_sha}  {dev_zip.name}\n", f"{sim_sha}  {sim_zip.name}\n"])
    (pub_dir / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")
    return 0


def _desktop_version_config(platform: str, release_version: str) -> dict[str, Any]:
    match = re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+)(?:\.([0-9]+))?", release_version)
    if match is None:
        sys.exit(f"invalid desktop release version: {release_version!r}")
    native, build = match.groups()
    if build is not None and platform == "windows":
        return {"version": f"{native}+{build}"}
    if build is not None and platform == "macos":
        return {"version": native, "bundle": {"macOS": {"bundleVersion": release_version}}}
    return {"version": native}


def cmd_desktop_version_config(args: argparse.Namespace) -> int:
    release_version = Path(args.version_file).read_text(encoding="utf-8").strip()
    print(json.dumps(_desktop_version_config(args.platform, release_version), separators=(",", ":")))
    return 0


def _desktop_asset_name(platform: str, name: str, release_version: str, *, unsigned_windows: bool) -> str:
    native_version = _desktop_version_config(platform, release_version)["version"]
    prefix = f"mobe_{native_version}_"
    if not name.startswith(prefix):
        sys.exit(f"{platform} desktop artifact filename {name!r} must start with {prefix!r}")
    suffix = name.removeprefix(prefix)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", suffix):
        sys.exit(f"invalid {platform} desktop artifact filename: {name!r}")
    if platform == "windows" and unsigned_windows:
        if not suffix.endswith("-setup.exe"):
            sys.exit(f"invalid Windows NSIS installer filename: {name!r}")
        suffix = suffix.removesuffix("-setup.exe") + "-unsigned-setup.exe"
    return f"mobe_{release_version}_{suffix}"


def cmd_combine(args: argparse.Namespace) -> int:
    """Verify per-platform manifests, assemble combined manifest, and stage bundle."""

    artifacts_root = Path(args.artifacts_root)
    bundle_dir = Path(args.bundle_dir)
    source_sha = os.environ["SOURCE_SHA"]
    short_sha = os.environ["SHORT_SHA"]
    track = os.environ["MOBE_RELEASE_TRACK"]
    version = os.environ["EXPECTED_VERSION"]
    release_version = version.split("+", 1)[0]
    signing = os.environ["SIGNING_MODE"]
    unsigned_windows = track == "stable" and signing == "formal"
    checksums = runpy.run_path(str(Path(__file__).with_name("client_checksums.py")))
    v2 = os.environ.get("MOBE_CLIENT_BUNDLE_V2") == "1"
    run_identity = {}
    if v2:
        if not SHA40_RE.fullmatch(source_sha):
            sys.exit("SOURCE_SHA must be a full lowercase commit SHA")
        if short_sha != source_sha[:7]:
            sys.exit("SHORT_SHA must match SOURCE_SHA")
        if track not in TRACKS or signing not in SIGNING_MODES:
            sys.exit("invalid MOBE_RELEASE_TRACK or SIGNING_MODE")
        expected = release_version if track == "stable" else f"{release_version}+g{short_sha}"
        if not VERSION_RE.fullmatch(release_version) or version != expected:
            sys.exit("EXPECTED_VERSION must match the release track and SOURCE_SHA")
        run_identity = checksums["run_identity"](os.environ, version)

    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    bundle_dir.mkdir(parents=True)

    expected_platforms: list[tuple[str, str]] = []
    if os.environ.get("RUN_MACOS") == "true":
        expected_platforms.append(("macos", "client-macos-arm64"))
    if os.environ.get("RUN_WINDOWS") == "true":
        expected_platforms.append(("windows", "client-windows-x86_64"))
    if os.environ.get("RUN_LINUX") == "true":
        expected_platforms.append(("linux", "client-linux-x86_64"))
    if os.environ.get("RUN_ANDROID") == "true":
        expected_platforms.append(("android", "client-android-arm64"))
    if os.environ.get("RUN_IOS") == "true":
        expected_platforms.append(("ios", "client-ios-arm64"))
    if not expected_platforms:
        sys.exit("no enabled client platforms were built")

    platform_records: dict[str, Any] = {}
    release_files: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for platform_key, artifact_dir_name in expected_platforms:
        src_dir = artifacts_root / artifact_dir_name
        if (
            len(expected_platforms) == 1
            and os.environ.get("RUN_WHEELS") == "false"
            and not src_dir.exists()
            and (artifacts_root / "manifest.json").is_file()
        ):
            src_dir = artifacts_root
        if not src_dir.is_dir():
            sys.exit(f"missing artifact directory for {platform_key}: {src_dir}")
        _assert_no_key_material(src_dir)
        manifest_path = src_dir / "manifest.json"
        if not manifest_path.is_file():
            sys.exit(f"missing manifest for {platform_key}: {manifest_path}")
        record = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected_arch = artifact_dir_name.rsplit("-", 1)[1]
        default_platform = None if src_dir == artifacts_root else platform_key
        if (v2 or src_dir == artifacts_root) and (
            record.get("platform", default_platform) != platform_key or record.get("arch") != expected_arch
        ):
            sys.exit(f"{platform_key} manifest platform or architecture mismatch")
        if record.get("sourceCommit") != source_sha:
            sys.exit(f"{platform_key} manifest sourceCommit mismatch: {record.get('sourceCommit')!r}")
        if v2 and (record.get("track", track) != track or record.get("version", version) != version):
            sys.exit(f"{platform_key} manifest track or version mismatch")
        items = record.get("artifacts") or []
        if not items:
            sys.exit(f"{platform_key} manifest lists no artifacts")
        verified_items = []
        normalized_items = []
        if platform_key == "windows" and unsigned_windows and record.get("signing", {}).get("method") != "none":
            sys.exit("formal desktop packaging requires an unsigned Windows installer")
        for item in items:
            original_name = item["filename"]
            if v2:
                checksums["check_package_name"](original_name)
            fname = original_name
            if platform_key in {"macos", "windows", "linux"}:
                fname = _desktop_asset_name(platform_key, original_name, release_version, unsigned_windows=unsigned_windows)
            fpath = src_dir / original_name
            if not fpath.is_file():
                sys.exit(f"{platform_key} missing artifact file: {fpath}")
            actual_sha = _sha256_file(fpath)
            actual_bytes = fpath.stat().st_size
            if actual_sha != item["sha256"] or actual_bytes != item["bytes"]:
                sys.exit(f"{platform_key} checksum/size mismatch for {fname}")
            if fname in seen_names:
                sys.exit(f"duplicate release asset filename: {fname}")
            seen_names.add(fname)
            shutil.copy2(fpath, bundle_dir / fname)
            entry = {
                "platform": platform_key,
                "arch": record.get("arch", "unknown"),
                "filename": fname,
                "kind": item.get("kind", "package"),
                "bytes": actual_bytes,
                "sha256": actual_sha,
                "signing": record.get("signing", {}),
            }
            verified_items.append(entry)
            normalized_items.append({**item, "filename": fname})
            release_files.append(entry)
        per_platform_copy = f"manifest-{platform_key}-{record.get('arch', 'unknown')}.json"
        if normalized_items != items:
            _write_json(bundle_dir / per_platform_copy, {**record, "artifacts": normalized_items})
        else:
            shutil.copy2(manifest_path, bundle_dir / per_platform_copy)
        platform_records[platform_key] = {
            "arch": record.get("arch"),
            "format": record.get("format"),
            "runnerScope": record.get("runnerScope"),
            "signing": record.get("signing"),
            "manifestFile": per_platform_copy,
            "artifacts": verified_items,
        }

    wheels_records: list[dict[str, Any]] = []
    if os.environ.get("RUN_WHEELS") == "true":
        expected_wheel_dirs: list[Path] = []
        per_platform_wheel_flags = (
            ("RUN_WHEEL_MACOS", "client-wheel-darwin-arm64"),
            ("RUN_WHEEL_WINDOWS", "client-wheel-windows-amd64"),
            ("RUN_WHEEL_LINUX", "client-wheel-linux-amd64"),
        )
        if any(flag in os.environ for flag, _ in per_platform_wheel_flags):
            for flag, dirname in per_platform_wheel_flags:
                if os.environ.get(flag) == "true":
                    wdir = artifacts_root / dirname
                    if not wdir.is_dir():
                        sys.exit(f"{flag} is true but missing wheel artifact directory: {wdir}")
                    expected_wheel_dirs.append(wdir)
            wheel_dirs = expected_wheel_dirs
        else:
            wheel_dirs = sorted(artifacts_root.glob("client-wheel-*"))
        if not wheel_dirs:
            sys.exit("RUN_WHEELS is true but no client-wheel-* artifact directory was found")
        for wheel_dir in wheel_dirs:
            wm_path = wheel_dir / "manifest.json"
            if not wm_path.is_file():
                sys.exit(f"missing wheel manifest: {wm_path}")
            wm = json.loads(wm_path.read_text(encoding="utf-8"))
            if wm.get("sourceCommit") != source_sha:
                sys.exit(f"wheel manifest sourceCommit mismatch in {wm_path}")
            wfile = wheel_dir / wm["file"]["filename"]
            if not wfile.is_file() or _sha256_file(wfile) != wm["file"]["sha256"]:
                sys.exit(f"wheel file checksum mismatch: {wfile}")
            wheels_records.append(wm)

    by_platform_signing = {k: v["signing"] for k, v in platform_records.items()}
    formal_platforms = [k for k, s in by_platform_signing.items() if s.get("mode") == "formal"]
    candidate_platforms = [k for k, s in by_platform_signing.items() if s.get("mode") != "formal"]
    if formal_platforms and candidate_platforms:
        notice = (
            f"Mixed signing build — formally signed: {', '.join(formal_platforms)}; "
            f"not formally signed (for testing only): {', '.join(candidate_platforms)}."
        )
    elif formal_platforms:
        notice = f"Formally signed and notarized build ({', '.join(formal_platforms)})."
    else:
        notice = "Candidate build — not formally signed; for testing only (未正式签名，仅供测试)."

    combined = {
        "schemaVersion": 1,
        "sourceCommit": source_sha,
        "shortCommit": short_sha,
        "track": track,
        "version": version,
        "signing": {
            "mode": signing,
            "byPlatform": by_platform_signing,
            "formalPlatforms": formal_platforms,
            "candidatePlatforms": candidate_platforms,
            "distributable": "yes" if (formal_platforms and not candidate_platforms) else False,
            "notice": notice,
        },
        "requestedPlatforms": [p for p in os.environ.get("REQUESTED_PLATFORMS", "").split(",") if p],
        "builtPlatforms": list(platform_records.keys()),
        "deferredPlatforms": {},
        "wheels": wheels_records,
        "platforms": platform_records,
        "files": release_files,
        **run_identity,
    }
    _write_json(bundle_dir / checksums["CLIENT_MANIFEST"], combined)
    checksums["write_checksums"](bundle_dir, combined, _sha256_file, v2=v2)

    summary_lines = [
        "### Combined Client Packaging Manifest",
        f"- Source commit: `{source_sha}` (`{short_sha}`)",
        f"- Track / version: `{track}` / `{version}`",
        f"- Signing: `{signing}` — {notice}",
        "",
        "| Platform | Signing | File | Bytes | SHA-256 |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for item in release_files:
        s = item.get("signing") or {}
        s_label = (
            f"{s.get('mode', 'candidate')} ({s.get('method', 'unknown')}, team {s['teamId']})"
            if s.get("teamId")
            else f"{s.get('mode', 'candidate')} ({s.get('method', 'unknown')})"
        )
        summary_lines.append(
            f"| {item['platform']} ({item['arch']}) | {s_label} | `{item['filename']}` | {item['bytes']} | `{item['sha256']}` |"
        )
    summary_lines.append("")
    _append_file("GITHUB_STEP_SUMMARY", "\n".join(summary_lines))
    return 0


def cmd_render_release_notes(args: argparse.Namespace) -> int:
    """Render per-platform GitHub Release notes from clients-manifest.json and SHA256SUMS."""

    bundle_dir = Path(args.bundle_dir)
    out_path = Path(args.output)
    manifest = json.loads((bundle_dir / "clients-manifest.json").read_text(encoding="utf-8"))
    sums_text = (bundle_dir / "SHA256SUMS").read_text(encoding="utf-8").strip()
    signing = manifest.get("signing") or {}
    formal_platforms = signing.get("formalPlatforms") or []
    candidate_platforms = signing.get("candidatePlatforms") or []

    if formal_platforms and candidate_platforms:
        banner = (
            "> **部分平台已正式签名（macOS 已 Developer ID 签名并公证），其余平台未正式签名，仅供测试。** / "
            "**Mixed signing: macOS is Developer ID signed & notarized; all other platforms are unsigned/candidate builds for testing only.**"
        )
    elif formal_platforms:
        banner = (
            "> **macOS 安装包已完成 Developer ID 签名、公证与 staple（distributable: yes）。** / "
            "**macOS package is Developer ID signed, notarized, and stapled.**"
        )
    else:
        banner = (
            "> **未正式签名，仅供测试** / "
            "**Not formally signed — candidate build for testing only.**"
        )

    deferred = manifest.get("deferredPlatforms") or {}
    lines = [
        banner,
        "",
        f"- Source commit: `{manifest['sourceCommit']}`",
        f"- Track: `{manifest['track']}`",
        f"- Version: `{manifest['version']}`",
        f"- Requested signing mode: `{signing.get('mode', 'candidate')}`",
    ]
    if deferred:
        deferred_text = ", ".join(f"{k}: {v}" for k, v in deferred.items())
        lines.append(f"- Deferred platforms: {deferred_text}")
    lines.extend(
        [
            "",
            "### Per-Platform Signing Status",
            "",
            "| Platform | Signing Status | Distributable | Artifacts |",
            "| --- | --- | --- | --- |",
        ]
    )
    for platform_key, info in (manifest.get("platforms") or {}).items():
        s = info.get("signing") or {}
        files_text = ", ".join(f"`{a['filename']}`" for a in info.get("artifacts") or [])
        if s.get("mode") == "formal":
            ids = ", ".join(s.get("notarySubmissionIds") or [])
            status_text = (
                f"Developer ID 已签名并公证 (Team ID `{s.get('teamId', 'unknown')}`, "
                f"notary `{ids or 'recorded'}`)"
            )
            dist_text = str(s.get("distributable", "yes"))
        else:
            status_text = f"未正式签名，仅供测试 (`{s.get('method', 'candidate')}`)"
            dist_text = "no"
        lines.append(f"| {platform_key} ({info.get('arch', '')}) | {status_text} | {dist_text} | {files_text} |")

    lines.extend(
        [
            "",
            "### Checksums (`SHA256SUMS`)",
            "",
            "```",
            sums_text,
            "```",
            "",
        ]
    )
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI parser for client packaging manifest subcommands."""

    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    admit_p = sub.add_parser("admit")
    admit_p.set_defaults(func=cmd_admit)

    wheel_p = sub.add_parser("emit-wheel")
    wheel_p.add_argument("wheel")
    wheel_p.add_argument("out_dir")
    wheel_p.set_defaults(func=cmd_emit_wheel)

    macos_p = sub.add_parser("emit-macos")
    macos_p.add_argument("out_dir")
    macos_p.add_argument("--mode", choices=("candidate", "formal"), default=None)
    macos_p.set_defaults(func=cmd_emit_macos)

    windows_p = sub.add_parser("emit-windows")
    windows_p.add_argument("out_dir")
    windows_p.set_defaults(func=cmd_emit_windows)

    linux_p = sub.add_parser("emit-linux")
    linux_p.add_argument("out_dir")
    linux_p.set_defaults(func=cmd_emit_linux)

    android_p = sub.add_parser("emit-android")
    android_p.add_argument("raw_manifest")
    android_p.add_argument("pub_dir")
    android_p.set_defaults(func=cmd_emit_android)

    ios_p = sub.add_parser("emit-ios")
    ios_p.add_argument("pub_dir")
    ios_p.set_defaults(func=cmd_emit_ios)

    config_p = sub.add_parser("desktop-version-config")
    config_p.add_argument("platform", choices=("macos", "windows", "linux", "android", "ios"))
    config_p.add_argument("version_file")
    config_p.set_defaults(func=cmd_desktop_version_config)

    combine_p = sub.add_parser("combine")
    combine_p.add_argument("artifacts_root")
    combine_p.add_argument("bundle_dir")
    combine_p.set_defaults(func=cmd_combine)

    notes_p = sub.add_parser("render-release-notes")
    notes_p.add_argument("bundle_dir")
    notes_p.add_argument("output")
    notes_p.set_defaults(func=cmd_render_release_notes)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Dispatch the requested packaging manifest subcommand."""

    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
