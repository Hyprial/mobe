#!/usr/bin/env python3
"""Artifact gate: the shipped wheel and desktop staging carry the notice bundle.

The repository gate (``scripts/ci/check_third_party_notices.py``) proves the
bundle is fresh; this gate proves it actually ships.  A wheel must contain
``packaging/legal/wheel`` byte for byte under its ``*.dist-info/licenses``
directory (extra entries such as mobe's own LICENSE are allowed).  A desktop
staging ``licenses/`` directory must equal ``packaging/legal/dmg`` in both
directions, with no symlinks -- the t2bd stage contract of 2026-12-11.

Standard library only, so release runners can call it under system Python.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[2]


def _files(tree: Path) -> dict[str, Path]:
    return {
        path.relative_to(tree).as_posix(): path
        for path in sorted(tree.rglob("*"))
        if path.is_file() or path.is_symlink()
    }


def verify_wheel(wheel: Path, legal_root: Path) -> list[str]:
    errors: list[str] = []
    tree = legal_root / "wheel"
    with zipfile.ZipFile(wheel) as archive:
        names = [name for name in archive.namelist() if ".dist-info/licenses/" in name]
        if not names:
            return [f"{wheel.name}: no *.dist-info/licenses entries"]
        for relative, source in _files(tree).items():
            matches = [name for name in names if name.endswith("/" + relative)]
            if not matches:
                errors.append(f"{wheel.name}: dist-info/licenses is missing {relative}")
            elif archive.read(matches[0]) != source.read_bytes():
                errors.append(f"{wheel.name}: {relative} differs from {source}")
    return errors


def verify_staging(staging: Path, legal_root: Path, artifact: str = "dmg") -> list[str]:
    errors: list[str] = []
    expected = _files(legal_root / artifact)
    actual = _files(staging)
    for relative in sorted(expected.keys() - actual.keys()):
        errors.append(f"{staging}: missing {relative}")
    for relative in sorted(actual.keys() - expected.keys()):
        errors.append(f"{staging}: unexpected file {relative}")
    for relative, path in actual.items():
        if path.is_symlink():
            errors.append(f"{staging}: {relative} is a symlink")
        elif relative in expected and path.read_bytes() != expected[relative].read_bytes():
            errors.append(f"{staging}: {relative} differs from {expected[relative]}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--wheel", type=Path)
    target.add_argument("--staging", type=Path)
    parser.add_argument("--artifact", default="dmg", choices=("wheel", "dmg"))
    parser.add_argument("--legal-root", type=Path, default=ROOT / "packaging/legal")
    arguments = parser.parse_args(argv)
    if arguments.wheel is not None:
        errors = verify_wheel(arguments.wheel, arguments.legal_root)
    else:
        errors = verify_staging(arguments.staging, arguments.legal_root, arguments.artifact)
    for error in errors:
        print(f"NOTICES {error}")
    print(f"third-party-notices: {'FAIL' if errors else 'PASS'} ({len(errors)} problems)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
