#!/usr/bin/env python3
"""Artifact gate: the shipped wheel and desktop staging carry the notice bundle.

The repository gate (``scripts/ci/check_third_party_notices.py``) proves the
bundle is fresh; this gate proves it actually ships.  A wheel must contain
``packaging/legal/wheel`` byte for byte under its ``*.dist-info/licenses``
directory (extra entries such as mobe's own LICENSE are allowed).  A desktop
staging ``licenses/`` directory must equal ``packaging/legal/dmg`` in both
directions, with no symlinks -- the t2bd stage contract of 2026-12-11.

A wheel is also checked against itself, without the generator's records: every
Go module in the build information of its ``mobe-tailcat`` binary needs a
section with license texts in the shipped notice index.  The build information
starts with ``\xff Go buildinf:`` and a 32-byte header; byte 15 has bit 2 set
when the Go version and module list follow inline as length-prefixed strings,
and the module list is framed by two 16-byte markers.  Stripping symbols
(``-ldflags "-s -w"``) keeps it.  Anything cut, unframed or unknown counts as
no list, and a universal (fat) Mach-O binary is not supported.

Standard library only, so release runners can call it under system Python.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[2]
BUILD_INFO_MAGIC = b"\xff Go buildinf:"
INFO_START = bytes.fromhex("3077af0c9274080241e1c107e6d618e6")
INFO_END = bytes.fromhex("f932433186182072008242104116d8f2")
FAT_MACHO_MAGICS = (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf", b"\xbe\xba\xfe\xca", b"\xbf\xba\xfe\xca")
SIDECAR_NAMES = ("mobe-tailcat", "mobe-tailcat.exe")
NOTICE_INDEX = "third-party-notices.md"


def _files(tree: Path) -> dict[str, Path]:
    return {
        path.relative_to(tree).as_posix(): path
        for path in sorted(tree.rglob("*"))
        if path.is_file() or path.is_symlink()
    }


def _string(data: bytes, offset: int) -> tuple[bytes, int] | None:
    """One uvarint-length-prefixed string and the offset after it, if whole."""

    length = 0
    for index, byte in enumerate(data[offset : offset + 10]):
        length |= (byte & 0x7F) << (7 * index)
        if byte < 0x80:
            start = offset + index + 1
            if length > len(data) - start:
                return None
            return data[start : start + length], start + length
    return None


def _dependencies(module_info: str) -> list[tuple[str, str]]:
    """The ``dep`` modules, or nothing when any line is partial or unknown.

    The line forms are those of Go's ``runtime/debug.ParseBuildInfo``.
    """

    if not module_info.endswith("\n"):
        return []
    modules: list[tuple[str, str]] = []
    previous = ""
    for line in module_info[:-1].split("\n"):
        kind, *fields = line.split("\t")
        if kind in ("mod", "dep") and len(fields) in (2, 3):
            if kind == "dep":
                modules.append((fields[0], fields[1]))
        elif kind == "=>" and len(fields) == 3 and previous in ("mod", "dep"):
            if previous == "dep":
                modules[-1] = (fields[0], fields[1])
        elif not (kind == "path" and len(fields) == 1 or kind == "build" and fields and "=" in fields[0]):
            return []
        previous = kind
    return modules


def go_modules(binary: bytes) -> list[tuple[str, str]]:
    """``(path, version)`` of every module linked into a Go binary.

    Empty when the binary carries no readable module list.  A replaced module
    is reported as its replacement, which is what was compiled.  The markers
    around the list are ``infoStart`` and ``infoEnd`` of Go's
    ``cmd/go/internal/modload/build.go``.
    """

    if binary.startswith(FAT_MACHO_MAGICS):
        return []
    start = binary.find(BUILD_INFO_MAGIC)
    while start >= 0:
        if len(binary) > start + 32 and binary[start + 15] & 0x2:
            version = _string(binary, start + 32)
            framed = _string(binary, version[1]) if version else None
            if framed and version[0].startswith((b"go", b"devel")):
                info = framed[0]
                if len(info) >= 32 and info.startswith(INFO_START) and info.endswith(INFO_END):
                    return _dependencies(info[16:-16].decode("utf-8", errors="replace"))
        start = binary.find(BUILD_INFO_MAGIC, start + 1)
    return []


def _noticed_go_modules(archive: zipfile.ZipFile) -> set[tuple[str, str]]:
    """Go modules whose section in the shipped index has all its texts."""

    sizes = {info.filename: info.file_size for info in archive.infolist()}
    noticed: set[tuple[str, str]] = set()
    for name in sizes:
        if ".dist-info/licenses/" not in name or not name.endswith("/" + NOTICE_INDEX):
            continue
        base = name[: -len(NOTICE_INDEX)]
        index = archive.read(name).decode("utf-8").replace("\r\n", "\n")
        for section in index.split("\n### ")[1:]:
            heading = re.match(r"(\S+) (\S+) \(go\)$", section.splitlines()[0])
            texts = re.findall(r"^- `([^`]+)`$", section, flags=re.MULTILINE)
            if heading and texts and all(sizes.get(base + text, 0) > 0 for text in texts):
                noticed.add((heading[1], heading[2]))
    return noticed


def verify_sidecar_notices(wheel: Path) -> list[str]:
    """Every module inside the wheel's sidecar binary has a shipped notice."""

    with zipfile.ZipFile(wheel) as archive:
        binaries = [name for name in archive.namelist() if name.rsplit("/", 1)[-1] in SIDECAR_NAMES]
        if not binaries:
            return [f"{wheel.name}: no mobe-tailcat binary to read a Go module list from"]
        noticed = _noticed_go_modules(archive)
        errors: list[str] = []
        for name in binaries:
            binary = archive.read(name)
            if binary.startswith(FAT_MACHO_MAGICS):
                errors.append(f"{wheel.name}: {name} is a universal (fat) Mach-O binary, which is not supported")
                continue
            modules = go_modules(binary)
            if not modules:
                errors.append(f"{wheel.name}: {name} has no readable Go module list")
            errors.extend(
                f"{wheel.name}: {name}: Go module {path} {version} has no notice entry"
                for path, version in modules
                if (path, version) not in noticed
            )
    return errors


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
        errors += verify_sidecar_notices(arguments.wheel)
    else:
        errors = verify_staging(arguments.staging, arguments.legal_root, arguments.artifact)
    for error in errors:
        print(f"NOTICES {error}")
    print(f"third-party-notices: {'FAIL' if errors else 'PASS'} ({len(errors)} problems)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
