"""Seal expanded wheels after signing. Rebuild them only in private scratch."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import stat
import sys
import tempfile
from pathlib import Path

TARGET = "aarch64-apple-darwin"
PYTHON = "python/bin/python3.12"
REQUIRED = {PYTHON, "uv", "inventory.py", "wheels.py", "inputs.json"}
TRACKS = ("stable", "nightly", "internal")


def _rebuild(expanded: Path, output: Path) -> str:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from wheels import rebuild_wheel

        return rebuild_wheel(expanded, output)
    finally:
        sys.path.pop(0)


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _read(path: Path) -> dict:
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("expected a seed JSON object")
    return data


def _tree(root: Path) -> dict[str, Path]:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("expected a physical seed directory")
    files = {}
    pending = [root]
    while pending:
        directory = pending.pop()
        entries = list(directory.iterdir())
        if not entries:
            raise ValueError("empty directory in seed")
        for path in entries:
            name = path.relative_to(root).as_posix()
            if not name.isprintable() or "\\" in name:
                raise ValueError("unsafe seed path")
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                files[name] = path
            else:
                raise ValueError("unexpected link or special file in seed")
    if not REQUIRED.issubset(files) or any(not os.access(files[p], os.X_OK) for p in ("uv", PYTHON)):
        raise ValueError("missing seed executable or metadata")
    return files


def _metadata(root: Path, commit: str) -> dict:
    inputs = _read(root / "inputs.json")
    if not re.fullmatch("[0-9a-f]{40}", commit) or inputs.get("sourceCommit") != commit:
        raise ValueError("seed source commit mismatch")
    if inputs.get("target") != TARGET or not re.fullmatch(r"3\.12\.\d+", str(inputs.get("pythonVersion"))):
        raise ValueError("seed target or Python mismatch")
    if inputs.get("track") not in TRACKS:
        raise ValueError("seed track must be stable, nightly or internal")
    names = sorted(p.name for p in (root / "wheels").iterdir())
    if any(not re.fullmatch(r"[a-zA-Z0-9_.!+-]+\.whl", name) for name in names):
        raise ValueError("unexpected wheel name")
    primary = [name for name in names if name.startswith("mobe-")]
    if primary != [inputs.get("wheel")] or not primary[0].endswith("_arm64.whl"):
        raise ValueError("expected the selected arm64 mobe wheel")
    return {"sourceCommit": commit, "target": TARGET, "track": inputs["track"], "wheel": primary[0], "names": names}


def _sums(digests: dict[str, str]) -> bytes:
    return "".join(f"{digests[name]}  {name}\n" for name in sorted(digests)).encode()


def _digest_tree(files: dict[str, Path]) -> bytes:
    return _sums({name: _sha(path) for name, path in files.items() if name != "SHA256SUMS"})


def _build(root: Path, out: Path, names: list[str]) -> dict[str, str]:
    return {name: _rebuild(root / "wheels" / name, out / name) for name in names}


def seal(root: Path, source_commit: str) -> str:
    files = _tree(root)
    meta = _metadata(root, source_commit)
    with tempfile.TemporaryDirectory() as scratch:
        meta["wheels"] = _build(root, Path(scratch), meta.pop("names"))
    meta["executable"] = sorted(name for name, path in files.items() if path.stat().st_mode & 0o111)
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps(meta, sort_keys=True) + "\n", encoding="utf-8")
    files[manifest.name] = manifest
    sums = root / "SHA256SUMS"
    sums.write_bytes(_digest_tree(files))
    return _sha(sums)


def verify(root: Path, source_commit: str, digest: str) -> None:
    files = _tree(root)
    if "SHA256SUMS" not in files or "manifest.json" not in files or _sha(files["SHA256SUMS"]) != digest:
        raise ValueError("seed digest mismatch")
    if _digest_tree(files) != files["SHA256SUMS"].read_bytes():
        raise ValueError("seed file inventory mismatch")
    manifest = _read(files["manifest.json"])
    expected = _metadata(root, source_commit)
    names = expected.pop("names")
    wheels = manifest.get("wheels")
    if not isinstance(wheels, dict) or sorted(wheels) != names:
        raise ValueError("wheel set mismatch")
    if any(not re.fullmatch("[0-9a-f]{64}", str(value)) for value in wheels.values()):
        raise ValueError("invalid wheel digest")
    expected["executable"] = sorted(name for name, path in files.items() if path.stat().st_mode & 0o111)
    if manifest != {**expected, "wheels": wheels}:
        raise ValueError("seed metadata or executable set mismatch")


def materialize(root: Path, out: Path) -> None:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise ValueError("unsupported seed host")
    manifest = _read(root / "manifest.json")
    verify(root, manifest.get("sourceCommit", ""), _sha(root / "SHA256SUMS"))
    out.mkdir(mode=0o700)
    rebuilt = _build(root, out, sorted(manifest["wheels"]))
    if rebuilt != manifest["wheels"]:
        raise ValueError("reconstructed wheel digest mismatch")
    (out / "SHA256SUMS").write_bytes(_sums(rebuilt))


def track(root: Path) -> str:
    manifest = _read(root / "manifest.json")
    verify(root, manifest.get("sourceCommit", ""), _sha(root / "SHA256SUMS"))
    return manifest["track"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("materialize", "seal", "track", "verify"))
    parser.add_argument("root", type=Path)
    parser.add_argument("argument", nargs="?")
    parser.add_argument("digest", nargs="?")
    args = parser.parse_args()
    if args.action == "materialize":
        materialize(args.root, Path(args.argument))
    elif args.action == "seal":
        print(seal(args.root, args.argument))
    elif args.action == "track":
        print(track(args.root))
    else:
        verify(args.root, args.argument, args.digest)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        sys.exit(f"Invalid macOS offline seed: {str(error)[:160]}")
