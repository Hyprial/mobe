#!/usr/bin/env python3
# Keep only compiled third-party crates in the Rust cache of gate.yml.
#
# The workflow caches release/{.fingerprint,build,deps} of a cargo target
# directory and nothing else, so the linked engine and crates/target-ft/stage
# never enter an entry.
#
# `prune` runs before a save and removes every output of our own workspace
# crates from those three directories. The names come from the workspace
# manifests. That removal is why a stale engine cannot come back: cargo has no
# fingerprint and no artefact of an own crate to judge fresh, so it compiles
# each of them from the checkout. It does not rest on file times, which cargo
# trusts for path crates. A directory with no own output in it is refused,
# because it means the layout is not the one this script knows.
#
# `discard` runs after a restore. Keys match exactly, so anything but a hit
# means a miss or a failed download, and a half-extracted tree is deleted
# before cargo reads it.
"""Prune or discard the cached Rust dependency directories."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHED = (".fingerprint", "build", "deps")
HASH = re.compile(r"-[0-9a-f]{16}$")


def own_names(workspace: Path) -> set[str]:
    """Package and target names of every workspace member, with `-` as `_`."""
    root = tomllib.loads((workspace / "Cargo.toml").read_text(encoding="utf-8"))
    names: set[str] = set()
    for member in root["workspace"]["members"]:
        crate = workspace / member
        manifest = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8"))
        names.add(manifest["package"]["name"])
        targets = [manifest.get("lib", {})]
        for kind in ("bin", "example", "test", "bench"):
            targets.extend(manifest.get(kind, []))
        names.update(target["name"] for target in targets if "name" in target)
        names.update(path.stem for path in (crate / "src" / "bin").glob("*.rs"))
    return {name.replace("-", "_") for name in names}


def is_own(entry: str, names: set[str]) -> bool:
    stem = HASH.sub("", entry.split(".")[0]).replace("-", "_")
    return stem in names or (stem.startswith("lib") and stem[3:] in names)


def prune(target: Path, names: set[str]) -> list[Path]:
    release = target / "release"
    removed = []
    for folder in CACHED:
        for path in sorted((release / folder).iterdir()):
            if not is_own(path.name, names):
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
            removed.append(path)
    if not removed:
        raise SystemExit(f"no output of an own crate under {release}: not saving a cache of unknown layout")
    return removed


def discard(target: Path, hit: str) -> bool:
    if hit == "true":
        return False
    for folder in CACHED:
        shutil.rmtree(target / "release" / folder, ignore_errors=True)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pruning = commands.add_parser("prune")
    pruning.add_argument("target", type=Path)
    pruning.add_argument("--workspace", type=Path, default=ROOT / "crates")
    discarding = commands.add_parser("discard")
    discarding.add_argument("target", type=Path)
    discarding.add_argument("--hit", required=True)
    args = parser.parse_args(argv)
    if args.command == "prune":
        removed = prune(args.target, own_names(args.workspace))
        for path in removed:
            print(f"removed {path}")
        print(f"rust-deps-cache: removed {len(removed)} own-crate entries from {args.target}")
    elif discard(args.target, args.hit):
        print(f"rust-deps-cache: no exact hit, {args.target} starts cold")
    else:
        print(f"rust-deps-cache: exact hit for {args.target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
