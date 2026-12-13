"""Layer 1 mobile regression guard: dependency tree and mobile cargo check.

Decision record (2026-12-09, mobile regression guard CI):
- Mobile builds (Android/iOS Tauri shells) are non-resident clients connected
  to a user's PC daemon over Tailcat. They must never pull desktop-only
  process launchers, harness installers, or Python bridge crates into their
  normal runtime dependency graph.
- Inspects ``cargo tree --locked --edges normal`` for every target in
  ``DEFAULT_TARGETS`` (``aarch64-linux-android``, ``aarch64-apple-ios``,
  ``x86_64-linux-android``), failing closed if any forbidden crate appears
  transitively or if any required mobile bridge crate is missing (preventing
  empty or malformed tree output from passing).
- Optionally runs ``cargo check --locked --lib`` for specified mobile targets
  (e.g., Android targets on Linux/macOS without NDK linking once ``gui/dist``
  exists, or iOS targets on macOS with Xcode SDK).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST = Path("clients/native/src-tauri/Cargo.toml")
DEFAULT_TARGETS = (
    "aarch64-linux-android",
    "aarch64-apple-ios",
    "x86_64-linux-android",
)
REQUIRED_MOBILE_CRATES = frozenset(
    {
        "mobe-mobile-bridge",
        "mobe-client-core",
        "mobe-tailcat-mobile",
    }
)
FORBIDDEN_MOBILE_CRATES = frozenset(
    {
        "mobe-shell-launcher",
        "mobe-py",
        "mobe-actor-engine",
        "pyo3",
        "open",
        "tauri-plugin-single-instance",
        "tauri-plugin-shell",
        "tauri-plugin-opener",
        "tauri-plugin-process",
        "portable-pty",
        "which",
        "duct",
        "xshell",
        "subprocess",
    }
)
CRATE_LINE_RE = re.compile(r"^[\s│├└─|`+\\-]*([A-Za-z0-9_-]+)\s+v[0-9]")


def parse_cargo_tree_crates(output: str) -> dict[str, list[str]]:
    """Map resolved crate names in ``cargo tree`` output to their matching lines."""

    found: dict[str, list[str]] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = CRATE_LINE_RE.match(raw_line)
        if not match:
            continue
        crate = match.group(1)
        found.setdefault(crate, []).append(line)
    return found


def evaluate_dependency_tree(
    target: str,
    tree_output: str,
    *,
    required: frozenset[str] = REQUIRED_MOBILE_CRATES,
    forbidden: frozenset[str] = FORBIDDEN_MOBILE_CRATES,
) -> list[dict[str, object]]:
    """Return Layer 1 violations for a single target's ``cargo tree`` output."""

    crates = parse_cargo_tree_crates(tree_output)
    violations: list[dict[str, object]] = []
    if not crates:
        violations.append(
            {
                "layer": "deps",
                "target": target,
                "kind": "empty-tree",
                "detail": "cargo tree produced no resolved crates",
            }
        )
        return violations
    for crate in sorted(required):
        if crate not in crates:
            violations.append(
                {
                    "layer": "deps",
                    "target": target,
                    "kind": "missing-required-crate",
                    "crate": crate,
                    "detail": f"expected mobile crate {crate!r} in normal dependency tree",
                }
            )
    for crate in sorted(forbidden):
        if crate in crates:
            violations.append(
                {
                    "layer": "deps",
                    "target": target,
                    "kind": "forbidden-crate",
                    "crate": crate,
                    "lines": crates[crate],
                    "detail": f"desktop/process-spawning crate {crate!r} is reachable on {target}",
                }
            )
    return violations


def run_cargo_tree(manifest: Path, target: str, *, cargo_bin: str = "cargo") -> str:
    """Execute ``cargo tree --locked --edges normal`` for a mobile target."""

    proc = subprocess.run(
        [
            cargo_bin,
            "tree",
            "--locked",
            "--manifest-path",
            str(manifest),
            "--target",
            target,
            "--edges",
            "normal",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"cargo tree failed for {target} (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    return proc.stdout


def run_cargo_check(
    manifest: Path,
    target: str,
    *,
    cargo_bin: str = "cargo",
    root: Path = ROOT,
) -> dict[str, object]:
    """Execute ``cargo check --locked --lib`` for a mobile target."""

    dist_index = root / "gui" / "dist" / "index.html"
    if not dist_index.is_file():
        return {
            "layer": "deps",
            "target": target,
            "kind": "missing-gui-dist",
            "detail": f"missing {dist_index.relative_to(root)}; build gui/dist before mobile cargo check",
        }
    proc = subprocess.run(
        [
            cargo_bin,
            "check",
            "--locked",
            "--manifest-path",
            str(manifest),
            "--target",
            target,
            "--lib",
        ],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        check=False,
    )
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-25:])
        return {
            "layer": "deps",
            "target": target,
            "kind": "cargo-check-failed",
            "exitCode": proc.returncode,
            "detail": tail,
        }
    return {}


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the Layer 1 mobile dependency guard."""

    parser = argparse.ArgumentParser(description="Check mobile Cargo dependency isolation.")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--targets", default=",".join(DEFAULT_TARGETS))
    parser.add_argument("--cargo-check-targets", default="")
    parser.add_argument("--cargo-bin", default=os.environ.get("CARGO_BIN", "cargo"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    manifest = args.manifest if args.manifest.is_absolute() else root / args.manifest
    targets = [item.strip() for item in args.targets.split(",") if item.strip()]
    check_targets = [item.strip() for item in args.cargo_check_targets.split(",") if item.strip()]

    violations: list[dict[str, object]] = []
    checked_trees: dict[str, int] = {}
    checked_builds: list[str] = []

    for target in targets:
        try:
            output = run_cargo_tree(manifest, target, cargo_bin=args.cargo_bin)
        except RuntimeError as exc:
            violations.append(
                {
                    "layer": "deps",
                    "target": target,
                    "kind": "cargo-tree-error",
                    "detail": str(exc),
                }
            )
            continue
        checked_trees[target] = len(parse_cargo_tree_crates(output))
        violations.extend(evaluate_dependency_tree(target, output))

    for target in check_targets:
        failure = run_cargo_check(manifest, target, cargo_bin=args.cargo_bin, root=root)
        if failure:
            violations.append(failure)
        else:
            checked_builds.append(target)

    report = {
        "status": "PASS" if not violations else "FAIL",
        "manifest": str(manifest.relative_to(root)) if manifest.is_relative_to(root) else str(manifest),
        "targets": targets,
        "resolvedCrateCounts": checked_trees,
        "cargoCheckTargets": check_targets,
        "cargoCheckPassed": checked_builds,
        "violations": violations,
    }
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        if violations:
            print(f"mobile-deps: FAIL ({len(violations)} violation(s))", file=sys.stderr)
            for item in violations:
                print(f"  - [{item.get('target')}] {item.get('kind')}: {item.get('detail')}", file=sys.stderr)
        else:
            print(
                f"mobile-deps: PASS (trees={len(checked_trees)}, cargo-check={len(checked_builds)})"
            )
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())
