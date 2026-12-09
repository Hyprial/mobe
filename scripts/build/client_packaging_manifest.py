#!/usr/bin/env python3
"""Input admission and manifest assembly helper for .github/workflows/package-clients.yml.

Decision record (owner 2026-12-09; docs/design/five-platform-packaging-workflow-2026-12-09.md):
- Keeps YAML in .github/workflows/package-clients.yml concise and lets the
  admit, per-platform manifest normalization, and combined SHA-256 verification
  logic be exercised directly in local dry runs without touching CI runners.
- Enforces fail-closed candidate constraints: formal signing is rejected until
  S4, Windows (S3) is tracked as a deferred platform, and every packaged file
  is re-hashed and checked against sourceCommit before release.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

KNOWN_PLATFORMS = ("macos", "windows", "linux", "android", "ios")
ENABLED_PLATFORMS = frozenset({"macos", "linux", "android", "ios"})
TRACKS = frozenset({"internal", "nightly", "stable"})
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)+$")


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
    if signing == "formal":
        sys.exit("signing=formal is reserved for S4 and is not enabled yet")
    if signing != "candidate":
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
        sys.exit(
            f"no enabled platforms in selection {selected}; "
            "windows is scheduled for S3"
        )

    base_version = _git("show", f"{source_sha}:VERSION")
    if not VERSION_RE.fullmatch(base_version):
        sys.exit(f"invalid VERSION at {source_sha}: {base_version!r}")
    short_sha = source_sha[:7]
    version = base_version if track == "stable" else f"{base_version}+g{short_sha}"

    selected_set = set(selected)
    outputs = {
        "source_sha": source_sha,
        "short_sha": short_sha,
        "version": version,
        "base_version": base_version,
        "track": track,
        "signing": signing,
        "platforms": ",".join(selected),
        "run_wheels": "true" if ({"macos", "linux"} & selected_set) else "false",
        "run_macos": "true" if "macos" in selected_set else "false",
        "run_windows": "true" if "windows" in selected_set else "false",
        "run_linux": "true" if "linux" in selected_set else "false",
        "run_android": "true" if "android" in selected_set else "false",
        "run_ios": "true" if "ios" in selected_set else "false",
    }
    _append_file("GITHUB_OUTPUT", "".join(f"{k}={v}\n" for k, v in outputs.items()))

    summary = "\n".join(
        [
            "### Client Packaging Plan",
            f"- Event: `{event_name}` (`{ref_name}`)",
            f"- Source commit: `{source_sha}` (`{short_sha}`)",
            f"- Track / version: `{track}` / `{version}`",
            f"- Signing mode: `{signing}` (candidate only; formal signing reserved for S4)",
            f"- Requested platforms: `{','.join(selected)}`",
            f"- Active in S2: `{','.join(active)}` (Windows = S3)",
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


def cmd_emit_macos(args: argparse.Namespace) -> int:
    """Emit normalized manifest.json for a candidate macOS arm64 DMG output."""

    out_dir = Path(args.out_dir)
    dmgs = sorted(out_dir.glob("*.dmg"))
    if len(dmgs) != 1:
        sys.exit(f"expected exactly one .dmg in {out_dir}, found {[p.name for p in dmgs]}")
    dmg = dmgs[0]
    runtime_manifest = out_dir / "runtime-manifest.json"
    if not runtime_manifest.is_file():
        sys.exit(f"missing {runtime_manifest}")

    evidence_files = sorted(
        p.name for p in out_dir.glob("*.json")
        if p.name not in {"manifest.json", "runtime-manifest.json"}
    )
    manifest = {
        "platform": "macos",
        "arch": "arm64",
        "format": "dmg",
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
                "filename": dmg.name,
                "kind": "dmg",
                "bytes": dmg.stat().st_size,
                "sha256": _sha256_file(dmg),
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
                "method": "local-ephemeral-keystore",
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


def cmd_combine(args: argparse.Namespace) -> int:
    """Verify per-platform manifests, assemble combined manifest, and stage bundle."""

    artifacts_root = Path(args.artifacts_root)
    bundle_dir = Path(args.bundle_dir)
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    bundle_dir.mkdir(parents=True)

    source_sha = os.environ["SOURCE_SHA"]
    short_sha = os.environ["SHORT_SHA"]
    track = os.environ["MOBE_RELEASE_TRACK"]
    version = os.environ["EXPECTED_VERSION"]
    signing = os.environ["SIGNING_MODE"]

    expected_platforms: list[tuple[str, str]] = []
    if os.environ.get("RUN_MACOS") == "true":
        expected_platforms.append(("macos", "client-macos-arm64"))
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
        manifest_path = src_dir / "manifest.json"
        if not manifest_path.is_file():
            sys.exit(f"missing manifest for {platform_key}: {manifest_path}")
        record = json.loads(manifest_path.read_text(encoding="utf-8"))
        if record.get("sourceCommit") != source_sha:
            sys.exit(f"{platform_key} manifest sourceCommit mismatch: {record.get('sourceCommit')!r}")
        items = record.get("artifacts") or []
        if not items:
            sys.exit(f"{platform_key} manifest lists no artifacts")
        verified_items = []
        for item in items:
            fname = item["filename"]
            fpath = src_dir / fname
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
            release_files.append(entry)
        per_platform_copy = f"manifest-{platform_key}-{record.get('arch', 'unknown')}.json"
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

    combined = {
        "schemaVersion": 1,
        "sourceCommit": source_sha,
        "shortCommit": short_sha,
        "track": track,
        "version": version,
        "signing": {
            "mode": signing,
            "distributable": False,
            "notice": "Candidate build — not formally signed; for testing only (未正式签名，仅供测试).",
        },
        "requestedPlatforms": [p for p in os.environ.get("REQUESTED_PLATFORMS", "").split(",") if p],
        "builtPlatforms": list(platform_records.keys()),
        "deferredPlatforms": {
            "windows": "S3 (NSIS)",
        },
        "wheels": wheels_records,
        "platforms": platform_records,
        "files": release_files,
    }
    _write_json(bundle_dir / "clients-manifest.json", combined)

    sums_entries = [
        (asset.name, _sha256_file(asset))
        for asset in sorted(bundle_dir.iterdir())
        if asset.is_file() and asset.name != "SHA256SUMS"
    ]
    (bundle_dir / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sums_entries),
        encoding="utf-8",
    )

    summary_lines = [
        "### Combined Client Packaging Manifest",
        f"- Source commit: `{source_sha}` (`{short_sha}`)",
        f"- Track / version: `{track}` / `{version}`",
        f"- Signing: `{signing}` — **未正式签名，仅供测试**",
        "",
        "| Platform | File | Bytes | SHA-256 |",
        "| --- | --- | ---: | --- |",
    ]
    for item in release_files:
        summary_lines.append(
            f"| {item['platform']} ({item['arch']}) | `{item['filename']}` | {item['bytes']} | `{item['sha256']}` |"
        )
    summary_lines.append("")
    _append_file("GITHUB_STEP_SUMMARY", "\n".join(summary_lines))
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
    macos_p.set_defaults(func=cmd_emit_macos)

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

    combine_p = sub.add_parser("combine")
    combine_p.add_argument("artifacts_root")
    combine_p.add_argument("bundle_dir")
    combine_p.set_defaults(func=cmd_combine)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Dispatch the requested packaging manifest subcommand."""

    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
